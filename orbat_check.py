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
        1562419160770678936: ("headmanager",),
        1528022913469386832: ("servicermanager",),
        1582639477657051317: ("executivepromoter",),
        1515639754933407946: ("eliteservicer",),
        1527990428467597474: ("seniorpromoter",),
        1515639584816500816: ("seniorservicer",),
        1527989987189063830: ("promoter",),
        1515639100839821322: ("servicer",),
        1582639390319058954: ("novicepromoter",),
        1527981362899062794: ("trialservicer",),
    }.items()
    for name in names
}

# General staff roles. Anyone with one of these (or Staff or Mod Team) needs a rank role.
GENERAL_STAFF_IDS = {1565995330821038181, 1575520786561761462}  # Servicer Staff, Support Staff
RANK_IDS = set(SECTION_ROLE_IDS.values())
STRIKE_IDS = {1: 1533463752643710996, 2: 1533463831886430249, 3: 1533463911435599972}

# Lowest rank first. Being listed at a higher rank covers the ones below it.
TRACKS = {
    "Servicers": ("trialservicer", "servicer", "seniorservicer", "eliteservicer", "servicermanager"),
    "Promoters": ("novicepromoter", "promoter", "seniorpromoter", "executivepromoter", "promotermanager"),
    "Moderators": ("trialmoderator", "moderator", "seniormod", "headofmod"),
}
RANK_LEVELS = {
    SECTION_ROLE_IDS[name]: (track, level)
    for track, names in TRACKS.items() for level, name in enumerate(names)
}

# Owners are left out of the check completely.
OWNER_IDS = {992754375611142165, 1034938260834750565}

# A section called just "Managers" accepts that tab's manager role or Head Manager.
MANAGER_ROLES = {
    "Servicers": "servicermanager", "Promoters": "promotermanager", "Moderators": "headofmod",
}

EMPTY_NAMES = {"", "n/a", "na", "-", "vacant", "tba"}


def simple(name: str) -> str:
    """'Senior Mods' and '| senior mod' count as the same name."""
    return re.sub(r"[^a-z0-9]", "", name.lower()).removesuffix("s")


