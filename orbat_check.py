"""/orbatcheck: compare the roster sheet with Discord roles. Changes nothing."""

import re

import discord
from discord import app_commands

# Only needed when a section's Discord role has a different name, for example
# SECTION_ROLES = {"Managers": "Community Manager"}
SECTION_ROLES: dict[str, str] = {}

# Section names (as simple() writes them) with a known role ID.
SECTION_ROLE_IDS = {
    name: role_id
    for role_id, names in {
        1555120258984190013: ("headofmod", "headofmoderation", "headmod", "headmoderator"),
        1555119768502018098: ("seniormod", "seniormoderator"),
        1555119495993892985: ("moderator", "mod"),
        1555117868943806484: ("trialmoderator", "trialmod"),
        1528023029710590042: ("promotermanager",),
    }.items()
    for name in names
}

EMPTY_NAMES = {"", "n/a", "na", "-", "vacant", "tba"}


def simple(name: str) -> str:
    """'Senior Mods' and '| senior mod' count as the same name."""
    return re.sub(r"[^a-z0-9]", "", name.lower()).removesuffix("s")


def compare(rows: list, members: list, roles: dict, staff_id: int, mod_id: int) -> list:
    """rows come from the sheet, members from Discord, roles maps role ID to name."""
    people = {int(m["user"]["id"]): m for m in members if not m["user"].get("bot")}
    held = {uid: {int(r) for r in m["roles"]} for uid, m in people.items()}
    listed, on_mod_tab = set(), set()
    no_id, gone, no_staff, wrong_rank = [], [], [], []
    in_section: dict[int, set] = {}  # role ID -> people listed in that section
    unmatched = set()
    by_name = {simple(name): rid for rid, name in roles.items()}

    for row in rows:
        username = row["username"].strip()
        digits = re.sub(r"\D", "", row["discord_id"])
        where = f"{row['tab']} / {row['section'] or 'no section'}"
        if not digits:
            if username.lower() not in EMPTY_NAMES:
                no_id.append(f"{username} ({where})")
            continue
        uid = int(digits)
        listed.add(uid)
        if row["tab"] == "Moderators":
            on_mod_tab.add(uid)
        wanted = SECTION_ROLES.get(row["section"], row["section"])
        role_id = SECTION_ROLE_IDS.get(simple(wanted))
        if role_id not in roles:
            role_id = by_name.get(simple(wanted)) if simple(wanted) else None
        if role_id is None:
            unmatched.add(where)
        else:
            in_section.setdefault(role_id, set()).add(uid)
        if uid not in people:
            gone.append(f"{username or uid} ({where})")
            continue
        if not held[uid] & {staff_id, mod_id}:
            no_staff.append(f"<@{uid}> ({where})")
        if role_id is not None and role_id not in held[uid]:
            wrong_rank.append(f"<@{uid}> is in {where} without the **{roles[role_id]}** role")

    staff = {uid for uid, have in held.items() if have & {staff_id, mod_id}}
    not_listed = [f"<@{uid}>" for uid in sorted(staff - listed)]
    mod_missing = [
        f"<@{uid}>" for uid, have in held.items()
        if mod_id in have and uid in listed and uid not in on_mod_tab
    ]
    mod_extra = [
        f"<@{uid}>" for uid in sorted(on_mod_tab)
        if uid in held and mod_id not in held[uid]
    ]
    extra_role = [
        f"<@{uid}> has **{roles[rid]}** but isn't in that section"
        for rid, listed_here in in_section.items() if rid not in (staff_id, mod_id)
        for uid, have in held.items() if rid in have and uid in listed and uid not in listed_here
    ]

    report = []
    for title, entries in (
        ("Have Staff/Mod Team but aren't on the orbat", not_listed),
        ("On the orbat but left the server", gone),
        ("On the orbat without Staff or Mod Team", no_staff),
        ("Mod Team role but not on the Moderators tab", mod_missing),
        ("On the Moderators tab without the Mod Team role", mod_extra),
        ("Missing the role for their section", wrong_rank),
        ("Have a rank role for another section", extra_role),
        ("Rows with no Discord ID", no_id),
        ("Ranks not checked (no role with this name)", sorted(unmatched)),
    ):
        if entries:
            report.append(f"**{title}** ({len(entries)})")
            report.extend(f"• {entry}" for entry in entries)
    return report


def setup(bot, *, post_to_sheet, has_allowed_role, split_messages, staff_id, mod_id):
    async def all_members(guild_id: int) -> list:
        """Ask Discord for every member, 1000 at a time."""
        members, after = [], None
        while True:
            page = await bot.http.get_members(guild_id, 1000, after)
            members.extend(page)
            if len(page) < 1000:
                return members
            after = max(int(m["user"]["id"]) for m in page)

    @bot.tree.command(name="orbatcheck", description="Compare the orbat with Discord roles")
    @app_commands.guild_only()
    async def orbatcheck(interaction: discord.Interaction):
        if not has_allowed_role(interaction.user):
            await interaction.response.send_message(
                "You don't have permission to use this command.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        async def reply(text):
            await interaction.followup.send(
                text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

        status, data = await post_to_sheet({"type": "roster"})
        if not (status == 200 and isinstance(data, dict) and data.get("ok")):
            await reply(f"Couldn't read the sheet (status `{status}`).")
            return
        if "rows" not in data:
            await reply("The Apps Script isn't updated for `/orbatcheck` yet.")
            return
        if not data["rows"]:
            await reply("The sheet returned no roster rows, so nothing was compared.")
            return
        try:
            members = await all_members(interaction.guild_id)
        except discord.Forbidden:
            await reply(
                "I can't see the member list. Turn on **Server Members Intent** for me "
                "in the Discord Developer Portal (Bot page).")
            return
        except discord.HTTPException:
            await reply("Discord didn't send the member list. Try again in a minute.")
            return

        roles = {r.id: r.name for r in interaction.guild.roles if not r.is_default()}
        report = compare(data["rows"], members, roles, staff_id, mod_id)
        for message in split_messages(report or ["✅ The orbat matches Discord."]):
            await reply(message)
