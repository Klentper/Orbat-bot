"""Warns when someone adds or removes roles by hand."""

import os

import discord

from orbat_check import STRIKE_IDS
from roster_commands import BLACKLIST_IDS


def changed_roles(entry, ignored: set) -> tuple[list, list]:
    """(added, removed) role IDs from an audit log entry, minus the ignored ones."""
    def ids(side) -> list:
        return [r.id for r in getattr(side, "roles", []) if r.id not in ignored]

    return ids(entry.changes.after), ids(entry.changes.before)


def warning_text(actor_id: int, target_id: int, added: list, removed: list) -> str:
    lines = ["⚠️ **Roles changed by hand**",
             f"By: <@{actor_id}>",
             f"User: <@{target_id}> (`{target_id}`)"]
    if added:
        lines.append("Added: " + ", ".join(f"<@&{r}>" for r in added))
    if removed:
        lines.append("Removed: " + ", ".join(f"<@&{r}>" for r in removed))
    return "\n".join(lines)[:2000]


def setup(bot):
    channel_id = int(os.environ.get("ROLE_WARNING_CHANNEL_ID") or 1530857902779269187)
    loa_role_id = int(os.environ.get("LOA_ROLE_ID") or 1531329652386431056)
    ignored = {loa_role_id, *STRIKE_IDS.values(), *BLACKLIST_IDS.values()}

    async def on_role_change(entry: discord.AuditLogEntry):
        if entry.action is not discord.AuditLogAction.member_role_update:
            return
        added, removed = changed_roles(entry, ignored)
        if not added and not removed:
            return
        # The bot's own commands already say what they changed, and other bots
        # (reaction roles and so on) would flood the channel.
        if entry.user_id is None or entry.user_id == bot.user.id:
            return
        try:
            actor = bot.get_user(entry.user_id) or await bot.fetch_user(entry.user_id)
            if actor.bot:
                return
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            await channel.send(
                warning_text(entry.user_id, entry.target.id, added, removed),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            print(f"Role warning error: {exc!r}")

    bot.add_listener(on_role_change, "on_audit_log_entry_create")
