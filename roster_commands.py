"""/adduser and /removeuser: add or remove rows on the roster sheet."""

import asyncio
import re
import time

import discord
from discord import app_commands

TABS = ("Servicers", "Promoters", "Moderators")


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
}


def setup(bot, *, post_to_sheet, has_allowed_role, can_change_tab, parse_date,
          today_date, date_format, start_date_choices, clear_loa, is_ownership):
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
        return [
            app_commands.Choice(name=n[:100], value=n[:100])
            for n in names if current.lower() in n.lower()
        ][:25]

    @bot.tree.command(name="adduser", description="Add a staff member to the roster")
    @app_commands.guild_only()
    @app_commands.describe(
        member="Who to add (fills in username and Discord ID)",
        tab="Sheet tab",
        section="Section on that tab",
        timezone="For example UTC+2",
        status="Defaults to Active",
        last_movement="DD/MM/YYYY, defaults to today",
        vouches="Servicers only",
        notes="Optional note",
    )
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
        allowed = has_allowed_role(interaction.user) and (
            tab.value != "Moderators" or can_change_tab(interaction.user, "Moderators")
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
        code, data = await post_to_sheet({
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
        })
        if succeeded(code, data) and "section" in data:
            await interaction.followup.send(
                f"Added {member.mention} to **{tab.value}**, {data['section']}.",
                allowed_mentions=discord.AllowedMentions.none())
        elif succeeded(code, data):
            await interaction.followup.send(NOT_UPDATED)
        else:
            error = data.get("error") if isinstance(data, dict) else None
            await interaction.followup.send(ERRORS.get(
                error, f"Couldn't add them (status `{code}`). Check the sheet before retrying."))

    class ConfirmRemove(discord.ui.View):
        def __init__(self, issuer_id: int, user_id: int, tabs: list):
            super().__init__(timeout=60)
            self.issuer_id = issuer_id
            self.user_id = user_id
            self.tabs = tabs
            self.used = False

        async def interaction_check(self, interaction: discord.Interaction) -> bool:
            if interaction.user.id != self.issuer_id:
                await interaction.response.send_message(
                    "Only the person who ran the command can answer.", ephemeral=True)
                return False
            return True

        @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger)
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
                # Keep the LOA role only if they are still listed on another tab.
                found_code, found = await post_to_sheet(
                    {"type": "find_user", "user_id": str(self.user_id)})
                if succeeded(found_code, found) and found.get("rows") == []:
                    if not await clear_loa(interaction.guild_id, self.user_id):
                        text += " The LOA role could not be removed."
                elif not succeeded(found_code, found):
                    text += " I couldn't check their LOA role, so use `/loaend` if needed."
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
            title="Remove from the roster?",
            description="\n".join(
                f"• **{r['tab']}**, {r['section'] or 'no section'}: {r['username']}"
                for r in rows
            )[:4000],
            colour=0x73121F,
        )
        embed.add_field(name="Discord", value=f"<@{target_id}>\nID `{target_id}`")
        await interaction.followup.send(
            embed=embed, view=ConfirmRemove(interaction.user.id, target_id, tabs))
