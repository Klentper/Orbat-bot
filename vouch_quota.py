"""Weekly vouches: right-click Violet's /lb reply, then Apps, then Check quota.

Only the message that was right-clicked is read, so no Message Content intent
is needed.
"""

import re
import time
from datetime import timedelta

import discord

import command_log
from confirm import Confirm, sure_embed
from orbat_check import OWNER_IDS, simple

GARNET = 0x73121F
# section -> (weekly quota, next rank, total vouches needed for it)
RANKS = {
    "trialservicer": (5, "Servicer", 10),
    "servicer": (4, "Senior Servicer", 25),
    "seniorservicer": (3, "Elite Servicer", 50),
    "eliteservicer": (2, None, None),  # the next ranks are picked by the Owner
    "servicermanager": (2, None, None),
}
LOA_DAYS = 3  # an LOA covering this many days of the week excuses the quota
PAGES_KEPT = 3600  # seconds to finish right-clicking every page


def read_page(message) -> tuple[int, int, int, dict] | None:
    """(page, pages, people, {user ID: vouches}) from a weekly leaderboard."""
    for embed in message.embeds:
        title = (embed.title or "").lower()
        if "vouch leaderboard" not in title or "weekly" not in title:
            continue
        found = {
            int(uid): int(count.replace(",", ""))
            for uid, count in re.findall(
                r"<@!?(\d{17,20})>[^\d\n]*([\d,]+)\**\s*vouch", embed.description or "")
        }
        footer = embed.footer.text or ""
        page = re.search(r"Page (\d+)\s*/\s*(\d+)", footer)
        people = re.search(r"(\d+) total", footer)
        if not found or not page:
            return None
        return (int(page[1]), int(page[2]),
                int(people[1]) if people else 0, found)
    return None


def loa_days(start, end, today) -> int:
    """Days of the last seven (today included) that fall inside the LOA."""
    if not end:
        return 0
    first = today - timedelta(days=6)
    start = start or first
    return max(0, (min(end, today) - max(start, first)).days + 1)


def review(rows: list, weekly: dict, today, parse_date) -> dict:
    """Sort the Servicers tab into failed, excused and passed, and find promotions."""
    result = {"failed": [], "excused": [], "passed": [], "promote": [], "listed": set()}
    for row in rows:
        if row["tab"] != "Servicers":
            continue
        digits = re.sub(r"\D", "", row["discord_id"])
        if not digits or int(digits) in OWNER_IDS:
            continue
        uid = int(digits)
        rank = RANKS.get(simple(row["section"]))
        if not rank or uid in result["listed"]:
            continue
        result["listed"].add(uid)
        quota, next_rank, needed = rank
        got = weekly.get(uid, 0)
        away = loa_days(parse_date(row.get("loa_start") or ""),
                        parse_date(row.get("loa_end") or ""), today)
        line = f"<@{uid}> {got}/{quota} ({row['section']})"
        if got >= quota:
            result["passed"].append(line)
        elif away >= LOA_DAYS:
            result["excused"].append(f"{line}, LOA {away} days")
        else:
            result["failed"].append(line)
        total = re.sub(r"[,\s]", "", str(row.get("vouches", "")))
        if next_rank and total.isdigit() and int(total) + got >= needed:
            result["promote"].append(
                f"<@{uid}> {int(total) + got} vouches → **{next_rank}**")
    return result


def embeds(result: dict) -> list:
    out = []
    for title, key, empty in (
        ("❌ Failed quota", "failed", "Nobody."),
        ("🏝️ Excused (LOA)", "excused", None),
        ("✅ Passed", "passed", None),
        ("⬆️ Can be promoted", "promote", "Nobody yet."),
    ):
        lines = result[key] or ([empty] if empty else [])
        chunk = ""
        for line in lines:
            if len(chunk) + len(line) > 3800:
                out.append(discord.Embed(title=title, description=chunk, colour=GARNET))
                chunk = ""
            chunk += line + "\n"
        if chunk:
            out.append(discord.Embed(title=title, description=chunk, colour=GARNET))
    return out