def compare(rows: list, members: list, roles: dict, staff_id: int, mod_id: int) -> list:
    """rows come from the sheet, members from Discord, roles maps role ID to name."""
    people = {int(m["user"]["id"]): m for m in members if not m["user"].get("bot")}
    held = {uid: {int(r) for r in m["roles"]} for uid, m in people.items()}

    def who(uid: int) -> str:
        """Names as text: a mention shows as unknown-user if the app hasn't loaded them."""
        member = people[uid]
        user = member["user"]
        name = member.get("nick") or user.get("global_name") or user.get("username") or str(uid)
        name = re.sub(r"([\\*_~`|>])", r"\\\1", name)
        return f"**{name}** (`{user.get('username') or '?'}`, ID `{uid}`)"

    # Usernames first. A display name or nickname only counts if one person has it.
    aliases: dict[str, set] = {}
    for uid, m in people.items():
        for name in (m.get("nick"), m["user"].get("global_name")):
            if name:
                aliases.setdefault(name.strip().lower(), set()).add(uid)
    by_username = {name: next(iter(ids)) for name, ids in aliases.items() if len(ids) == 1}
    by_username.update({
        m["user"]["username"].lower(): uid
        for uid, m in people.items() if m["user"].get("username")
    })
    wrong_id = []
    listed = set()
    no_id, gone, wrong_rank = [], [], []
    in_section: dict[int, set] = {}  # role ID -> people listed in that section
    unmatched = set()
    top = set()  # Ownership and Head Manager need no other rows
    highest: dict[tuple, int] = {}  # (Discord ID, track) -> best listed level
    strikes: dict[int, int] = {}  # Discord ID -> strikes on the sheet
    by_name = {simple(name): rid for rid, name in roles.items()}

    for row in rows:
        username = row["username"].strip()
        digits = re.sub(r"\D", "", row["discord_id"])
        where = f"{row['tab']} / {row['section'] or 'no section'}"
        uid = int(digits) if digits else None
        if uid not in people:
            # Fall back to the username, so a mistyped ID doesn't hide someone.
            found = by_username.get(username.lower().lstrip("@"))
            if found is not None and found not in OWNER_IDS:
                uid = found
                wrong_id.append(
                    f"{who(uid)} ({where}): sheet has `{digits or 'no ID'}`")
        if uid is None:
            if username.lower() not in EMPTY_NAMES:
                no_id.append(f"{username} ({where})")
            continue
        if uid in OWNER_IDS:
            continue
        listed.add(uid)
        if "strikes" in row:
            count = re.search(r"\d+", str(row["strikes"]))
            strikes[uid] = max(strikes.get(uid, 0), min(int(count.group()), 3) if count else 0)
        wanted = SECTION_ROLES.get(row["section"], row["section"])
        section = simple(wanted)
        if "ownership" in section or section == "headmanager":
            top.add(uid)
        rank = RANK_LEVELS.get(SECTION_ROLE_IDS.get(section))
        if rank is None and ("manager" in section or "headof" in section):
            rank = (row["tab"], 99)  # a manager section covers its whole tab
        if rank is not None:
            highest[uid, rank[0]] = max(highest.get((uid, rank[0]), -1), rank[1])
        if section == "manager" and row["tab"] in MANAGER_ROLES:
            names = (MANAGER_ROLES[row["tab"]], "headmanager")
            wanted_ids = [SECTION_ROLE_IDS[n] for n in names]
        else:
            wanted_ids = [SECTION_ROLE_IDS.get(section)]
        wanted_ids = [rid for rid in wanted_ids if rid in roles]
        if not wanted_ids and section in by_name:
            wanted_ids = [by_name[section]]
        if not wanted_ids:
            unmatched.add(where)
        for rid in wanted_ids:
            in_section.setdefault(rid, set()).add(uid)
        if uid not in people:
            gone.append(f"{username or '?'}, ID `{uid}` ({where})")
            continue
        if wanted_ids and not held[uid] & set(wanted_ids):
            needed = " or ".join(f"**{roles[rid]}**" for rid in wanted_ids)
            wrong_rank.append(f"{who(uid)} is in {where} without the {needed} role")

    ranked = {uid for uid, have in held.items() if have & RANK_IDS}
    not_listed = [who(uid) for uid in sorted(ranked - listed - OWNER_IDS)]

    def covered(uid: int, role_id: int) -> bool:
        if uid in top:
            return True
        if role_id not in RANK_LEVELS:
            return False
        track, level = RANK_LEVELS[role_id]
        return highest.get((uid, track), -1) > level

    any_staff = GENERAL_STAFF_IDS | {staff_id, mod_id}
    extra_role = [
        f"{who(uid)} has **{roles[rid]}** but isn't in that section"
        for rid, listed_here in in_section.items() if rid not in any_staff
        for uid, have in held.items() if rid in have and uid in listed and uid not in listed_here and not covered(uid, rid)
    ]

    no_rank = [who(uid) for uid, have in held.items()
               if have & any_staff and not have & RANK_IDS
               and uid not in top and uid not in OWNER_IDS]
    wrong_strikes = []
    for uid, on_sheet in strikes.items():
        if uid not in held:
            continue
        on_discord = max((n for n, rid in STRIKE_IDS.items() if rid in held[uid]), default=0)
        if on_discord != on_sheet:
            wrong_strikes.append(f"{who(uid)}: sheet has {on_sheet}, Discord has {on_discord}")

    report = []
    for title, entries in (
        ("Wrong or missing Discord ID on the orbat (matched by username)", wrong_id),
        ("Have a rank role but aren't on the orbat", not_listed),
        ("On the orbat but left the server", gone),
        ("Missing the role for their section", wrong_rank),
        ("Have a rank role for another section", extra_role),
        ("Staff without any rank role", no_rank),
        ("Strikes don't match", wrong_strikes),
        ("Rows with no Discord ID", no_id),
        ("Ranks not checked (no role with this name)", sorted(unmatched)),
    ):
        if entries:
            report.append(f"**{title}** ({len(entries)})")
            report.extend(f"• {entry}" for entry in entries)
    return report


def setup(bot, *, post_to_sheet, split_messages, staff_id, mod_id):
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
        await interaction.response.defer()

        async def reply(text):
            await interaction.followup.send(
                text, allowed_mentions=discord.AllowedMentions.none())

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
