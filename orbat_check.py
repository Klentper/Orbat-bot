"""/orbatcheck: compare the roster sheet with Discord roles. Changes nothing."""

import re
import time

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
        1535669586664628387: ("trialmanager",),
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

# Titles without their own section: they sit in Elite Servicer, named in Notes.
# Listed from lowest to highest.
SPECIAL_RANKS = {
    "Onyx Helper": 1579509940681183332,
    "Lead Vanguard": 1579510182445056040,
    "Head Titan": 1579510610524114975,
    "The Monarch": 1579511530003632168,
    "The Warden": 1579511050846601236,
    "Grand Emperor": 1579512048973389895,
}
SPECIAL_IDS = {simple_name: role_id for simple_name, role_id in (
    (name.lower().replace(" ", ""), role_id) for name, role_id in SPECIAL_RANKS.items())}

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

# Owners only need to be in an Ownership section. Nothing else is checked for them.
OWNER_IDS = {992754375611142165, 1034938260834750565}

# Manager roles are handled by hand, so the check never asks for them or flags them.
MANAGER_IDS = {
    SECTION_ROLE_IDS[n]
    for n in ("headmanager", "servicermanager", "trialmanager", "promotermanager",
              "headofmod")
}
NORMAL_RANK_IDS = RANK_IDS - MANAGER_IDS
# Which kind of rank goes with each general staff role.
STAFF_TEAMS = {1565995330821038181: "servicer", 1575520786561761462: "promoter"}

EMPTY_NAMES = {"", "n/a", "na", "-", "vacant", "tba"}


def simple(name: str) -> str:
    """'Senior Mods' and '| senior mod' count as the same name."""
    return re.sub(r"[^a-z0-9]", "", name.lower()).removesuffix("s")