def setup(bot, *, post_to_sheet, has_allowed_role, parse_date, today_date):
    collected: dict[int, dict] = {}  # person running it -> pages so far

    async def send(follow, boxes: list):
        # A message can hold 6000 characters of embeds, so one box each.
        for box in boxes:
            await follow.send(embed=box, ephemeral=True,
                              allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.context_menu(name="Check quota")
    async def check_quota(interaction: discord.Interaction, message: discord.Message):
        async def say(text):
            await interaction.response.send_message(text, ephemeral=True)

        if not has_allowed_role(interaction.user):
            await say("You don't have permission to use this.")
            return
        # Only Violet's own message counts, so numbers can't be typed in by hand.
        page = (read_page(message)
                if message.author.bot and message.author.name == "Violet" else None)
        if not page:
            await say("Right-click Violet's **weekly** vouch leaderboard.")
            return
        number, pages, people, found = page
        now = time.monotonic()
        got = collected.get(interaction.user.id)
        if not got or now - got["at"] > PAGES_KEPT or got["of"] != (pages, people):
            got = collected[interaction.user.id] = {"of": (pages, people), "pages": {}}
        got["at"] = now
        got["pages"][number] = found
        missing = [str(n) for n in range(1, pages + 1) if n not in got["pages"]]
        if missing:
            await say(f"Got page {number}. Still needed: **{', '.join(missing)}**. "
                      "Press Next on the leaderboard, then Check quota again.")
            return
        weekly = {uid: n for p in got["pages"].values() for uid, n in p.items()}
        if people and len(weekly) != people:
            collected.pop(interaction.user.id)
            await say(f"I read {len(weekly)} of {people} people, so the leaderboard "
                      "probably changed. Run `/lb` again.")
            return
        await interaction.response.defer(ephemeral=True)
        status, data = await post_to_sheet({"type": "roster"})
        if not (200 <= status < 300 and isinstance(data, dict) and "rows" in data):
            await interaction.followup.send(
                f"Couldn't read the sheet (status `{status}`).", ephemeral=True)
            return
        if not any("vouches" in r for r in data["rows"] if r["tab"] == "Servicers"):
            await interaction.followup.send(
                "The sheet script is out of date. Deploy the new one first.",
                ephemeral=True)
            return
        result = review(data["rows"], weekly, today_date(), parse_date)
        await send(interaction.followup, embeds(result))
        collected.pop(interaction.user.id, None)
        adding = {str(u): n for u, n in weekly.items() if u in result["listed"] and n}
        if not adding:
            return

        async def add(press):
            code, answer = await post_to_sheet({
                "type": "add_vouches", "weekly": adding, "issuer": str(press.user)})
            if not (200 <= code < 300 and isinstance(answer, dict) and answer.get("ok")):
                why = answer.get("error") if isinstance(answer, dict) else None
                await press.followup.send({
                    "already_added": "Vouches were already added in the last 6 days, "
                                     "so nothing changed.",
                }.get(why, f"Couldn't update the sheet (status `{code}`). "
                           "Check it before retrying."), ephemeral=True)
                return
            text = f"Added this week's vouches for {answer['updated']} people."
            if answer["skipped"]:
                text += " Not changed, fix by hand: " + ", ".join(
                    f"<@{u}>" for u in answer["skipped"])
            await press.followup.send(
                text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            await command_log.record(
                "Weekly vouches added", press.user, None,
                {"People": str(answer["updated"]),
                 "Vouches": str(sum(adding.values()))},
                tabs=["Servicers"])

        await interaction.followup.send(
            embed=sure_embed(
                f"Add this week's vouches to the totals of {len(adding)} people? "
                "Do this once a week."),
            view=Confirm(interaction.user.id, "Yes, add them", add), ephemeral=True)
