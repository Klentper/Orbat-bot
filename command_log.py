"""Posts every command that changes the orbat or roles, with a Reverse button."""

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

import discord

from confirm import Confirm, sure_embed

STATE_FILE = Path(__file__).with_name("command_log.json")
GARNET = 0x73121F
log = logging.getLogger("orbat")
ALERT_GAP = 3600  # the same error is posted at most once an hour

# Filled in by setup(). Nothing is logged until then.
ctx: dict = {}
# Undo type -> async function(interaction, undo) returning (done, text).
handlers: dict = {}
# Each takes (member, role IDs) and returns the IDs that may still be given.
filters: list = []


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def mentions(role_ids) -> str:
    return ", ".join(f"<@&{role_id}>" for role_id in role_ids) or "None"


def build_embed(command: str, actor_id: int, target_id, info: dict,
                added, removed, tabs) -> discord.Embed:
    embed = discord.Embed(title=f"📝 {command}", colour=GARNET)
    embed.add_field(name="Ran by", value=f"<@{actor_id}>\n`{actor_id}`")
    target = f"<@{target_id}>\n`{target_id}`" if target_id else "None"
    embed.add_field(name="Target", value=target)
    for name, value in info.items():
        if value not in (None, ""):
            embed.add_field(name=name, value=str(value)[:1024], inline=False)
    embed.add_field(name="Roles added", value=mentions(added)[:1024], inline=False)
    embed.add_field(name="Roles removed", value=mentions(removed)[:1024], inline=False)
    embed.add_field(name="Tabs changed", value=", ".join(tabs) or "None", inline=False)
    return embed


async def record(command: str, actor, target_id, info: dict, *,
                 added=(), removed=(), tabs=(), undo: dict | None = None,
                 needs: str = "") -> None:
    """needs is "ownership", "senior" or "mod_blacklist" when reversing takes more rights."""
    if not ctx:
        return
    try:
        bot, channel_id = ctx["bot"], ctx["channel_id"]
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        embed = build_embed(command, actor.id, target_id, info, added, removed, tabs)
        options = {"embed": embed, "allowed_mentions": discord.AllowedMentions.none()}
        if undo:
            options["view"] = ReverseView()
        message = await channel.send(**options)
        if undo:
            state = ctx["state"]
            state[str(message.id)] = {
                "command": command, "target": target_id, "undo": undo,
                "tabs": list(tabs), "needs": needs,
            }
            save_state(state)
    except Exception as exc:  # a broken log must never break the command
        log.error("Command log error: %r", exc)


async def log_loa(command: str, actor, payload: dict, data: dict, loa_role_id: int) -> None:
    if not ctx:
        return
    start, end = ctx["parse_date"](payload["start_date"]), ctx["parse_date"](payload["end_date"])
    running = start <= ctx["today_date"]() <= end
    cases = data.get("cases") or []
    await record(
        command, actor, int(payload["user_id"]),
        {
            "From": payload["start_date"], "To": payload["end_date"],
            "Length": f"{payload.get('duration_days', (end - start).days + 1)} days",
            "Reason": payload.get("reason"),
            "Extension": "Yes" if payload.get("is_extension") else None,
            "Cooldown broken": "Yes" if payload.get("cd_broken") else None,
        },
        added=[loa_role_id] if running else [],
        tabs=data.get("tabs") or [payload.get("tab") or "All"],
        undo={"type": "cases", "cases": cases} if cases else None,
    )


async def change_roles(guild, user_id: int, give=(), take=(), reason: str = "",
                       filtered: bool = False) -> str:
    """Add and remove roles one by one and describe any problem."""
    if not give and not take:
        return ""
    try:
        member = await guild.fetch_member(user_id)
    except discord.NotFound:
        return " They're not in the server, so no roles were changed."
    except discord.HTTPException:
        return " I couldn't reach them, so change their roles by hand."
    failed = False
    if filtered:
        for allow in filters:
            give = allow(member, give)
    for role_ids, change in ((give, member.add_roles), (take, member.remove_roles)):
        for role_id in role_ids:
            role = guild.get_role(role_id)
            if role is None:
                continue
            try:
                await change(role, reason=reason)
            except discord.HTTPException:
                failed = True
    return " Some roles couldn't be changed, so check them." if failed else " Roles put back."