def compare(rows: list, members: list, roles: dict, staff_id: int, mod_id: int,
            anywhere: list = (), strike_list: list | None = None) -> list:
    """rows come from the sheet, members from Discord, roles maps role ID to name.

    anywhere holds every cell on the orbat tabs, so someone written outside the
    normal tables is not reported as missing.
    """
    people = {int(m["user"]["id"]): m for m in members if not m["user"].get("bot")}
    held = {uid: {int(r) for r in m["roles"]} for uid, m in people.items()}

    def who(uid: int) -> str:
        """A mention, plus the ID in case Discord shows it as unknown-user."""
        return f"<@{uid}> (`{uid}`)"

    places: dict[int, list] = {}  # Discord ID -> sections they are listed in
    section_of: dict[int, list] = {}  # role ID -> sections on the sheet that use it
    by_username = {
        m["user"]["username"].lower(): uid
        for uid, m in people.items() if m["user"].get("username")
    }
    cells = {str(cell).strip().lower().lstrip("@") for cell in anywhere}
    cell_ids = {int(n) for cell in cells for n in re.findall(r"\d{17,20}", cell)}
    owners_listed = set()
    listed = set()
    no_id, gone, wrong_rank = [], [], []
    in_section: dict[int, set] = {}  # role ID -> people listed in that section
    unmatched = set()
    top = set()  # Ownership and Head Manager need no other rows
    highest: dict[tuple, int] = {}  # (Discord ID, track) -> best listed level
    strikes: dict[int, int] = {}  # Discord ID -> strikes on the sheet
    noted: dict[int, set] = {}  # Discord ID -> special role IDs named in their notes
    by_name = {simple(name): rid for rid, name in roles.items()}

    for row in rows:
        username = row["username"].strip()
        digits = re.sub(r"\D", "", row["discord_id"])
        where = f"{row['tab']} / {row['section'] or 'no section'}"
        uid = int(digits) if digits else None
        match = by_username.get(username.lower().lstrip("@"))
        if match and uid not in people:
            # The username is right but the ID is missing or wrong: still them.
            if match not in OWNER_IDS:
                problem = f"wrong ID `{uid}`" if uid else "no ID"
                no_id.append(f"{who(match)} {problem} ({where})")
            uid = match
        elif match and match != uid:
            no_id.append(
                f"`{username}` has {who(uid)}'s ID, but {who(match)} has that name ({where})")
        if uid is None:
            if username.lower() not in EMPTY_NAMES:
                no_id.append(f"`{username}` no ID ({where})")
            continue
        if uid in OWNER_IDS:
            if "ownership" in simple(row["section"]):
                owners_listed.add(uid)
            continue
        listed.add(uid)
        if row["tab"] == "Servicers":
            noted.setdefault(uid, set()).update(
                SPECIAL_IDS[simple(part)] for part in str(row.get("notes", "")).split("+")
                if simple(part) in SPECIAL_IDS)
        if where not in places.setdefault(uid, []):
            places[uid].append(where)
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
        if uid not in people:
            gone.append(f"{who(uid)} ({where})")
            continue
        if "manager" in section or SECTION_ROLE_IDS.get(section) in MANAGER_IDS:
            continue  # manager sections need no role check
        wanted_ids = [SECTION_ROLE_IDS.get(section)]
        wanted_ids = [rid for rid in wanted_ids if rid in roles]
        if not wanted_ids and section in by_name:
            wanted_ids = [by_name[section]]
        if not wanted_ids:
            unmatched.add(where)
        for rid in wanted_ids:
            in_section.setdefault(rid, set()).add(uid)
            if where not in section_of.setdefault(rid, []):
                section_of[rid].append(where)
        # A higher role in the same track (manager roles too) is enough.
        above = 1562419160770678936 in held[uid] or (
            rank is not None and any(
                RANK_LEVELS[r][0] == rank[0] and RANK_LEVELS[r][1] > rank[1]
                for r in held[uid] if r in RANK_LEVELS))
        if wanted_ids and not above and not held[uid] & set(wanted_ids):
            needed = " or ".join(f"**{roles[rid]}**" for rid in wanted_ids)
            wrong_rank.append(
                f"{who(uid)} is on the **{row['tab']}** tab under "
                f"{row['section'] or 'no section'}, but has no {needed} role")

    def belongs(rid: int) -> str:
        """Where on the orbat someone with this role should be."""
        if rid in section_of:
            return " or ".join(section_of[rid])
        if rid in RANK_LEVELS:
            return f"the {RANK_LEVELS[rid][0]} tab"
        return "the orbat"

    ranked = {uid for uid, have in held.items() if have & NORMAL_RANK_IDS}
    not_listed = []
    for uid in sorted(ranked - listed - OWNER_IDS):
        username = people[uid]["user"].get("username", "").lower()
        if uid in cell_ids or (username and username in cells):
            continue  # written on the orbat, just not in a normal table
        ranks = "; ".join(
            f"**{roles[rid]}** → {belongs(rid)}"
            for rid in sorted(held[uid] & NORMAL_RANK_IDS, key=str) if rid in roles)
        not_listed.append(f"{who(uid)} {ranks}")
    owners_missing = [who(uid) for uid in sorted((OWNER_IDS & people.keys()) - owners_listed)]

    def covered(uid: int, role_id: int) -> bool:
        if uid in top:
            return True
        if role_id not in RANK_LEVELS:
            return False
        track, level = RANK_LEVELS[role_id]
        return highest.get((uid, track), -1) > level

    any_staff = GENERAL_STAFF_IDS | {staff_id, mod_id}
    extra_role = [
        f"{who(uid)} has **{roles[rid]}**, not in {belongs(rid)}"
        for rid, listed_here in in_section.items() if rid not in any_staff
        for uid, have in held.items() if rid in have and uid in listed and uid not in listed_here and not covered(uid, rid)
    ]

    # Special titles: the note on the Servicers tab and the Discord role must agree.
    specials = set(SPECIAL_IDS.values()) & roles.keys()
    for uid, have in held.items():
        if uid in OWNER_IDS:
            continue
        written = noted.get(uid, set()) & specials
        for rid in sorted(written - have):
            wrong_rank.append(
                f"{who(uid)} has **{roles[rid]}** in their notes, but not the role")
        # Managers and above may keep a title without a note.
        above = uid in top or highest.get((uid, "Servicers"), -1) >= 4
        if not above and (uid in listed or not have & NORMAL_RANK_IDS):
            for rid in sorted((have & specials) - written):
                extra_role.append(
                    f"{who(uid)} has **{roles[rid]}**, not in their Servicers notes")

    def staff_roles(uid: int) -> str:
        names = [roles[r] for r in sorted(held[uid] & any_staff) if r in roles]
        teams = [team for rid, team in STAFF_TEAMS.items() if rid in held[uid]]
        needs = f", needs a {' or '.join(teams)} rank" if teams else ""
        return f" has {', '.join(f'**{n}**' for n in names)}{needs}"

    no_rank = [who(uid) + staff_roles(uid) for uid, have in held.items()
               if have & any_staff and not have & RANK_IDS
               and uid not in top and uid not in OWNER_IDS]
    if strike_list is not None:
        # Count the Strikes tab itself: the Strikes column on a row can be out of date.
        names: dict[int, set] = {}
        for row in rows:
            name = row["username"].strip().lower().lstrip("@")
            digits = re.sub(r"\D", "", row["discord_id"])
            uid = by_username.get(name) or (int(digits) if digits else None)
            if uid in people and uid not in OWNER_IDS:
                names.setdefault(uid, set()).update(
                    {name, people[uid]["user"].get("username", "").lower()} - {""})
        strikes = {
            uid: min(3, sum(e["username"].strip().lower() in known for e in strike_list))
            for uid, known in names.items()
        }
    wrong_strikes = []
    for uid, on_sheet in strikes.items():
        if uid not in held:
            continue
        on_discord = max((n for n, rid in STRIKE_IDS.items() if rid in held[uid]), default=0)
        if on_discord != on_sheet:
            wrong_strikes.append(
                f"{who(uid)} Strikes tab {on_sheet}, Discord role {on_discord}")

    report = []
    for title, entries in (
        ("Owners missing from the Ownership section", owners_missing),
        ("Have a rank role but aren't on the orbat", not_listed),
        ("On the orbat but left the server", gone),
        ("Missing the role for their section", wrong_rank),
        ("Have a rank role for another section", extra_role),
        ("Staff without any rank role", no_rank),
        ("Strikes don't match", wrong_strikes),
        ("Missing or wrong ID on the sheet", no_id),
        ("Ranks not checked (no role with this name)", sorted(unmatched)),
    ):
        if entries:
            report.append(f"**{title}** ({len(entries)})")
            report.extend(f"• {entry}" for entry in entries)
    return report


