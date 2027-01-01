"""An "Are you sure?" prompt that only the person who ran the command can answer."""

import discord

GARNET = 0x73121F


def sure_embed(description: str, **fields) -> discord.Embed:
    embed = discord.Embed(title="⚠️ Are you sure?", description=description, colour=GARNET)
    for name, value in fields.items():
        if value:
            embed.add_field(name=name.replace("_", " "), value=value[:1024], inline=False)
    return embed


class Confirm(discord.ui.View):
    def __init__(self, issuer_id: int, label: str, action):
        """action(interaction) runs on yes and replies with interaction.followup."""
        super().__init__(timeout=60)
        self.issuer_id, self.action, self.used = issuer_id, action, False
        self.yes.label = label

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.issuer_id:
            await interaction.response.send_message(
                "Only the person who ran the command can answer.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Yes", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:
            return
        self.used = True
        self.stop()
        await interaction.response.edit_message(content="✅ Confirmed.", embed=None, view=None)
        await self.action(interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.used = True
        self.stop()
        await interaction.response.edit_message(
            content="Cancelled. Nothing was changed.", embed=None, view=None)
