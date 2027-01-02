"""/adduser and /removeuser: add or remove rows on the roster sheet."""

import asyncio
import json
import os
import re
import time
from pathlib import Path

import discord
from discord import app_commands

import command_log
from confirm import Confirm, sure_embed
from orbat_check import (NORMAL_RANK_IDS, RANK_LEVELS, SECTION_ROLE_IDS, SPECIAL_IDS,
                         SPECIAL_RANKS, TRACKS, simple)

# Roles the bot took, per person and tab, so /revert can give them back.
REMOVED_FILE = Path(__file__).with_name("removed_roles.json")


def load_removed() -> dict:
    try:
        return json.loads(REMOVED_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_removed(data: dict) -> None:
    tmp = REMOVED_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, REMOVED_FILE)


# Removed along with that tab, besides its rank roles.
SERVICER_STAFF_ID = 1565995330821038181
SUPPORT_STAFF_ID = 1575520786561761462
# Removed only when someone is no longer on any tab, besides the Staff role.
GENERAL_ROLE_IDS = {SECTION_ROLE_IDS["headmanager"]}

TABS = ("Servicers", "Promoters", "Moderators")
BLACKLIST_IDS = {"Staff": 1560591916654006403, "Mod": 1567191725095788794}


def parse_user_id(text: str) -> int | None:
    """A typed Discord ID, or a pasted mention."""
    match = re.fullmatch(r"\s*(?:<@!?(\d{15,20})>|(\d{15,20}))\s*", text)
    return int(match.group(1) or match.group(2)) if match else None
NOT_UPDATED = "The Apps Script isn't updated for this command yet."
ERRORS = {
    "already_listed": "That person is already on that tab.",
    "section_not_found": "That tab has no section with that name.",
    "section_has_no_row_to_copy": "That section has no row to copy. Add one by hand first.",
    "tab_not_found": "That tab wasn't found.",
    "blacklisted": "That person is blacklisted, so they weren't added.",
    "not_listed": "They aren't on that tab.",
    "listed_twice": "They're on that tab twice. Fix the sheet first.",
    "same_section": "They already have that rank.",
}


def without_blacklisted(member, role_ids, mod_id: int) -> list:
    """Drop roles a blacklisted person must not get back."""
    held = {r.id for r in member.roles}
    if BLACKLIST_IDS["Staff"] in held:
        return []
    if BLACKLIST_IDS["Mod"] in held:
        banned = {SECTION_ROLE_IDS[name] for name in TRACKS["Moderators"]} | {mod_id}
        return [r for r in role_ids if r not in banned]
    return list(role_ids)


def move_roles(tab: str, old: str, new: str, roles: dict, held: set,
               staff_id: int, mod_id: int) -> tuple[list, list]:
    """(add, remove) role IDs for moving someone between two sections of a tab."""
    after = roles_to_give(tab, new, roles, staff_id, mod_id)
    # Special titles are dropped by any move that doesn't pick them again.
    special = ([r for r in SPECIAL_IDS.values() if r in held and r not in after]
               if tab == "Servicers" else [])
    if not after:
        return [], special  # manager and ownership roles are changed by hand
    before = roles_to_give(tab, old, roles, staff_id, mod_id)
    add = [r for r in after if r not in held and r in roles]
    remove = [r for r in before
              if r in NORMAL_RANK_IDS and r not in after and r in held]
    return add, remove + special


def is_manager_section(name: str) -> bool:
    return any(word in simple(name) for word in ("manager", "headof", "headmod"))


def rank_level(name: str):
    """Position in its track. Special titles sit just above Elite Servicer."""
    if "ownership" in simple(name):
        return 10
    if simple(name) == "headmanager":
        return 5
    if simple(name) == "trialmanager":  # above every special title
        return 3.8
    if simple(name) in SPECIAL_IDS:
        place = list(SPECIAL_IDS).index(simple(name)) + 1
        return RANK_LEVELS[SECTION_ROLE_IDS["eliteservicer"]][1] + place / 10
    found = RANK_LEVELS.get(SECTION_ROLE_IDS.get(simple(name)))
    return found and found[1]