GARNET = 0x73121F

# Title used by compare() -> (page heading, what to do)
PAGES = {
    "Owners missing from the Ownership section": ("👑 Owners not listed", "Add to Ownership."),
    "Have a rank role but aren't on the orbat": ("➕ Not on orbat", "Add with /adduser."),
    "On the orbat but left the server": ("🚪 Left server", "Remove with /removeuser."),
    "Missing the role for their section": (
        "🎭 Missing role", "Give the role, or remove their row if they shouldn't be on that tab."),
    "Have a rank role for another section": ("🔀 Extra role", "Remove the role or add them there."),
    "Staff without any rank role": ("❔ No rank", "Give a rank role."),
    "Strikes don't match": ("⚠️ Strikes", "Fix the role or the sheet."),
    "Missing or wrong ID on the sheet": ("🆔 ID on sheet", "Fix their ID."),
    "Ranks not checked (no role with this name)": ("🔧 Not checked", "Tell the dev which role."),
    "Trial ends": ("⏳ Trials", "Promote, extend or remove once ended."),
    "LOA ends": ("🌴 LOAs", "When each LOA ends."),
    "Strikes expire": ("📌 Strike expiry", "When each active strike runs out."),
    "Blacklists expire": ("⛔ Blacklists", "When each blacklist runs out."),
}


def expiries(data: dict, members: list, today, parse_date) -> list:
    """Lines listing when trials, LOAs, strikes and blacklists end, soonest first."""
    ids = {
        m["user"]["username"].lower(): int(m["user"]["id"])
        for m in members if m["user"].get("username")
    }

    def who(name: str, raw_id: str = "") -> str:
        digits = re.sub(r"\D", "", raw_id)
        uid = int(digits) if digits else ids.get(name.strip().lower())
        return f"<@{uid}> (`{uid}`)" if uid else f"`{name}`"

    found = {title: {} for title in
             ("Trial ends", "LOA ends", "Strikes expire", "Blacklists expire")}

    def add(title: str, end_text: str, line: str):
        # Someone listed on two tabs is shown once.
        found[title][line] = parse_date(end_text) or today.max

    for row in data.get("rows", []):
        name = row["username"].strip()
        if not name:
            continue
        person = who(name, row["discord_id"])
        match = re.search(r"Trial until (\d{1,2}/\d{1,2}/\d{4})", row.get("notes", ""))
        end = parse_date(match.group(1)) if match else None
        if end:
            late = " ❗ended" if end < today else ""
            add("Trial ends", match.group(1), f"{person} `{match.group(1)}`{late}")
        end = parse_date(row.get("loa_end", ""))
        if end and end >= today:
            start = parse_date(row.get("loa_start", ""))
            later = f" (starts `{row['loa_start']}`)" if start and start > today else ""
            add("LOA ends", row["loa_end"], f"{person} `{row['loa_end']}`{later}")
    for item in data.get("strike_list", []):
        add("Strikes expire", item["end"], f"{who(item['username'])} `{item['end']}`")
    for item in data.get("blacklist_list", []):
        end = "permanent" if item["end"] == "Never" else f"`{item['end']}`"
        add("Blacklists expire", item["end"],
            f"{who(item['username'], item['discord_id'])} {end}")

    report = []
    for title, lines in found.items():
        if lines:
            report.append(f"**{title}** ({len(lines)})")
            report.extend(f"• {line}" for line in sorted(lines, key=lines.get))
    return report


