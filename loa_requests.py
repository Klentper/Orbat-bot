"""LOA requests with Approve/Deny buttons and a temporary LOA role."""

import asyncio
import json
import logging
import os
from datetime import date, datetime
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

import command_log

STATE_FILE = Path(__file__).with_name("loa_state.json")
GARNET = 0x73121F  # dark red side bar on every LOA request card


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"requests": {}, "roles": []}


def save_state(state: dict) -> None:
    # Write to a temporary file first so a crash cannot leave a half-written file.
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def setup(bot, *, post_to_sheet, has_allowed_role, can_approve_over_14_days,
          parse_date, timezone, date_format, start_date_choices,
          can_change_tab, may_change_tab, mod_tab_denied, is_ownership):
    role_id = int(os.environ.get("LOA_ROLE_ID") or 1531329652386431056)
    channel_id = int(os.environ.get("LOA_REQUEST_CHANNEL_ID") or 1574132067976085697)
    state = load_state()
    busy: set[str] = set()  # requests currently being approved or denied
    role_lock = asyncio.Lock()

    def today() -> date:
        return datetime.now(timezone).date()

    def current_loa(user_id: int, guild_id: int):
        """The approved LOA this person is on today, if the bot has a record of it."""
        now = today()
        running = [
            e for e in state["roles"]
            if e["user_id"] == user_id and e["guild_id"] == guild_id
            and parse_date(e["start_date"]) <= now <= parse_date(e["end_date"])
        ]
        return max(running, key=lambda e: parse_date(e["end_date"]), default=None)

    def needs_ownership(request: dict) -> bool:
        """Extensions over 7 days, or bringing the LOA to 14 days or more."""
        end = parse_date(request["end_date"])
        added = (end - parse_date(request["old_end_date"])).days
        total = (end - parse_date(request["start_date"])).days + 1
        return added > 7 or total >= 14

    async def may_decide(interaction: discord.Interaction, request: dict) -> str | None:
        """Why this person can't approve or deny the request, or None if they can."""
        try:
            target = await interaction.guild.fetch_member(int(request["user_id"]))
        except discord.HTTPException:
            target = None
        if not await may_change_tab(interaction.user, request["tab"], target):
            return mod_tab_denied
        if request.get("kind") == "extension":
            if needs_ownership(request) and not is_ownership(interaction.user):
                return "This extension needs **Ownership** or the server owner."
            return None
        days = (parse_date(request["end_date"]) - parse_date(request["start_date"])).days + 1
        if days > 14 and not can_approve_over_14_days(interaction.user):
            return "LOAs over 14 days need Server Manager, Ownership or Server Owner."
        return None

    async def check_cooldown(request: dict):
        status, data = await post_to_sheet({
            "type": "loa_check",
            "user_id": request["user_id"],
            "username": request["username"],
            "display_name": request["display_name"],
            "start_date": request["start_date"],
            "end_date": request["end_date"],
            "tab": request["tab"],
        })
        if status == 200 and isinstance(data, dict) and data.get("ok"):
            return bool(data.get("cdActive") or data.get("cd_active") or data.get("isRed")), None
        return False, f"status `{status}`: `{str(data)[:300]}`"

    async def sync_roles() -> list[str]:
        """Give the role when an LOA starts and take it back once it has ended."""
        problems = []
        async with role_lock:
            now = today()
            for entry in list(state["roles"]):
                start = parse_date(entry["start_date"])
                end = parse_date(entry["end_date"])
                expired = now > end
                if not expired and (now < start or entry["granted"]):
                    continue
                try:
                    guild = bot.get_guild(entry["guild_id"])
                    role = guild.get_role(entry["role_id"]) if guild else None
                    if role is None:
                        raise LookupError("LOA role not found")
                    member = await guild.fetch_member(entry["user_id"])
                    if not expired:
                        await member.add_roles(role, reason="LOA started")
                        entry["granted"] = True
                    else:
                        still_away = any(
                            other is not entry
                            and other["user_id"] == entry["user_id"]
                            and other["guild_id"] == entry["guild_id"]
                            and parse_date(other["start_date"]) <= now <= parse_date(other["end_date"])
                            for other in state["roles"]
                        )
                        if entry["granted"] and not still_away:
                            await member.remove_roles(role, reason="LOA ended")
                        state["roles"].remove(entry)
                except discord.NotFound:
                    state["roles"].remove(entry)  # member left the server
                except (discord.HTTPException, LookupError) as exc:
                    problems.append(f"<@{entry['user_id']}>: {type(exc).__name__}")
                    logging.getLogger("orbat").error(
                        "LOA role update failed for %s: %s", entry["user_id"], exc)
                    continue
                save_state(state)
        return problems

    async def remove_role(guild_id: int, user_id: int) -> bool:
        """Take the LOA role off someone. False if Discord refused."""
        guild = bot.get_guild(guild_id)
        role = guild.get_role(role_id) if guild else None
        if role is None:
            return False
        try:
            member = await guild.fetch_member(user_id)
            await member.remove_roles(role, reason="LOA removed")
        except discord.NotFound:
            pass  # no longer in the server
        except discord.HTTPException:
            return False
        return True

    async def record_loa(guild_id: int, user_id: int, start_date: str,
                         end_date: str, tab: str | None) -> bool:
        """Remember an LOA and give or schedule the role. False if the role failed."""
        start, end = parse_date(start_date), parse_date(end_date)
        ok = True
        async with role_lock:
            # A new LOA replaces an overlapping one recorded for the same tab.
            replaced = [
                e for e in state["roles"]
                if e["user_id"] == user_id and e["guild_id"] == guild_id
                and (tab in (None, "All") or e.get("tab") in (None, "All", tab))
                and parse_date(e["start_date"]) <= end
                and parse_date(e["end_date"]) >= start
            ]
            for entry in replaced:
                state["roles"].remove(entry)
            if end >= today():
                state["roles"].append({
                    "guild_id": guild_id, "user_id": user_id, "role_id": role_id,
                    "start_date": start_date, "end_date": end_date,
                    "tab": tab, "granted": False,
                })
            if any(e["granted"] for e in replaced) and not start <= today() <= end:
                ok = await remove_role(guild_id, user_id)
            save_state(state)
        problems = await sync_roles()
        return ok and not any(f"<@{user_id}>" in p for p in problems)

    async def clear_loa(guild_id: int, user_id: int) -> bool:
        """Remove the role and forget every recorded or scheduled LOA."""
        async with role_lock:
            if not await remove_role(guild_id, user_id):
                return False
            state["roles"] = [
                e for e in state["roles"]
                if not (e["user_id"] == user_id and e["guild_id"] == guild_id)
            ]
            save_state(state)
        return True

    class RequestView(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=None)  # buttons keep working after restarts

        async def start_decision(self, interaction: discord.Interaction):
            key = str(interaction.message.id)
            request = state["requests"].get(key)
            error = None
            if not has_allowed_role(interaction.user):
                error = "You don't have permission to decide on LOA requests."
            elif request is None:
                error = "I have no saved record of this request. Please send a new /loarequest."
            elif key in busy:
                error = "Someone else is handling this request right now."
            elif str(interaction.user.id) == request["user_id"]:
                error = "You can't decide on your own request."
            if error:
                await interaction.response.send_message(error, ephemeral=True)
                return None, None
            busy.add(key)
            return key, request

        async def finish(self, interaction, key, approved: bool):
            state["requests"].pop(key, None)
            save_state(state)
            word = "Approved" if approved else "Denied"
            message = interaction.message
            if message.embeds:
                embed = message.embeds[0]
            else:  # request posted before embeds were added
                embed = discord.Embed(description=message.content)
            kind = "LOA extension" if "extension" in (embed.title or "") else "LOA request"
            embed.title = f"{'✅' if approved else '❌'} {kind}: {word}"
            embed.colour = GARNET
            for index in reversed(range(len(embed.fields))):
                if embed.fields[index].name == "Note":
                    embed.remove_field(index)
            embed.add_field(name=f"{word} by", value=interaction.user.mention, inline=False)
            # Edits through the button press itself, and removes both buttons.
            await interaction.edit_original_response(content=None, embed=embed, view=None)

        @discord.ui.button(label="Approve", style=discord.ButtonStyle.success,
                           custom_id="loa_request:approve")
        async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
            key, request = await self.start_decision(interaction)
            if key is None:
                return
            try:
                await interaction.response.defer()

                async def tell(text):
                    await interaction.followup.send(text, ephemeral=True)

                problem = await may_decide(interaction, request)
                if problem:
                    await tell(problem)
                    return
                extension = request.get("kind") == "extension"
                start = parse_date(request["start_date"])
                end = parse_date(request["end_date"])
                days = (end - start).days + 1
                if end < today():
                    await tell("These dates have already passed. Deny it and ask for a new request.")
                    return
                entry = None
                if extension:
                    entry = current_loa(int(request["user_id"]), interaction.guild_id)
                    if entry is None or entry["end_date"] != request["old_end_date"]:
                        await tell("That LOA has ended or changed. Deny this and ask for a new request.")
                        return
                    cd_active, error = False, None  # no cooldown check for extensions
                else:
                    cd_active, error = await check_cooldown(request)
                if error:
                    await tell(f"Could not check the LOA cooldown, so nothing was logged ({error}).")
                    return
                if cd_active and not request["cooldown_shown"]:
                    request["cooldown_shown"] = True
                    save_state(state)
                    await tell("A cooldown is now active for this person. Press **Approve** again to break it.")
                    return

                sheet_payload = {
                    "type": "loa",
                    "user_id": request["user_id"],
                    "username": request["username"],
                    "display_name": request["display_name"],
                    "logged_by_id": str(interaction.user.id),
                    "logged_by_name": interaction.user.display_name,
                    "issuer": str(interaction.user),
                    "start_date": request["start_date"],
                    "end_date": request["end_date"],
                    "duration_days": days,
                    "is_extension": extension or days > 7,
                    "cd_broken": cd_active,
                    "reason": request["reason"],
                    "tab": request["tab"],
                }
                status, data = await post_to_sheet(sheet_payload)
                if isinstance(data, dict) and data.get("error") == "member_not_found":
                    await tell(
                        "They aren't on that tab of the orbat, so nothing was logged. "
                        "Add them with `/adduser` and approve again, or deny this.")
                    return
                if not (status == 200 and isinstance(data, dict) and data.get("ok")):
                    await tell(
                        f"Sheet update failed (status `{status}`): `{str(data)[:300]}`\n"
                        "Check `/logs` before pressing Approve again."
                    )
                    return

                if extension:
                    entry["end_date"] = request["end_date"]
                    save_state(state)
                await self.finish(interaction, key, approved=True)
                await command_log.log_loa(
                    "LOA extension approved" if extension else "LOA request approved",
                    interaction.user, sheet_payload, data, role_id)
                if extension:
                    # Only this person's problems matter here.
                    tag = f"<@{request['user_id']}>"
                    role_ok = not any(tag in p for p in await sync_roles())
                else:
                    role_ok = await record_loa(
                        interaction.guild_id, int(request["user_id"]),
                        request["start_date"], request["end_date"], request["tab"])
                if not role_ok:
                    await tell(
                        "Logged, but the role could not be updated. Check that the bot "
                        "has Manage Roles and is above the LOA role."
                    )
            finally:
                busy.discard(key)

        @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger,
                           custom_id="loa_request:deny")
        async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
            key, request = await self.start_decision(interaction)
            if key is None:
                return
            try:
                await interaction.response.defer()

                async def tell(text):
                    await interaction.followup.send(text, ephemeral=True)

                # Denying needs the same rights as approving.
                problem = await may_decide(interaction, request)
                if problem:
                    await tell(problem)
                    return
                await self.finish(interaction, key, approved=False)
            finally:
                busy.discard(key)

    @bot.tree.command(name="loarequest", description="Request a Leave of Absence")
    @app_commands.guild_only()
    @app_commands.describe(
        start_date="Start date in DD/MM/YYYY format",
        end_date="End date in DD/MM/YYYY format",
        reason="Reason for the LOA",
        tab="Sheet tab to change (All includes Moderators)",
    )
    @app_commands.choices(tab=[
        app_commands.Choice(name=n, value=n)
        for n in ("Servicers", "Promoters", "Moderators", "All")
    ])
    @app_commands.autocomplete(start_date=start_date_choices)
    async def loarequest(
        interaction: discord.Interaction,
        start_date: str,
        end_date: str,
        reason: app_commands.Range[str, 1, 300],
        tab: app_commands.Choice[str],
    ):
        async def reply(text):
            await interaction.followup.send(text, ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        if not role_id or not channel_id:
            await reply("LOA requests aren't set up yet (missing role or channel ID).")
            return
        start, end = parse_date(start_date), parse_date(end_date)
        if not start or not end:
            await reply("Invalid date format. Use `DD/MM/YYYY`.")
            return
        if end < start or end < today():
            await reply("The end date can't be before the start date or in the past.")
            return
        if (end - start).days + 1 < 3:
            await reply("An LOA must be at least 3 days.")
            return
        user = interaction.user
        if any(role.id == role_id for role in user.roles):
            await reply("You're already on LOA. Use `/loaextend` to extend it.")
            return
        if any(r["user_id"] == str(user.id) for r in state["requests"].values()):
            await reply("You already have a request waiting for a decision.")
            return

        request = {
            "user_id": str(user.id),
            "username": user.name,
            "display_name": user.display_name,
            "start_date": start.strftime(date_format),
            "end_date": end.strftime(date_format),
            "reason": reason.strip(),
            "tab": None if tab.value == "All" else tab.value,
        }
        cd_active, error = await check_cooldown(request)
        if error:
            await reply(f"Couldn't check your LOA cooldown, so nothing was sent ({error}).")
            return
        request["cooldown_shown"] = cd_active

        days = (end - start).days + 1
        embed = discord.Embed(title="⏳ LOA request: Pending", colour=GARNET)
        embed.add_field(name="Member", value=user.mention, inline=False)
        embed.add_field(name="Start", value=request["start_date"])
        embed.add_field(name="End", value=request["end_date"])
        embed.add_field(name="Length", value=f"{days} days")
        embed.add_field(name="Tab", value=request["tab"] or "All")
        embed.add_field(
            name="Reason",
            value=discord.utils.escape_markdown(request["reason"]),
            inline=False,
        )
        notes = []
        # None as the approver asks: could an ordinary manager decide on this?
        if not can_change_tab(None, request["tab"], user):
            notes.append("⚠️ Only Head of Mod, Ownership or the server owner can decide on this one.")
        if cd_active:
            notes.append("⚠️ **LOA cooldown is active.** Approving breaks it.")
        if days > 14:
            notes.append("⚠️ Over 14 days: needs senior approval.")
        elif days > 7:
            notes.append("⚠️ Over 7 days: counts as an extension.")
        if notes:
            embed.add_field(name="Note", value="\n".join(notes), inline=False)

        try:
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            message = await channel.send(
                embed=embed, view=RequestView(),
            )
        except discord.HTTPException:
            await reply("I couldn't post in the request channel. I need View Channel, Send Messages and Embed Links there.")
            return
        state["requests"][str(message.id)] = request
        save_state(state)
        await reply("Your LOA request was sent.")

    @bot.tree.command(name="loaextend", description="Request an extension of your current LOA")
    @app_commands.guild_only()
    @app_commands.describe(
        new_end_date="New end date in DD/MM/YYYY format",
        reason="Reason for the extension",
    )
    async def loaextend(
        interaction: discord.Interaction,
        new_end_date: str,
        reason: app_commands.Range[str, 1, 300],
    ):
        async def reply(text):
            await interaction.followup.send(text, ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        user = interaction.user
        if not any(role.id == role_id for role in user.roles):
            await reply("You need the LOA role to request an extension. Use `/loarequest`.")
            return
        entry = current_loa(user.id, interaction.guild_id)
        if entry is None or "tab" not in entry:
            await reply("I don't have full details of your current LOA, so ask management to log the extension.")
            return
        new_end = parse_date(new_end_date)
        old_end = parse_date(entry["end_date"])
        if not new_end:
            await reply("Invalid date format. Use `DD/MM/YYYY`.")
            return
        if new_end <= old_end:
            await reply(f"The new end date must be after your current one (`{entry['end_date']}`).")
            return
        if any(r["user_id"] == str(user.id) for r in state["requests"].values()):
            await reply("You already have a request waiting for a decision.")
            return

        request = {
            "kind": "extension",
            "user_id": str(user.id),
            "username": user.name,
            "display_name": user.display_name,
            "start_date": entry["start_date"],
            "old_end_date": entry["end_date"],
            "end_date": new_end.strftime(date_format),
            "reason": reason.strip(),
            "tab": entry["tab"],
            "cooldown_shown": False,
        }
        added = (new_end - old_end).days
        total = (new_end - parse_date(entry["start_date"])).days + 1

        embed = discord.Embed(title="⏳ LOA extension: Pending", colour=GARNET)
        embed.add_field(name="Member", value=user.mention, inline=False)
        embed.add_field(name="Current end", value=entry["end_date"])
        embed.add_field(name="New end", value=request["end_date"])
        embed.add_field(name="Added", value=f"{added} day" + ("" if added == 1 else "s"))
        embed.add_field(name="Total length", value=f"{total} days")
        embed.add_field(name="Tab", value=request["tab"] or "All")
        embed.add_field(
            name="Reason",
            value=discord.utils.escape_markdown(request["reason"]),
            inline=False,
        )
        notes = []
        if not can_change_tab(None, request["tab"], user):
            notes.append("⚠️ Only Head of Mod, Ownership or the server owner can decide on this one.")
        if needs_ownership(request):
            notes.append("⚠️ Needs Ownership or the server owner.")
        if notes:
            embed.add_field(name="Note", value="\n".join(notes), inline=False)

        try:
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            message = await channel.send(embed=embed, view=RequestView())
        except discord.HTTPException:
            await reply("I couldn't post in the request channel. Check my permissions there.")
            return
        state["requests"][str(message.id)] = request
        save_state(state)
        await reply("Your extension request was sent.")

    @bot.tree.command(name="loaend", description="End someone's LOA early, on the sheet too")
    @app_commands.guild_only()
    async def loaend(interaction: discord.Interaction, member: discord.Member):
        if not has_allowed_role(interaction.user):
            await interaction.response.send_message(
                "You don't have permission to use this command.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        async def reply(text):
            await interaction.followup.send(text, ephemeral=True)

        if not await may_change_tab(interaction.user, None, member):
            await reply(mod_tab_denied)
            return
        status, data = await post_to_sheet({
            "type": "loa_end",
            "user_id": str(member.id),
            "issuer": str(interaction.user),
        })
        if not (status == 200 and isinstance(data, dict) and data.get("ok")):
            await reply(f"Couldn't update the sheet (status `{status}`), so nothing was changed.")
            return
        if "ended" not in data:
            await reply("The Apps Script isn't updated for `/loaend` yet, so nothing was changed.")
            return
        had_role = any(r.id == role_id for r in member.roles)
        sheet = (f"Ended {data['ended']} LOA row(s) on the sheet."
                 if data["ended"] else "No current LOA was found on the sheet.")
        cleared = await clear_loa(interaction.guild_id, member.id)
        role = "The LOA role is removed." if cleared else "I couldn't remove the LOA role."
        cases = data.get("cases") or []
        if data["ended"] or had_role:
            await command_log.record(
                "/loaend", interaction.user, member.id,
                {"Rows ended": data["ended"]},
                removed=[role_id] if had_role and cleared else [],
                tabs=data.get("tabs") or [],
                undo={"type": "cases", "cases": cases} if cases else None)
        await reply(f"{member.mention}: {sheet} {role}")

    @tasks.loop(minutes=10)
    async def role_timer():
        try:
            await sync_roles()
        except Exception as exc:  # keep the timer running
            logging.getLogger("orbat").error("LOA timer error: %r", exc)

    @role_timer.before_loop
    async def before_timer():
        await bot.wait_until_ready()

    async def setup_hook():
        bot.add_view(RequestView())
        role_timer.start()

    bot.setup_hook = setup_hook
    return record_loa, clear_loa