def wrong_direction(promote: bool, old: str, new: str) -> bool:
    """True if /promote would go down or /demote would go up. Unknown ranks pass."""
    levels = [rank_level(n) for n in (old, new)]
    if None in levels:
        return False
    return levels[1] < levels[0] if promote else levels[1] > levels[0]


def roles_to_remove(removed: set, remaining: set, staff_id: int, mod_id: int) -> set:
    """Role IDs that go with the removed tabs. Strike and Ownership roles stay."""
    extra = {
        "Servicers": {SERVICER_STAFF_ID}, "Promoters": {SUPPORT_STAFF_ID},
        "Moderators": {mod_id},
    }
    found = set()
    for tab in removed - remaining:
        found |= {SECTION_ROLE_IDS[name] for name in TRACKS[tab]} | extra.get(tab, set())
        if tab == "Servicers":
            found |= set(SPECIAL_IDS.values()) | {SECTION_ROLE_IDS["trialmanager"]}
    if removed and not remaining:
        found |= GENERAL_ROLE_IDS | {staff_id}
    return found


def roles_to_give(tab: str, section: str, roles: dict, staff_id: int, mod_id: int) -> list:
    """Role IDs for a new row. Empty for manager and ownership sections.

    roles maps role ID to name, to find a rank role that has no saved ID.
    """
    name = simple(section)
    if tab == "Servicers" and name in SPECIAL_IDS:
        return [SPECIAL_IDS[name], SECTION_ROLE_IDS["eliteservicer"],
                staff_id, SERVICER_STAFF_ID]
    if "manager" in name or "headof" in name or "headmod" in name or "ownership" in name:
        return []  # management roles are given by hand
    rank = SECTION_ROLE_IDS.get(name)
    if rank is None:
        rank = next((rid for rid, n in roles.items() if simple(n) == name), None)
        if rank not in NORMAL_RANK_IDS:
            rank = None  # never hand out an unknown role just because names match
    general = {
        "Servicers": [staff_id, SERVICER_STAFF_ID],
        "Promoters": [staff_id, SUPPORT_STAFF_ID],
        "Moderators": [mod_id],
    }[tab]
    return ([rank] if rank else []) + general