def pages(report: list, per_page: int = 10) -> list:
    """Turn compare() lines into short (heading, text) pages."""
    groups = []
    for line in report:
        header = re.fullmatch(r"\*\*(.+)\*\* \((\d+)\)", line)
        if header and header.group(1) in PAGES:
            groups.append((header.group(1), header.group(2), []))
        elif groups:
            # "Promoters / Promoters" is just "Promoters".
            groups[-1][2].append(re.sub(r"\b(\w+) / \1\b", r"\1", line)[:350])
    result = []
    for title, count, lines in groups:
        heading, hint = PAGES[title]
        for start in range(0, len(lines), per_page):
            text = "\n".join(lines[start:start + per_page])
            result.append((f"{heading} ({count})", f"*{hint}*\n\n{text}"))
    return result


def summary(boxes: list) -> str:
    return "\n".join(dict.fromkeys(heading for heading, _ in boxes))


async def all_members(bot, guild_id: int) -> list:
    """Ask Discord for every member, 1000 at a time."""
    members, after = [], None
    while True:
        page = await bot.http.get_members(guild_id, 1000, after)
        members.extend(page)
        if len(page) < 1000:
            return members
        after = max(int(m["user"]["id"]) for m in page)


async def send_pages(interaction, boxes: list, private: bool = False):
    """Send (heading, text) pages as one embed with buttons to flip through."""
    embeds = []
    for number, (heading, text) in enumerate(boxes, 1):
        embed = discord.Embed(title=heading, description=text, colour=GARNET)
        embed.set_footer(text=f"Page {number}/{len(boxes)}")
        embeds.append(embed)
    if len(embeds) == 1:
        await interaction.followup.send(embed=embeds[0], ephemeral=private)
        return

    class Pager(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=600)
            self.index, self.message = 0, None

        async def show(self, press: discord.Interaction, step: int):
            self.index = (self.index + step) % len(embeds)
            await press.response.edit_message(embed=embeds[self.index])

        @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
        async def back(self, press: discord.Interaction, button: discord.ui.Button):
            await self.show(press, -1)

        @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
        async def next(self, press: discord.Interaction, button: discord.ui.Button):
            await self.show(press, 1)

        async def on_timeout(self):
            if self.message:
                try:
                    await self.message.edit(view=None)
                except discord.HTTPException:
                    pass

    view = Pager()
    view.message = await interaction.followup.send(
        embed=embeds[0], view=view, wait=True, ephemeral=private)


COOLDOWN = 30  # seconds, because anyone can run this and it reads the whole sheet


def setup(bot, *, post_to_sheet, staff_id, mod_id, has_allowed_role):
    last_run: dict[int, float] = {}

    @bot.tree.command(name="orbatcheck", description="Compare the orbat with Discord roles")
    @app_commands.guild_only()
    async def orbatcheck(interaction: discord.Interaction):
        if not (has_allowed_role(interaction.user)
                or any(r.id in (staff_id, mod_id) for r in interaction.user.roles)):
            await interaction.response.send_message(
                "You need the Staff or Mod Team role to use this command.", ephemeral=True)
            return
        wait = COOLDOWN - (time.monotonic() - last_run.get(interaction.guild_id, -COOLDOWN))
        if wait > 0:
            await interaction.response.send_message(
                f"It was just run. Try again in {int(wait) + 1} seconds.", ephemeral=True)
            return
        last_run[interaction.guild_id] = time.monotonic()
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
            members = await all_members(bot, interaction.guild_id)
        except discord.Forbidden:
            await reply(
                "I can't see the member list. Turn on **Server Members Intent** for me "
                "in the Discord Developer Portal (Bot page).")
            return
        except discord.HTTPException:
            await reply("Discord didn't send the member list. Try again in a minute.")
            return

        roles = {r.id: r.name for r in interaction.guild.roles if not r.is_default()}
        report = compare(data["rows"], members, roles, staff_id, mod_id,
                         data.get("cells", []), data.get("strike_list"))
        boxes = pages(report)
        if not boxes:
            await interaction.followup.send(embed=discord.Embed(
                title="✅ Orbat check", description="All good.", colour=GARNET),
                ephemeral=True)
            return
        boxes.insert(0, ("📋 Orbat check", summary(boxes)))
        await send_pages(interaction, boxes, private=True)
