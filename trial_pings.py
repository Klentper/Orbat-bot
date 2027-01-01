"""Pings Management when trials have ended, at most once a day."""

import json
import os
import re
from datetime import datetime
from pathlib import Path

import discord
from discord.ext import tasks

STATE_FILE = Path(__file__).with_name("trial_pings.json")
FIRST_HOUR = 10  # Estonian time, so nobody is pinged at night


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


def setup(bot, *, post_to_sheet, split_messages, parse_date, timezone, role_id):
    channel_id = int(os.environ.get("TRIAL_PING_CHANNEL_ID") or 1560593603192160286)
    pinged = load_pinged()

    async def check():
        now = datetime.now(timezone)
        today_key = f"pinged on {now.date().isoformat()}"
        if now.hour < FIRST_HOUR or today_key in pinged:
            return  # anything new waits for tomorrow
        status, data = await post_to_sheet({"type": "roster"})
        if not (status == 200 and isinstance(data, dict) and data.get("ok")):
            return  # try again next hour
        ended = ended_trials(data.get("rows", []), now.date(), parse_date)
        new = {key: line for key, line in ended.items() if key not in pinged}
        if not new:
            return
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        lines = [f"<@&{role_id}> these trials have ended:", *new.values()]
        for message in split_messages(lines):
            await channel.send(message, allowed_mentions=discord.AllowedMentions(
                everyone=False, users=False, roles=[discord.Object(role_id)]))
        pinged.difference_update({k for k in pinged if k.startswith("pinged on ")})
        pinged.update(new, [today_key])
        save_pinged(pinged)

    @tasks.loop(hours=1)
    async def trial_timer():
        try:
            await check()
        except Exception as exc:  # keep the timer running
            print(f"Trial ping error: {exc!r}")

    async def start_timer():
        if not trial_timer.is_running():
            trial_timer.start()

    bot.add_listener(start_timer, "on_ready")
