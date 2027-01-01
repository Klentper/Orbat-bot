"""/info: show what the roster sheet holds about a staff member."""

import discord
from discord import app_commands

GARNET = 0x73121F

# Which sheet columns each choice shows. None means every column.
DETAILS = {
    "Everything": None,
    "Status": ["Status"],
    "Strikes": ["Strikes"],
    "Movement": ["Last Movement", "Time in rank"],
    "LOA": ["Status", "Last LOA", "LOA start"],
    "Notes": ["Notes"],
}


def clip(text: str, limit: int = 1024) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_embeds(name: str, detail: str, records: list, strikes: list) -> list:
    wanted = DETAILS[detail]
    embeds = []
    for index, record in enumerate(records):
        embed = discord.Embed(
            title=clip(f"{name}: {record.get('tab', '?')}", 256),
            description=clip(record.get("section") or "", 200) or None,
            colour=GARNET,
        )
        for header, value in record.get("fields", []):
            if wanted is None or header in wanted:
                if len(embed.fields) < 24:
                    embed.add_field(name=clip(header, 100), value=clip(value or "—", 200))
        # Strikes belong to the person, not the tab, so list them only once.
        if index == 0 and detail in ("Everything", "Strikes"):
            lines = [
                f"• {s.get('reason') or 'No reason'} (ends {s.get('endDate') or '?'}, "
                f"by {s.get('issuer') or '?'})"
                for s in strikes
            ]
            embed.add_field(
                name="Active strike reasons",
                value=clip("\n".join(lines) or "None"),
                inline=False,
            )
        embeds.append(embed)
    return embeds


def setup(bot, *, post_to_sheet, has_allowed_role, info_role_ids):
    @bot.tree.command(name="info", description="Show a staff member's roster details")
    @app_commands.guild_only()
    @app_commands.describe(
        member="Who to look up (defaults to you)",
        detail="What to show (defaults to everything)",
    )
    @app_commands.choices(
        detail=[app_commands.Choice(name=n, value=n) for n in DETAILS]
    )
    async def info(
        interaction: discord.Interaction,
        member: discord.Member | None = None,
        detail: app_commands.Choice[str] | None = None,
    ):
        is_manager = has_allowed_role(interaction.user)
        has_info_role = any(role.id in info_role_ids for role in interaction.user.roles)
        if not (is_manager or has_info_role):
            await interaction.response.send_message(
                "You need the Staff or Mod Team role to use this command.", ephemeral=True
            )
            return
        target = member or interaction.user
        if target.id != interaction.user.id and not is_manager:
            await interaction.response.send_message(
                "You can only look up your own details.", ephemeral=True
            )
            return
        await interaction.response.defer()

        status, data = await post_to_sheet(
            {"type": "info", "user_id": str(target.id), "username": target.name}
        )
        if not (status == 200 and isinstance(data, dict) and data.get("ok")):
            await interaction.followup.send(
                f"Couldn't read the sheet (status `{status}`)."
            )
            return
        records = data.get("records")
        if records is None:
            await interaction.followup.send(
                "The Apps Script isn't updated for `/info` yet."
            )
            return
        if not records:
            await interaction.followup.send(
                "That person isn't on the roster."
            )
            return

        choice = detail.value if detail else "Everything"
        for embed in build_embeds(
            target.display_name, choice, records, data.get("strikes", [])
        ):
            await interaction.followup.send(embed=embed)