async def reverse_cases(interaction, undo: dict):
    """Reverse LOA and removal cases on the sheet, then fix the roles."""
    problems, last, user_id = [], None, None
    for case in reversed(undo["cases"]):
        status, data = await ctx["post_to_sheet"](
            {"type": "revert", "case_number": case, "issuer": str(interaction.user)})
        if status == 200 and isinstance(data, dict) and data.get("ok"):
            last = data
        else:
            why = (data.get("message") or data.get("error")) if isinstance(data, dict) else status
            problems.append(f"Case #{case}: {str(why)[:150]}")
    if last is None:
        return False, "Nothing was reversed. " + "; ".join(problems)
    text = "The orbat was put back."
    digits = "".join(ch for ch in str(last.get("discordId", "")) if ch.isdigit())
    if digits:
        user_id = int(digits)
        text += await change_roles(
            interaction.guild, user_id, give=undo.get("give", ()),
            reason=f"Reversed by {interaction.user}", filtered=True)
        # Make the LOA role match the dates now on the sheet.
        ok = await ctx["clear_loa"](interaction.guild_id, user_id)
        end = ctx["parse_date"](str(last.get("loaEnd", "")))
        if ok and end and end >= ctx["today_date"]():
            start = ctx["parse_date"](str(last.get("loaStart", ""))) or ctx["today_date"]()
            ok = await ctx["record_loa"](
                interaction.guild_id, user_id, start.strftime(ctx["date_format"]),
                end.strftime(ctx["date_format"]), last.get("loaTab"))
        if not ok:
            text += " The LOA role couldn't be updated."
    if problems:
        text += " Not reversed: " + "; ".join(problems)
    return True, text


handlers["cases"] = reverse_cases


def why_not(user, record_: dict) -> str | None:
    """Reversing needs the same rights as running the command."""
    if not ctx["has_allowed_role"](user):
        return "You don't have permission to reverse this."
    if record_.get("target") == user.id:
        return "You can't reverse something done to you."
    if record_.get("needs") == "ownership" and not ctx["is_ownership"](user):
        return "Only **Ownership** or the server owner can reverse this."
    senior = record_.get("needs") == "senior"
    if senior and not ctx.get("is_senior", ctx["is_ownership"])(user):
        return "Only **Ownership** or a **Server Manager** can reverse this."
    if record_.get("needs") == "mod_blacklist" and not ctx["can_mod_blacklist"](user):
        return "You don't have permission to reverse a mod blacklist."
    if (not senior and set(record_.get("tabs", [])) & {"Moderators", "All"}
            and not ctx["can_change_tab"](user, "Moderators")):
        return "Only **Head of Mod**, **Ownership** or the server owner can reverse this."
    return None


class ReverseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)  # keeps working after restarts

    @discord.ui.button(label="↩️ Reverse", style=discord.ButtonStyle.danger,
                       custom_id="command_log:reverse")
    async def reverse(self, interaction: discord.Interaction, button: discord.ui.Button):
        message = interaction.message
        key = str(message.id)
        entry = ctx["state"].get(key)
        problem = ("This can't be reversed any more." if entry is None
                   else why_not(interaction.user, entry))
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return

        async def go(press):
            async def tell(text):
                await press.followup.send(text, ephemeral=True)

            if key in ctx["busy"] or key not in ctx["state"]:
                await tell("That has already been reversed, or someone is doing it now.")
                return
            ctx["busy"].add(key)
            try:
                done, text = await handlers[entry["undo"]["type"]](press, entry["undo"])
                if done:
                    ctx["state"].pop(key, None)
                    save_state(ctx["state"])
                    embed = message.embeds[0]
                    embed.title = f"↩️ Reversed: {entry['command']}"
                    embed.add_field(
                        name="Reversed by",
                        value=f"<@{press.user.id}>\n{text}"[:1024], inline=False)
                    await message.edit(embed=embed, view=None)
                await tell(text)
            finally:
                ctx["busy"].discard(key)

        await interaction.response.send_message(
            embed=sure_embed(f"Reverse this **{entry['command']}**?"),
            view=Confirm(interaction.user.id, "Yes, reverse", go), ephemeral=True)


def alert_text(record_: logging.LogRecord) -> str:
    text = record_.getMessage()
    if record_.exc_info and record_.exc_info[1] is not None:
        text += f" ({type(record_.exc_info[1]).__name__}: {record_.exc_info[1]})"
    # Links can hold secrets, such as the sheet's web app address.
    return re.sub(r"https?://\S+", "(link hidden)", text)[:1500]


class Alerts(logging.Handler):
    """Copies errors from the console into the logs channel."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.sent: dict[str, float] = {}
        self.tasks: set = set()

    async def post(self, text: str):
        try:
            bot, channel_id = ctx["bot"], ctx["channel_id"]
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            await channel.send(
                f"🚨 **Bot error**\n```{text.replace('```', '')}```",
                allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:  # printing is all that's left
            print(f"Couldn't post an error alert: {exc!r}")

    def emit(self, record_: logging.LogRecord):
        try:
            text = alert_text(record_)
            now = time.monotonic()
            if now - self.sent.get(text[:100], -ALERT_GAP) < ALERT_GAP:
                return
            task = asyncio.get_running_loop().create_task(self.post(text))
        except RuntimeError:
            return  # not connected yet
        self.sent[text[:100]] = now
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)


def setup(bot, **deps):
    channel_id = int(os.environ.get("LOG_CHANNEL_ID") or 1588641906152443934)
    ctx.update(deps, bot=bot, channel_id=channel_id, state=load_state(), busy=set())
    added = []
    alerts = Alerts()
    for name in ("discord", "orbat"):
        logging.getLogger(name).addHandler(alerts)

    async def keep_buttons():
        if not added:
            added.append(True)
            bot.add_view(ReverseView())

    bot.add_listener(keep_buttons, "on_ready")