def setup(bot, *, post_to_sheet, has_allowed_role, can_change_tab, parse_date,
          today_date, date_format, start_date_choices, clear_loa, is_ownership, staff_id, mod_id,
          is_senior=None):
    is_senior = is_senior or is_ownership  # who may move people in or out of manager
    cache = {"sections": {}, "time": 0.0, "task": None}

    def succeeded(status, data):
        return status == 200 and isinstance(data, dict) and data.get("ok")

    async def refresh_sections():
        status, data = await post_to_sheet({"type": "sections"})
        if succeeded(status, data) and "sections" in data:
            cache["sections"] = data["sections"]
            cache["time"] = time.monotonic()

    def start_refresh():
        # Suggestions must answer within 3 seconds, so the sheet is read in the background.
        if cache["task"] is None or cache["task"].done():
            if time.monotonic() - cache["time"] > 120:
                cache["task"] = asyncio.create_task(refresh_sections())

    async def warm_up():
        start_refresh()

    bot.add_listener(warm_up, "on_ready")

    async def section_choices(interaction: discord.Interaction, current: str):
        start_refresh()
        tab = getattr(interaction.namespace, "tab", None)
        names = cache["sections"].get(tab, [])
        if tab == "Servicers":
            names = list(names) + list(SPECIAL_RANKS)
        return [
            app_commands.Choice(name=n[:100], value=n[:100])
            for n in names if current.lower() in n.lower()
        ][:25]

    @bot.tree.command(name="adduser", description="Add a staff member to the roster and give their roles")
    @app_commands.guild_only()
    @app_commands.describe(
        member="Who to add (fills in username and Discord ID)",
        tab="Sheet tab",
        section="Rank (section on that tab) to add them to",
        timezone="For example UTC+2",
        status="Defaults to Active",
        last_movement="When they joined this rank, DD/MM/YYYY (defaults to today)",
        vouches="Servicers only",
        notes="Optional note",
    )
    @app_commands.rename(section="rank", last_movement="movement")
    @app_commands.choices(
        tab=[app_commands.Choice(name=t, value=t) for t in TABS],
        status=[app_commands.Choice(name=s, value=s) for s in ("Active", "On Trial")],
    )
    @app_commands.autocomplete(section=section_choices, last_movement=start_date_choices)
    async def adduser(
        interaction: discord.Interaction,
        member: discord.Member,
        tab: app_commands.Choice[str],
        section: str,
        timezone: app_commands.Range[str, 1, 20],
        status: app_commands.Choice[str] | None = None,
        last_movement: str | None = None,
        vouches: app_commands.Range[int, 0, 9999] | None = None,
        notes: app_commands.Range[str, 1, 200] | None = None,
    ):
        manager = is_manager_section(section)
        if manager and not is_senior(interaction.user):
            await interaction.response.send_message(
                "Only **Ownership** or a **Server Manager** can add managers.",
                ephemeral=True)
            return
        allowed = has_allowed_role(interaction.user) and (
            tab.value != "Moderators" or manager
            or can_change_tab(interaction.user, "Moderators")
        )
        if not allowed:
            await interaction.response.send_message(
                "You don't have permission to add people to that tab.", ephemeral=True)
            return
        if "ownership" in section.lower() and not is_ownership(interaction.user):
            await interaction.response.send_message(
                "Only **Ownership** or the server owner can add people to that section.",
                ephemeral=True)
            return
        moved = parse_date(last_movement) if last_movement else today_date()
        if not moved:
            await interaction.response.send_message(
                "Invalid date. Use `DD/MM/YYYY`.", ephemeral=True)
            return
        await interaction.response.defer()
        payload = {
            "type": "add_user",
            "tab": tab.value,
            "section": section,
            "user_id": str(member.id),
            "username": member.name,
            "timezone": timezone,
            "status": status.value if status else "Active",
            "last_movement": moved.strftime(date_format),
            "vouches": vouches,
            "notes": notes,
            "issuer": str(interaction.user),
        }
        # Ask first if this will hand out roles.
        coming = new_roles(interaction.guild, member, tab.value, section)
        if not coming:
            await interaction.followup.send(
                await add_row(interaction, member, payload),
                allowed_mentions=discord.AllowedMentions.none())
            return
        embed = discord.Embed(
            title="⚠️ Are you sure?",
            description=f"Add {member.mention} to **{tab.value}**, {section}.",
            colour=0x73121F,
        )
        embed.add_field(
            name="Roles they will get",
            value=", ".join(f"<@&{role_id}>" for role_id in coming), inline=False)
        await interaction.followup.send(
            embed=embed, view=ConfirmAdd(interaction.user.id, member, payload))

    def new_roles(guild, member, tab: str, section: str) -> list:
        """Role IDs /adduser would add to this person."""
        held = {r.id for r in member.roles}
        if blacklisted(held, tab):
            return []
        names = {r.id: r.name for r in guild.roles if not r.is_default()}
        return [
            role_id for role_id in roles_to_give(tab, section, names, staff_id, mod_id)
            if role_id not in held and role_id in names
        ]

    def blacklisted(held: set, tab: str):
        """The blacklist that stops roles being given, if any."""
        for kind, role_id in BLACKLIST_IDS.items():
            if role_id in held and (kind == "Staff" or tab == "Moderators"):
                return kind
        return None

    async def add_row(interaction, member, payload: dict) -> str:
        """Write the row, give the roles and describe what happened."""
        code, data = await post_to_sheet(payload)
        if succeeded(code, data) and "section" in data:
            text = f"Added {member.mention} to **{payload['tab']}**, {data['section']}."
            role_text, given = await give_roles(
                interaction.guild, member, payload["tab"], data["section"], interaction.user)
            await command_log.record(
                "/adduser", interaction.user, member.id,
                {
                    "Rank": data["section"], "Status": payload["status"],
                    "Timezone": payload["timezone"], "Movement": payload["last_movement"],
                    "Vouches": payload["vouches"], "Notes": payload["notes"],
                },
                added=given, tabs=[payload["tab"]],
                undo={"type": "add_user", "user_id": member.id,
                      "tab": payload["tab"], "roles": given},
                needs="ownership" if "ownership" in data["section"].lower()
            else "senior" if is_manager_section(data["section"]) else "")
            return text + role_text
        if succeeded(code, data):
            return NOT_UPDATED
        error = data.get("error") if isinstance(data, dict) else None
        return ERRORS.get(
            error, f"Couldn't add them (status `{code}`). Check the sheet before retrying.")

    class ConfirmAdd(discord.ui.View):
        def __init__(self, issuer_id: int, member, payload: dict):
            super().__init__(timeout=60)
            self.issuer_id, self.member, self.payload = issuer_id, member, payload
            self.used = False

        async def interaction_check(self, interaction: discord.Interaction) -> bool:
            if interaction.user.id != self.issuer_id:
                await interaction.response.send_message(
                    "Only the person who ran the command can answer.", ephemeral=True)
                return False
            return True

        @discord.ui.button(label="Yes, add them", style=discord.ButtonStyle.success)
        async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
            if self.used:
                return
            self.used = True
            self.stop()
            await interaction.response.edit_message(content="Adding…", view=None)
            await interaction.edit_original_response(
                content=await add_row(interaction, self.member, self.payload),
                embed=None, allowed_mentions=discord.AllowedMentions.none())

        @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
        async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
            self.used = True
            self.stop()
            await interaction.response.edit_message(
                content="Cancelled. Nothing was added.", embed=None, view=None)

    async def give_roles(guild, member, tab: str, section: str, issuer) -> str:
        """Give the roles for a new row and describe what happened."""
        held = {r.id for r in member.roles}
        kind = blacklisted(held, tab)
        if kind:
            return f"\n⚠️ They have the **{kind} blacklist** role, so no roles were given.", []
        names = {r.id: r.name for r in guild.roles if not r.is_default()}
        wanted = roles_to_give(tab, section, names, staff_id, mod_id)
        if not wanted:
            return "\nNo roles given: management roles are added by hand.", []
        given, given_ids, failed = [], [], []
        for role_id in wanted:
            role = guild.get_role(role_id)
            if role is None:
                failed.append(f"a missing role (`{role_id}`)")
            elif role_id not in held:
                try:
                    await member.add_roles(role, reason=f"Added to the roster by {issuer}")
                    given.append(role.name)
                    given_ids.append(role_id)
                except discord.HTTPException:
                    failed.append(role.name)
        text = f"\nRoles given: {', '.join(given) or 'none, they already had them'}."
        if not given and failed:
            text = ""
        if not NORMAL_RANK_IDS & set(wanted):
            text += f"\n⚠️ I found no rank role for **{section}**, so add that one by hand."
        if failed:
            text += (f"\n⚠️ I couldn't add: {', '.join(failed)}. "
                     "My role needs Manage Roles and must be above them.")
        return text, given_ids

    async def held_roles(guild, user_id: int, role_ids: set):
        """The member and which of these roles they have. (None, []) if they left."""
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            return None, []
        return member, [r for r in member.roles if r.id in role_ids]

    def remember(user_id: int, tabs: list, taken: set) -> None:
        data = load_removed()
        entry = data.setdefault(str(user_id), {})
        for tab in tabs:
            entry[tab] = sorted(taken & roles_to_remove({tab}, set(), staff_id, mod_id))
        save_removed(data)

    async def restore_roles(guild, user_id: int, tab: str, issuer) -> tuple[str, list]:
        """Give back the roles taken when they were removed from this tab."""
        data = load_removed()
        role_ids = data.get(str(user_id), {}).get(tab)
        if not role_ids:
            return "I have no record of roles taken, so check their roles by hand.", []
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            return "They're not in the server, so no roles were given back.", []
        except discord.HTTPException:
            return "I couldn't reach them, so give the roles back by hand.", []
        allowed = without_blacklisted(member, role_ids, mod_id)
        blocked = len(allowed) < len(role_ids)
        role_ids = allowed
        given, given_ids, failed = [], [], []
        for role_id in role_ids:
            role = guild.get_role(role_id)
            if role is None:
                continue
            try:
                await member.add_roles(role, reason=f"Removal reverted by {issuer}")
                given.append(role.name)
                given_ids.append(role_id)
            except discord.HTTPException:
                failed.append(role.name)
        if not failed:
            del data[str(user_id)][tab]
            save_removed(data)
        text = f"Roles given back: {', '.join(given) or 'none'}."
        if failed:
            text += f" I couldn't add: {', '.join(failed)}."
        if blocked:
            text += "\n⚠️ They're blacklisted, so some roles were not given back."
        return text, given_ids

    async def strip_roles(guild, user_id: int, role_ids: set, issuer, tabs: list) -> tuple[str, list]:
        """Remove the roles one by one and describe what happened."""
        try:
            member, roles = await held_roles(guild, user_id, role_ids)
        except discord.HTTPException:
            return " I couldn't check their roles, so remove those by hand.", []
        removed, failed, taken = [], [], set()
        for role in roles:
            try:
                await member.remove_roles(role, reason=f"Removed from the roster by {issuer}")
                removed.append(role.name)
                taken.add(role.id)
            except discord.HTTPException:
                failed.append(role.name)
        remember(user_id, tabs, taken)
        text = f" Roles removed: {', '.join(removed)}." if removed else ""
        if failed:
            text += (f" I couldn't remove: {', '.join(failed)}. "
                     "My role needs Manage Roles and must be above them.")
        return text, sorted(taken)

    class ConfirmRemove(discord.ui.View):
        def __init__(self, issuer_id: int, user_id: int, tabs: list, sections: list):
            super().__init__(timeout=60)
            self.issuer_id = issuer_id
            self.user_id = user_id
            self.tabs = tabs
            self.sections = sections
            self.used = False

        async def interaction_check(self, interaction: discord.Interaction) -> bool:
            if interaction.user.id != self.issuer_id:
                await interaction.response.send_message(
                    "Only the person who ran the command can answer.", ephemeral=True)
                return False
            return True

        @discord.ui.button(label="Yes, remove", style=discord.ButtonStyle.danger)
        async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
            if self.used:
                return
            self.used = True
            self.stop()
            await interaction.response.edit_message(content="Removing…", view=None)
            code, data = await post_to_sheet({
                "type": "remove_user",
                "user_id": str(self.user_id),
                "tabs": self.tabs,
                "issuer": str(interaction.user),
            })
            if succeeded(code, data) and "removed" in data:
                text = f"Removed {data['removed']} row(s) for ID `{self.user_id}`."
                taken = []
                # Look again, so roles still needed for another tab are kept.
                found_code, found = await post_to_sheet(
                    {"type": "find_user", "user_id": str(self.user_id)})
                if not (succeeded(found_code, found) and "rows" in found):
                    text += " I couldn't check their other tabs, so no roles were removed."
                elif data["removed"]:
                    remaining = {r["tab"] for r in found["rows"]}
                    role_text, taken = await strip_roles(
                        interaction.guild,
                        self.user_id,
                        roles_to_remove(set(self.tabs), remaining, staff_id, mod_id),
                        interaction.user,
                        self.tabs,
                    )
                    text += role_text
                    if not remaining and not await clear_loa(interaction.guild_id, self.user_id):
                        text += " The LOA role could not be removed."
                if data["removed"]:
                    cases = data.get("cases") or []
                    await command_log.record(
                        "/removeuser", interaction.user, self.user_id,
                        {"Rank": ", ".join(self.sections),
                         "Rows removed": data["removed"]},
                        removed=taken, tabs=self.tabs,
                        undo={"type": "cases", "cases": cases, "give": taken}
                        if cases else None,
                        needs="ownership" if any(
                            "ownership" in s.lower() for s in self.sections) else "")
            else:
                text = f"Removal failed (status `{code}`). Check the sheet before retrying."
            await interaction.edit_original_response(
                content=text, embed=None, allowed_mentions=discord.AllowedMentions.none())

        @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
        async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
            self.used = True
            self.stop()
            await interaction.response.edit_message(
                content="Cancelled. Nothing was removed.", embed=None, view=None)

    @bot.tree.command(name="removeuser", description="Remove a staff member from the roster")
    @app_commands.guild_only()
    @app_commands.describe(
        user_id="Their Discord ID (works for people who left or were banned)",
        tab="Only this tab (defaults to every tab they're on)",
    )
    @app_commands.choices(tab=[app_commands.Choice(name=t, value=t) for t in TABS])
    async def removeuser(
        interaction: discord.Interaction,
        user_id: str,
        tab: app_commands.Choice[str] | None = None,
    ):
        if not has_allowed_role(interaction.user):
            await interaction.response.send_message(
                "You don't have permission to use this command.", ephemeral=True)
            return
        target_id = parse_user_id(user_id)
        if target_id is None:
            await interaction.response.send_message(
                "That isn't a Discord ID. It's a long number, for example `123456789012345678`.",
                ephemeral=True)
            return
        await interaction.response.defer()
        code, data = await post_to_sheet({"type": "find_user", "user_id": str(target_id)})
        if not succeeded(code, data):
            await interaction.followup.send(f"Couldn't read the sheet (status `{code}`).")
            return
        if "rows" not in data:
            await interaction.followup.send(NOT_UPDATED)
            return
        rows = [r for r in data["rows"] if tab is None or r["tab"] == tab.value]
        if not rows:
            await interaction.followup.send("No row with that Discord ID was found.")
            return
        tabs = sorted({r["tab"] for r in rows})
        if "Moderators" in tabs and not can_change_tab(interaction.user, "Moderators"):
            await interaction.followup.send(
                "Removing them from Moderators needs Head of Mod, Ownership or the server "
                "owner. Pick another tab with the `tab` option.")
            return
        if (any("ownership" in r["section"].lower() for r in rows)
                and not is_ownership(interaction.user)):
            await interaction.followup.send(
                "They're in an Ownership section, so only Ownership or the server owner "
                "can remove them there. Pick another tab with the `tab` option.")
            return
        embed = discord.Embed(
            title="⚠️ Are you sure you want to remove them?",
            description="\n".join(
                f"• **{r['tab']}**, {r['section'] or 'no section'}: {r['username']}"
                for r in rows
            )[:4000],
            colour=0x73121F,
        )
        embed.add_field(name="Discord", value=f"<@{target_id}>\nID `{target_id}`")
        # Show which roles will go before anyone presses Remove.
        remaining = {r["tab"] for r in data["rows"]} - set(tabs)
        try:
            member, roles = await held_roles(
                interaction.guild, target_id,
                roles_to_remove(set(tabs), remaining, staff_id, mod_id))
            listed = ", ".join(r.mention for r in roles) or "None"
            if member is None:
                listed = "None, they're not in the server"
        except discord.HTTPException:
            listed = "Couldn't check"
        embed.add_field(name="Roles that will be removed", value=listed[:1024], inline=False)
        await interaction.followup.send(
            embed=embed, view=ConfirmRemove(
                interaction.user.id, target_id, tabs,
                sorted({r["section"] for r in rows if r["section"]})))

    async def move(interaction, member, tab: str, section: str, status, promote: bool):
        word = "promote" if promote else "demote"

        async def refuse(text):
            await interaction.response.send_message(text, ephemeral=True)

        moderators = (tab != "Moderators"
                      or can_change_tab(interaction.user, "Moderators"))
        if not has_allowed_role(interaction.user) or not (
                moderators or is_senior(interaction.user)):
            await refuse("You don't have permission to change that tab.")
            return
        if member.id == interaction.user.id:
            await refuse(f"You can't {word} yourself.")
            return
        await interaction.response.defer()
        code, data = await post_to_sheet({"type": "find_user", "user_id": str(member.id)})
        if not (succeeded(code, data) and "rows" in data):
            await interaction.followup.send(f"Couldn't read the sheet (status `{code}`).")
            return
        rows = [r for r in data["rows"] if r["tab"] == tab]
        if len(rows) != 1:
            await interaction.followup.send(
                ERRORS["listed_twice" if rows else "not_listed"])
            return
        old = rows[0]["section"]
        if tab == "Servicers" and simple(old) == "eliteservicer":
            held_ids = {r.id for r in member.roles}
            old = next((n for n, r in reversed(SPECIAL_RANKS.items()) if r in held_ids), old)
        # Elite rows are left to the sheet, which can see the title in Notes.
        if simple(old) == simple(section) and simple(section) != "eliteservicer":
            await interaction.followup.send(ERRORS["same_section"])
            return
        manager = any(is_manager_section(n) for n in (old, section))
        if manager and not is_senior(interaction.user):
            await interaction.followup.send(
                "Only **Ownership** or a **Server Manager** can change manager ranks.")
            return
        if not manager and not moderators:
            await interaction.followup.send("You don't have permission to change that tab.")
            return
        # Server Managers may move other managers, never Ownership.
        if (has_allowed_role(member) and not is_ownership(interaction.user)
                and (not manager or is_ownership(member))):
            await interaction.followup.send(
                f"Only **Ownership** or the server owner can {word} management.")
            return
        if (any("ownership" in n.lower() for n in (old, section))
                and not is_ownership(interaction.user)):
            await interaction.followup.send(
                "Only **Ownership** or the server owner can change Ownership sections.")
            return
        if wrong_direction(promote, old, section):
            other = "demote" if promote else "promote"
            await interaction.followup.send(
                f"**{section}** is the wrong way from **{old}**. Use `/{other}`.")
            return
        names = {r.id: r.name for r in interaction.guild.roles if not r.is_default()}
        held = {r.id for r in member.roles}
        add, remove = move_roles(tab, old, section, names, held, staff_id, mod_id)
        add = without_blacklisted(member, add, mod_id)

        async def go(press):
            today = today_date().strftime(date_format)
            code, data = await post_to_sheet({
                "type": "move_user", "tab": tab, "section": section,
                "user_id": str(member.id), "status": status or "Active",
                "last_movement": today, "action": word.upper(),
                "issuer": str(press.user),
            })
            if not (succeeded(code, data) and "previous" in data):
                error = data.get("error") if isinstance(data, dict) else None
                await press.followup.send(ERRORS.get(
                    error,
                    NOT_UPDATED if succeeded(code, data) else
                    f"Couldn't move them (status `{code}`). Check the sheet before retrying."))
                return
            problem = await command_log.change_roles(
                press.guild, member.id, give=add, take=remove,
                reason=f"{word.title()}d by {press.user}")
            text = f"{member.mention}: **{data['from']}** → **{data['to']}**."
            if not roles_to_give(tab, data["to"], names, staff_id, mod_id):
                text += "\nManagement roles are changed by hand."
            elif problem:
                text += problem.replace("Roles put back.", "Roles updated.")
            if is_manager_section(data["from"]) and not is_manager_section(data["to"]):
                text += "\n⚠️ Remove their manager role by hand."
            await press.followup.send(text, allowed_mentions=discord.AllowedMentions.none())
            await command_log.record(
                f"/{word}", press.user, member.id,
                {"From": data["from"], "To": data["to"], "Status": status or "Active"},
                added=add, removed=remove, tabs=[tab],
                undo={"type": "move", "user_id": member.id, "tab": tab,
                      "section": data.get("from_section", data["from"]),
                      "previous": data["previous"],
                      "give": remove, "take": add},
                needs="ownership" if is_ownership(member)
                or any("ownership" in n.lower() for n in (old, section))
                else "senior" if manager
                else "ownership" if has_allowed_role(member) else "")

        await interaction.followup.send(
            embed=sure_embed(
                f"{word.title()} {member.mention} on **{tab}**: **{old}** → **{section}**?",
                Roles_added=", ".join(f"<@&{r}>" for r in add),
                Roles_removed=", ".join(f"<@&{r}>" for r in remove)),
            view=Confirm(interaction.user.id, f"Yes, {word}", go))

    def move_command(name: str, promote: bool):
        @bot.tree.command(name=name, description=f"{name.title()} a staff member")
        @app_commands.guild_only()
        @app_commands.describe(
            member="Who to move", tab="Sheet tab", section="Their new rank",
            status="Defaults to Active")
        @app_commands.rename(section="rank")
        @app_commands.choices(
            tab=[app_commands.Choice(name=t, value=t) for t in TABS],
            status=[app_commands.Choice(name=s, value=s) for s in ("Active", "On Trial")])
        @app_commands.autocomplete(section=section_choices)
        async def command(
            interaction: discord.Interaction,
            member: discord.Member,
            tab: app_commands.Choice[str],
            section: str,
            status: app_commands.Choice[str] | None = None,
        ):
            await move(interaction, member, tab.value, section,
                       status.value if status else None, promote)

    move_command("promote", True)
    move_command("demote", False)

    async def reverse_move(interaction, undo: dict):
        previous = undo["previous"]
        code, data = await post_to_sheet({
            "type": "move_user", "tab": undo["tab"], "section": undo["section"],
            "user_id": str(undo["user_id"]), "status": previous["status"],
            "last_movement": previous["last_movement"], "notes": previous["notes"],
            "action": "REVERT", "issuer": str(interaction.user),
        })
        if not (succeeded(code, data) and "previous" in data):
            why = data.get("error") if isinstance(data, dict) else code
            return False, f"Nothing was reversed (`{why}`)."
        text = f"Moved them back to {data['to']}."
        text += await command_log.change_roles(
            interaction.guild, undo["user_id"], give=undo["give"], take=undo["take"],
            reason=f"Reversed by {interaction.user}", filtered=True)
        return True, text

    command_log.handlers["move"] = reverse_move

    async def reverse_add(interaction, undo: dict):
        code, data = await post_to_sheet({
            "type": "remove_user", "user_id": str(undo["user_id"]),
            "tabs": [undo["tab"]], "issuer": str(interaction.user),
        })
        if not (succeeded(code, data) and data.get("removed")):
            return False, f"Nothing was reversed: no row was removed (status `{code}`)."
        take = list(undo["roles"])
        code, found = await post_to_sheet(
            {"type": "find_user", "user_id": str(undo["user_id"])})
        if not succeeded(code, found) or found.get("rows"):
            take = [r for r in take if r != staff_id]  # still needed elsewhere
        text = f"Removed them from {undo['tab']} again."
        text += await command_log.change_roles(
            interaction.guild, undo["user_id"], take=take,
            reason=f"Reversed by {interaction.user}")
        return True, text.replace("Roles put back.", "Roles taken off.")

    command_log.handlers["add_user"] = reverse_add
    command_log.filters.append(
        lambda member, role_ids: without_blacklisted(member, role_ids, mod_id))
    return restore_roles
