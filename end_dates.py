"""/enddates: when trials, LOAs, strikes and blacklists end."""

import discord
from discord import app_commands

from orbat_check import all_members, expiries, pages, send_pages, summary

# Choice -> the section title expiries() uses for it
CHOICES = {
    "Trials": "Trial ends", "LOAs": "LOA ends",
    "Strikes": "Strikes expire", "Blacklists": "Blacklists expire",
}


def only(report: list, title: str) -> list:
    """Keep one section of the report."""
    kept, keeping = [], False
    for line in report:
        if line.startswith("**"):
            keeping = line.startswith(f"**{title}**")
        if keeping:
            kept.append(line)
    return kept


def setup(bot, *, post_to_sheet, has_allowed_role, staff_role_ids, parse_date, today_date):
    @bot.tree.command(name="enddates", description="When trials, LOAs, strikes and blacklists end")
    @app_commands.guild_only()
    @app_commands.describe(show="What to list (defaults to everything)")
    @app_commands.choices(show=[app_commands.Choice(name=n, value=n) for n in CHOICES])
    async def enddates(
        interaction: discord.Interaction,
        show: app_commands.Choice[str] | None = None,
    ):
        if not (has_allowed_role(interaction.user)
                or any(r.id in staff_role_ids for r in interaction.user.roles)):
            await interaction.response.send_message(
                "You need the Staff or Mod Team role to use this command.", ephemeral=True)
            return
        await interaction.response.defer()
        status, data = await post_to_sheet({"type": "roster"})
        if not (status == 200 and isinstance(data, dict) and data.get("ok")):
            await interaction.followup.send(f"Couldn't read the sheet (status `{status}`).")
            return
        if "strike_list" not in data:
            await interaction.followup.send(
                "The Apps Script isn't updated for `/enddates` yet.")
            return
        try:
            # Only used to turn usernames on the Strikes tab into mentions.
            members = await all_members(bot, interaction.guild_id)
        except discord.HTTPException:
            members = []
        report = expiries(data, members, today_date(), parse_date)
        if show:
            report = only(report, CHOICES[show.value])
        boxes = pages(report)
        if not boxes:
            await interaction.followup.send("Nothing is due to end.")
            return
        if len(boxes) > 1:
            boxes.insert(0, ("📅 End dates", summary(boxes)))
        await send_pages(interaction, boxes)
