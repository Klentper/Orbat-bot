"""/help: lists the commands the person can use."""

import discord
from discord import app_commands

GARNET = 0x73121F

EVERYONE = (
    ("/loarequest", "Ask for a Leave of Absence (3 days or more)"),
    ("/loaextend", "Ask to extend your LOA"),
)
STAFF = (
    ("/info", "Your orbat details"),
    ("/orbatcheck", "Where the orbat and Discord don't match"),
    ("/enddates", "When trials, LOAs, strikes and blacklists end"),
)
MANAGEMENT = (
    ("/adduser", "Add someone to the orbat and give their roles"),
    ("/promote", "Move someone up a rank"),
    ("/demote", "Move someone down a rank"),
    ("/removeuser", "Take someone off the orbat"),
    ("/strike", "Give a 7 day strike"),
    ("/blacklist", "Staff or mod blacklist"),
    ("/loa", "Log an LOA directly"),
    ("/loaend", "End someone's LOA early"),
    ("/revert", "Undo a case"),
    ("/logs", "Past actions"),
    ("Apps → Check quota", "Right-click Violet's weekly /lb"),
)


def setup(bot, *, has_allowed_role, staff_role_ids):
    @bot.tree.command(name="help", description="List the commands you can use")
    @app_commands.guild_only()
    async def help_cmd(interaction: discord.Interaction):
        management = has_allowed_role(interaction.user)
        staff = management or any(
            r.id in staff_role_ids for r in interaction.user.roles)
        embed = discord.Embed(title="📖 Commands", colour=GARNET)
        for title, commands, shown in (
            ("For everyone", EVERYONE, True),
            ("Staff", STAFF, staff),
            ("Management", MANAGEMENT, management),
        ):
            if shown:
                embed.add_field(
                    name=title, inline=False,
                    value="\n".join(f"`{name}` {what}" for name, what in commands))
        await interaction.response.send_message(embed=embed, ephemeral=True)
