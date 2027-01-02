"""/strike and /blacklist: sheet entry, temporary roles and an action log post."""

import asyncio
import json
import logging
import time
import os
import re
from datetime import datetime
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

import command_log
from confirm import Confirm, sure_embed
from orbat_check import SECTION_ROLE_IDS, SPECIAL_RANKS, STRIKE_IDS, TRACKS
from roster_commands import BLACKLIST_IDS, SERVICER_STAFF_ID, parse_user_id

STATE_FILE = Path(__file__).with_name("punish_state.json")
GARNET = 0x73121F
SUPPORT_STAFF_ID = 1575520786561761462


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"strikes": {}, "blacklists": []}


def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def blacklist_strips(kind: str, staff_id: int, mod_id: int) -> set:
    """Only these listed roles are ever removed. Booster and special roles stay."""
    if kind == "Mod":
        return {SECTION_ROLE_IDS[name] for name in TRACKS["Moderators"]} | {mod_id}
    return set(SECTION_ROLE_IDS.values()) | set(SPECIAL_RANKS.values()) | {
        staff_id, mod_id, SERVICER_STAFF_ID, SUPPORT_STAFF_ID}


def log_text(user_id: int, rank: str, action: str, reason: str) -> str:
    return f"User: <@{user_id}>\nRank: {rank}\nAction: {action}\nReason: {reason}"


