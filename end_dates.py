"""/enddates: when trials and LOAs on the roster end."""

import re
from datetime import datetime

import discord
from discord import app_commands


def collect(rows: list, today, parse_date) -> tuple[list, list]:
    """Return (trials, loas) as lines sorted by end date."""
    trials, loas = [], []
    for row in rows:
        name = row["username"].strip()
        if not name:
            continue
        where = f"{row['tab']} / {row['section'] or 'no section'}"
        label = f"**{discord.utils.escape_markdown(name)}** ({where})"

        match = re.search(r"Trial until (\d{1,2}/\d{1,2}/\d{4})", row.get("notes", ""))
        end = parse_date(match.group(1)) if match else None
        if end:
            late = " ⚠️ **date has passed**" if end < today else ""
            trials.append((end, f"• {label}: ends `{match.group(1)}`{late}"))

        end = parse_date(row.get("loa_end", ""))
        if end and end >= today:
            start = parse_date(row.get("loa_start", ""))
            later = f", starts `{row['loa_start']}`" if start and start > today else ""
            loas.append((end, f"• {label}: ends `{row['loa_end']}`{later}"))
    return [line for _, line in sorted(trials)], [line for _, line in sorted(loas)]


def setup(bot, *, post_to_sheet, has_allowed_role, split_messages, staff_role_ids,
          parse_date, today_date):
    @bot.tree.command(name="enddates", description="Show when trials and LOAs end")
    @app_commands.guild_only()
    @app_commands.describe(show="What to list (defaults to both)")
    @app_commands.choices(show=[
        app_commands.Choice(name=n, value=n) for n in ("Trials", "LOAs", "Both")
    ])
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
        rows = data.get("rows")
        if not rows or "notes" not in rows[0]:
            await interaction.followup.send(
                "The Apps Script isn't updated for `/enddates` yet.")
            return
        trials, loas = collect(rows, today_date(), parse_date)
        choice = show.value if show else "Both"
        lines = []
        if choice in ("Trials", "Both"):
            lines += [f"**Trials** ({len(trials)})", *(trials or ["• None"])]
        if choice in ("LOAs", "Both"):
            lines += [f"**LOAs** ({len(loas)})", *(loas or ["• None"])]
        for message in split_messages(lines):
            await interaction.followup.send(
                message, allowed_mentions=discord.AllowedMentions.none())
