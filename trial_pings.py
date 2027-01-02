"""Pings about ended trials, at most once a day in each place.

Moderator trials go to the Head of Mod notes, the rest to the manager announcements.
The managers also get their Thursday and Sunday reminders, in the same message
as any ended trials so there is still only one ping.
"""

import json
import logging
import os
import re
from datetime import datetime, time
from pathlib import Path

import discord
from discord.ext import tasks

from orbat_check import all_members, compare

log = logging.getLogger("orbat")
STATE_FILE = Path(__file__).with_name("trial_pings.json")
# Estonian time. The later two are retries in case the sheet didn't answer.
RUN_MINUTES = (0, 15, 45)


def load_pinged() -> set:
    try:
        return set(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return set()


def save_pinged(keys: set) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(keys), indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def ended_trials(rows: list, today, parse_date) -> dict:
    """Key -> message line for every trial whose end date has passed."""
    ended = {}
    for row in rows:
        username = row["username"].strip()
        match = re.search(r"Trial until (\d{1,2}/\d{1,2}/\d{4})", row.get("notes", ""))
        end = parse_date(match.group(1)) if match else None
        if not username or not end or end >= today:
            continue
        digits = re.sub(r"\D", "", row["discord_id"])
        person = f"<@{digits}> (`{digits}`)" if digits else f"`{username}`"
        where = f"{row['tab']} / {row['section'] or 'no section'}"
        # A new end date (a longer trial) gets its own ping.
        key = f"{digits or username.lower()}|{row['tab']}|{match.group(1)}"
        ended[key] = f"• {person} {where}, ended `{match.group(1)}`"
    return ended


# Weekday (Monday is 0) -> what the managers are reminded about.
WEEKLY = {
    3: "🗒️ It's Thursday: **staff feedback** is today.",
    6: "📈 It's Sunday: **Promo/demo list** is today.",
}


def count_mistakes(report: list) -> int:
    """How many problems /orbatcheck lists. "Not checked" sections aren't mistakes."""
    total, counting = 0, False
    for line in report:
        if line.startswith("**"):
            counting = not line.startswith("**Ranks not checked")
        elif counting:
            total += 1
    return total


def setup(bot, *, post_to_sheet, split_messages, parse_date, timezone, role_id,
          mod_role_id, staff_id, mod_id):
    channel_id = int(os.environ.get("TRIAL_PING_CHANNEL_ID") or 1560593603192160286)
    mod_channel_id = int(os.environ.get("MOD_TRIAL_PING_CHANNEL_ID") or 1562518073473241108)
    pinged = load_pinged()

    async def orbat_reminder(guild, data: dict) -> str:
        try:
            members = await all_members(bot, guild.id)
            roles = {r.id: r.name for r in guild.roles if not r.is_default()}
            total = count_mistakes(compare(
                data["rows"], members, roles, staff_id, mod_id,
                data.get("cells", []), data.get("strike_list")))
        except Exception as exc:  # the trial ping matters more than the count
            log.error("Orbat reminder error: %r", exc)
            return "📋 Remember to run `/orbatcheck`."
        if not total:
            return "📋 `/orbatcheck` found no mistakes."
        plural = "" if total == 1 else "s"
        return f"📋 Run `/orbatcheck`: it found **{total}** mistake{plural}."

    async def ping(now, ended: dict, channel_id: int, role_id: int, day: str, data=None,
                   weekly: str | None = None):
        """One message for the new endings, if this place hasn't had one today."""
        today_key = f"{day} on {now.date().isoformat()}"
        new = {key: line for key, line in ended.items() if key not in pinged}
        if not (new or weekly) or today_key in pinged:
            return  # anything new waits for tomorrow
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        lines = [f"<@&{role_id}>"]
        if weekly:
            lines.append(weekly)
        if new:
            lines += ["These trials have ended:", *new.values()]
            if data:
                lines.append(await orbat_reminder(channel.guild, data))
        for message in split_messages(lines):
            await channel.send(message, allowed_mentions=discord.AllowedMentions(
                everyone=False, users=False, roles=[discord.Object(role_id)]))
        pinged.difference_update({k for k in pinged if k.startswith(f"{day} on ")})
        pinged.update(new, [today_key])
        save_pinged(pinged)

    async def check():
        now = datetime.now(timezone)
        status, data = await post_to_sheet({"type": "roster"})
        if not (status == 200 and isinstance(data, dict) and data.get("ok")):
            if now.minute < RUN_MINUTES[-1]:
                return  # the next run retries
            log.error("Couldn't read the sheet for the midnight pings (status %s)", status)
            data = None  # last try: the weekly reminder doesn't need the sheet
        rows = data.get("rows", []) if data else []
        for mods, channel, role, day in (
            (False, channel_id, role_id, "pinged"),
            (True, mod_channel_id, mod_role_id, "mods pinged"),
        ):
            wanted = [r for r in rows if (r["tab"] == "Moderators") == mods]
            try:
                await ping(now, ended_trials(wanted, now.date(), parse_date),
                           channel, role, day, None if mods else data,
                           None if mods else WEEKLY.get(now.weekday()))
            except discord.HTTPException as exc:  # one place failing mustn't stop the other
                log.error("Trial ping error in %s: %r", channel, exc)

    @tasks.loop(time=[time(0, m, tzinfo=timezone) for m in RUN_MINUTES])
    async def trial_timer():
        try:
            await check()
        except Exception as exc:  # keep the timer running
            log.error("Trial ping error: %r", exc)

    async def start_timer():
        if not trial_timer.is_running():
            trial_timer.start()

    bot.add_listener(start_timer, "on_ready")