def setup(bot, *, post_to_sheet, has_allowed_role, is_ownership, can_mod_blacklist,
          clear_loa, timezone, parse_date, staff_id, mod_id):
    channel_id = int(os.environ.get("ACTION_LOG_CHANNEL_ID") or 1530857902779269187)
    state = load_state()
    lock = asyncio.Lock()

    def succeeded(status, data):
        return status == 200 and isinstance(data, dict) and data.get("ok")

    def refusal(user, target_id: int, target) -> str | None:
        if user.id == target_id:
            return "You can't do that to yourself."
        if target is not None and has_allowed_role(target) and not is_ownership(user):
            return "Only **Ownership** or the server owner can do that to management."
        return None

    async def post_log(text: str) -> str:
        try:
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return "\n⚠️ I couldn't post in the action log channel."
        return ""

    async def set_strike_role(guild, user_id: int, count: int) -> bool:
        """Leave the person with only the role matching their strike count."""
        wanted = STRIKE_IDS.get(min(count, 3))
        try:
            member = await guild.fetch_member(user_id)
            for role in member.roles:
                if role.id in STRIKE_IDS.values() and role.id != wanted:
                    await member.remove_roles(role, reason="Strike count changed")
            if wanted and not any(r.id == wanted for r in member.roles):
                role = guild.get_role(wanted)
                if role is None:
                    return False
                await member.add_roles(role, reason="Strike")
        except discord.NotFound:
            return True  # left the server
        except discord.HTTPException:
            return False
        return True

    async def expire():
        """Lower strike roles and lift temporary blacklists that have run out."""
        async with lock:
            if state["strikes"]:
                status, data = await post_to_sheet({"type": "strikes"})
                if succeeded(status, data) and "counts" in data:
                    for uid, entry in list(state["strikes"].items()):
                        guild = bot.get_guild(entry["guild_id"])
                        if guild is None:
                            continue
                        count = data["counts"].get(entry["username"].lower(), 0)
                        if await set_strike_role(guild, int(uid), count) and count == 0:
                            del state["strikes"][uid]
                            save_state(state)
            today = datetime.now(timezone).date()
            for entry in list(state["blacklists"]):
                if today < parse_date(entry["end"]):
                    continue
                guild = bot.get_guild(entry["guild_id"])
                role = guild.get_role(entry["role_id"]) if guild else None
                if role is None:
                    continue
                try:
                    member = await guild.fetch_member(entry["user_id"])
                    await member.remove_roles(role, reason="Blacklist ended")
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    continue
                state["blacklists"].remove(entry)
                save_state(state)

    @tasks.loop(minutes=10)
    async def expiry_timer():
        try:
            await expire()
        except Exception as exc:  # keep the timer running
            logging.getLogger("orbat").error("Strike/blacklist timer error: %r", exc)

    async def start_timer():
        if not expiry_timer.is_running():
            expiry_timer.start()

    bot.add_listener(start_timer, "on_ready")

    @bot.tree.command(name="strike", description="Give a staff member a 7 day strike")
    @app_commands.guild_only()
    async def strike(
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 1, 300],
    ):
        if not has_allowed_role(interaction.user):
            await interaction.response.send_message(
                "You don't have permission to use this command.", ephemeral=True)
            return
        problem = refusal(interaction.user, member.id, member)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return
        await interaction.response.defer()
        status, data = await post_to_sheet({"type": "strikes"})
        if not (succeeded(status, data) and "counts" in data):
            await interaction.followup.send(
                f"Couldn't read the Strikes tab (status `{status}`), so nothing was done.")
            return
        count = data["counts"].get(member.name.lower(), 0) + 1
        wanted = STRIKE_IDS[min(count, 3)]
        held = {r.id for r in member.roles}
        embed = sure_embed(
            f"Give {member.mention} strike **{count}**?\nReason: "
            f"{discord.utils.escape_markdown(reason)}",
            Roles_added="" if wanted in held else f"<@&{wanted}>",
            Roles_removed=", ".join(
                f"<@&{r}>" for r in STRIKE_IDS.values() if r in held and r != wanted),
        )

        async def go(press):
            await give_strike(press, member, reason)

        await interaction.followup.send(
            embed=embed, view=Confirm(interaction.user.id, "Yes, strike", go))

    async def give_strike(interaction, member, reason: str):
        status, data = await post_to_sheet({
            "type": "strike", "user_id": str(member.id), "username": member.name,
            "reason": reason, "issuer": str(interaction.user),
            "issuer_name": interaction.user.name,
        })
        if not (succeeded(status, data) and "count" in data):
            await interaction.followup.send(
                f"The strike wasn't confirmed (status `{status}`). Check the Strikes "
                "tab before retrying, and that the Apps Script is updated.")
            return
        had = [r.id for r in member.roles if r.id in STRIKE_IDS.values()]
        async with lock:
            state["strikes"][str(member.id)] = {
                "guild_id": interaction.guild_id, "username": member.name}
            save_state(state)
            role_ok = await set_strike_role(interaction.guild, member.id, data["count"])
        text = (f"{member.mention} now has **{data['count']}** active strike(s). "
                f"This one ends `{data['end']}`.")
        if not role_ok:
            text += "\n⚠️ I couldn't set the strike role."
        text += await post_log(log_text(
            member.id, data.get("rank") or "Not on the orbat",
            f"Strike {data['count']} (ends {data['end']})", reason))
        wanted = STRIKE_IDS[min(data["count"], 3)]
        await command_log.record(
            "/strike", interaction.user, member.id,
            {"Reason": reason, "Strike number": data["count"],
             "Length": "7 days", "Ends": data["end"]},
            added=[wanted] if role_ok and wanted not in had else [],
            removed=[r for r in had if r != wanted] if role_ok else [],
            tabs=["Strikes"],
            undo={"type": "strike", "user_id": member.id, "username": member.name,
                  "reason": data["reason"], "end": data["end"], "case": data["case"]}
            if "case" in data else None,
            needs="ownership" if has_allowed_role(member) else "")
        await interaction.followup.send(text, allowed_mentions=discord.AllowedMentions.none())

    class ConfirmBlacklist(discord.ui.View):
        def __init__(self, issuer_id, user_id, username, kind, reason, days):
            super().__init__(timeout=60)
            self.issuer_id, self.user_id, self.username = issuer_id, user_id, username
            self.kind, self.reason, self.days = kind, reason, days
            self.used = False

        async def interaction_check(self, interaction: discord.Interaction) -> bool:
            if interaction.user.id != self.issuer_id:
                await interaction.response.send_message(
                    "Only the person who ran the command can answer.", ephemeral=True)
                return False
            return True

        @discord.ui.button(label="Yes, blacklist", style=discord.ButtonStyle.danger)
        async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
            if self.used:
                return
            self.used = True
            self.stop()
            await interaction.response.edit_message(content="Blacklisting…", view=None)
            status, data = await post_to_sheet({
                "type": "blacklist", "user_id": str(self.user_id),
                "username": self.username, "reason": self.reason, "mod": self.kind == "Mod",
                "days": self.days, "issuer": str(interaction.user),
                "issuer_name": interaction.user.name,
            })
            if not (succeeded(status, data) and "end" in data):
                await interaction.edit_original_response(
                    content=f"The blacklist wasn't confirmed (status `{status}`), so no roles "
                    "were changed. Check the Blacklists tab before retrying.", embed=None)
                return
            guild, notes, taken = interaction.guild, [], []
            role_id = BLACKLIST_IDS[self.kind]
            added_role = False
            try:
                member = await guild.fetch_member(self.user_id)
            except discord.NotFound:
                member = None
                notes.append("They're not in the server, so no roles were changed.")
            except discord.HTTPException:
                member = None
                notes.append("I couldn't reach them, so change their roles by hand.")
            if member is not None:
                strip = blacklist_strips(self.kind, staff_id, mod_id)
                failed = []
                for role in [r for r in member.roles if r.id in strip]:
                    try:
                        await member.remove_roles(role, reason=f"{self.kind} blacklist")
                        taken.append(role.id)
                    except discord.HTTPException:
                        failed.append(role.name)
                try:
                    await member.add_roles(guild.get_role(role_id) or discord.Object(role_id),
                                           reason=f"{self.kind} blacklist")
                    added_role = True
                    async with lock:
                        # A new one replaces any earlier expiry for this role.
                        state["blacklists"] = [
                            e for e in state["blacklists"]
                            if (e["guild_id"], e["user_id"], e["role_id"])
                            != (guild.id, self.user_id, role_id)]
                        if self.days:
                            state["blacklists"].append({
                                "guild_id": guild.id, "user_id": self.user_id,
                                "role_id": role_id, "end": data["end"]})
                        save_state(state)
                except discord.HTTPException:
                    failed.append("the blacklist role (not added)")
                if failed:
                    notes.append("⚠️ Problems with: " + ", ".join(failed))
                if self.kind == "Staff" and not await clear_loa(guild.id, self.user_id):
                    notes.append("⚠️ The LOA role could not be removed.")
            if data.get("rank"):
                notes.append(f"They're still on the orbat ({data['rank']}). "
                             "Use `/removeuser` to take them off.")
            length = f"until {data['end']}" if self.days else "permanent"
            log_problem = await post_log(log_text(
                self.user_id, data.get("rank") or "Not on the orbat",
                f"{self.kind} blacklist ({length})", self.reason))
            await command_log.record(
                "/blacklist", interaction.user, self.user_id,
                {"Type": f"{self.kind} blacklist", "Reason": self.reason,
                 "Length": f"{self.days} days" if self.days else "Permanent",
                 "Ends": data["end"] if self.days else None},
                added=[role_id] if added_role else [], removed=taken,
                tabs=["Blacklists"],
                undo={"type": "blacklist", "user_id": self.user_id,
                      "username": self.username, "reason": data["reason"],
                      "end": data["end"], "case": data["case"], "give": taken,
                      "take": [role_id] if added_role else []}
                if "case" in data else None,
                needs="ownership" if member is not None and has_allowed_role(member)
                else "mod_blacklist" if self.kind == "Mod" else "")
            await interaction.edit_original_response(
                content="\n".join([f"{self.kind} blacklist recorded for ID `{self.user_id}` "
                                   f"({length}).", *notes]) + log_problem,
                embed=None)

        @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
        async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
            self.used = True
            self.stop()
            await interaction.response.edit_message(
                content="Cancelled. Nothing was changed.", embed=None, view=None)

    @bot.tree.command(name="blacklist", description="Blacklist someone from staff or moderation")
    @app_commands.guild_only()
    @app_commands.describe(
        user_id="Their Discord ID or mention",
        type="Staff or mod blacklist",
        reason="Why",
        days="How many days. Leave empty for permanent.",
    )
    @app_commands.choices(type=[app_commands.Choice(name=n, value=n) for n in BLACKLIST_IDS])
    async def blacklist(
        interaction: discord.Interaction,
        user_id: str,
        type: app_commands.Choice[str],
        reason: app_commands.Range[str, 1, 300],
        days: app_commands.Range[int, 1, 3650] | None = None,
    ):
        async def reply(text):
            await interaction.response.send_message(text, ephemeral=True)

        allowed = (can_mod_blacklist if type.value == "Mod" else has_allowed_role)
        if not allowed(interaction.user):
            await reply("You don't have permission to give that blacklist.")
            return
        target_id = parse_user_id(user_id)
        if target_id is None:
            await reply("That isn't a Discord ID.")
            return
        await interaction.response.defer()
        try:
            member = await interaction.guild.fetch_member(target_id)
        except discord.HTTPException:
            member = None
        try:
            user = member or await bot.fetch_user(target_id)
        except discord.HTTPException:
            await interaction.followup.send("I couldn't find a Discord user with that ID.")
            return
        problem = refusal(interaction.user, target_id, member)
        if problem:
            await interaction.followup.send(problem)
            return
        strip = blacklist_strips(type.value, staff_id, mod_id)
        roles = [r.mention for r in member.roles if r.id in strip] if member else []
        embed = discord.Embed(title=f"⚠️ Are you sure? {type.value} blacklist", colour=GARNET)
        embed.add_field(name="User", value=f"<@{target_id}>\n`{user.name}`\nID `{target_id}`")
        embed.add_field(name="Length", value=f"{days} day(s)" if days else "Permanent")
        embed.add_field(name="Reason", value=discord.utils.escape_markdown(reason), inline=False)
        embed.add_field(
            name="Roles that will be removed",
            value=(", ".join(roles) or "None")[:1024] if member else "Not in the server",
            inline=False)
        await interaction.followup.send(embed=embed, view=ConfirmBlacklist(
            interaction.user.id, target_id, user.name, type.value, reason, days))

    async def delete_entry(interaction, undo: dict, kind: str) -> bool:
        status, data = await post_to_sheet({
            "type": "unpunish", "kind": kind, "username": undo["username"],
            "reason": undo["reason"], "end": undo["end"], "case": undo["case"],
            "issuer": str(interaction.user),
        })
        return bool(succeeded(status, data) and data.get("deleted"))

    async def reverse_strike(interaction, undo: dict):
        if not await delete_entry(interaction, undo, "strike"):
            return False, "Nothing was reversed: I couldn't find that strike on the sheet."
        text = "The strike was deleted."
        status, data = await post_to_sheet({"type": "strikes"})
        if succeeded(status, data) and "counts" in data:
            count = data["counts"].get(undo["username"].lower(), 0)
            async with lock:
                if not await set_strike_role(interaction.guild, undo["user_id"], count):
                    return True, text + " I couldn't fix the strike role."
            return True, text + f" They now have {count} active strike(s)."
        return True, text + " Check their strike role."

    async def reverse_blacklist(interaction, undo: dict):
        if not await delete_entry(interaction, undo, "blacklist"):
            return False, "Nothing was reversed: I couldn't find that blacklist on the sheet."
        async with lock:
            state["blacklists"] = [
                e for e in state["blacklists"]
                if not (e["user_id"] == undo["user_id"] and e["role_id"] in undo["take"])]
            save_state(state)
        text = "The blacklist was deleted."
        text += await command_log.change_roles(
            interaction.guild, undo["user_id"], give=undo["give"], take=undo["take"],
            reason=f"Reversed by {interaction.user}")
        return True, text

    command_log.handlers["strike"] = reverse_strike
    command_log.handlers["blacklist"] = reverse_blacklist

    banned = {"entries": [], "read": -300.0}

    async def restore_blacklist(member):
        """Give the blacklist role back to someone who left and rejoined."""
        if time.monotonic() - banned["read"] > 300:  # many joins, one sheet read
            status, data = await post_to_sheet({"type": "blacklists"})
            if not (succeeded(status, data) and "blacklist_list" in data):
                logging.getLogger("orbat").error(
                    "Couldn't check the blacklist for a new member (status %s)", status)
                return
            banned["entries"], banned["read"] = data["blacklist_list"], time.monotonic()
        for item in banned["entries"]:
            if re.sub(r"\D", "", item["discord_id"]) != str(member.id):
                continue
            kind = "Mod" if item.get("reason", "").startswith("[Mod]") else "Staff"
            role = member.guild.get_role(BLACKLIST_IDS[kind])
            if role is None:
                continue
            try:
                await member.add_roles(role, reason="Rejoined while blacklisted")
            except discord.HTTPException as exc:
                logging.getLogger("orbat").error(
                    "Couldn't give the blacklist role back to %s: %r", member.id, exc)
                continue
            if item["end"] != "Never":  # so the timer lifts it on time
                entry = {"guild_id": member.guild.id, "user_id": member.id,
                         "role_id": role.id, "end": item["end"]}
                async with lock:
                    if not any(e["user_id"] == member.id and e["role_id"] == role.id
                               for e in state["blacklists"]):
                        state["blacklists"].append(entry)
                        save_state(state)
            await command_log.record(
                "Blacklisted person rejoined", bot.user, member.id,
                {"Blacklist": kind, "Ends": item["end"]}, added=[role.id])

    bot.add_listener(restore_blacklist, "on_member_join")
