import asyncio
from datetime import datetime
import os
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
import discord
from discord import app_commands
from discord.ext import commands
import requests
import command_log
from confirm import Confirm, sure_embed
import end_dates
import help_command
import info_command
import loa_requests
import orbat_check
import punish_commands
import roster_commands
import trial_pings
import vouch_quota

load_dotenv()

TIMEZONE = ZoneInfo("Europe/Tallinn")
DATE_FORMAT = "%d/%m/%Y"

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
WEB_APP_URL = os.environ["WEB_APP_URL"]
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]

ROLE_IDS = {
    "ownership": int(os.environ["OWNERSHIP_ROLE_ID"]),
    "server_manager": int(os.environ["SERVER_MANAGER_ROLE_ID"]),
    "management": int(os.environ["MANAGEMENT_ROLE_ID"]),
    "head_of_mod": int(os.environ["HEAD_OF_MOD_ROLE_ID"]),
}

ALLOWED_LOA_ROLES = {
    ROLE_IDS["ownership"],
    ROLE_IDS["server_manager"],
    ROLE_IDS["management"],
    ROLE_IDS["head_of_mod"],
}

intents = discord.Intents.default()
intents.members = True  # needed to see blacklisted people rejoin
bot = commands.Bot(
    command_prefix="!",
    intents=intents,
    # Typed text such as a reason must never ping everyone or a role.
    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False),
)


def has_allowed_role(member: discord.Member | discord.User) -> bool:
    if not isinstance(member, discord.Member):
        return False
    if member.guild and member.guild.owner_id == member.id:
        return True
    return any(role.id in ALLOWED_LOA_ROLES for role in member.roles)


def today_date():
    return datetime.now(TIMEZONE).date()


def parse_date(date_str: str):
    if date_str.strip().lower() == "today":
        return today_date()
    try:
        return datetime.strptime(date_str.strip(), DATE_FORMAT).date()
    except ValueError:
        return None


def _post_to_sheet_blocking(payload: dict) -> tuple[int, dict | str]:
    body = {"secret": WEBHOOK_SECRET, **payload}
    res = requests.post(WEB_APP_URL, json=body, timeout=30)
    try:
        return res.status_code, res.json()
    except ValueError:
        return res.status_code, res.text


async def post_to_sheet(payload: dict) -> tuple[int, dict | str]:
    # Run the request in a thread so the bot stays responsive while waiting.
    try:
        return await asyncio.to_thread(_post_to_sheet_blocking, payload)
    except requests.RequestException as exc:
        # Status 0 means no reply. The details are left out to keep the URL private.
        return 0, (
            f"Request failed: {type(exc).__name__}. The change may still have "
            "gone through, so check /logs before retrying."
        )


def short(value) -> str:
    """Keep error details small enough for a Discord message."""
    text = str(value)
    return text if len(text) <= 300 else text[:300] + "…"


def sheet_error(status, data) -> str:
    """A readable reason why the sheet refused a change."""
    if isinstance(data, dict) and data.get("error") == "member_not_found":
        return (
            "They aren't on that tab of the orbat, so nothing was logged. "
            "Pick the right tab, or add them with `/adduser` first."
        )
    return f"Sheet update failed (status `{status}`): `{short(data)}`"


def split_messages(lines: list[str], limit: int = 2000) -> list[str]:
    """Join lines into as few messages as Discord's length limit allows."""
    messages = [""]
    for line in lines:
        line = line if len(line) <= 400 else line[:399] + "…"
        if messages[-1] and len(messages[-1]) + len(line) + 1 > limit:
            messages.append("")
        messages[-1] += ("\n" if messages[-1] else "") + line
    return messages


@bot.event
async def on_ready():
    await bot.tree.sync()
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")


async def give_loa_role(interaction: discord.Interaction, payload: dict):
    if interaction.guild_id is None:
        return
    ok = await record_loa(
        interaction.guild_id, int(payload["user_id"]),
        payload["start_date"], payload["end_date"], payload["tab"],
    )
    if not ok:
        await interaction.followup.send(ROLE_FAILED, ephemeral=True)


class LoaConfirmView(discord.ui.View):
    def __init__(
        self,
        issuer_id: int,
        payload: dict,
        target_display_name: str,
        duration_days: int,
    ):
        super().__init__(timeout=120)
        self.issuer_id = issuer_id
        self.payload = payload
        self.target_display_name = target_display_name
        self.duration_days = duration_days

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if interaction.user.id != self.issuer_id:
            await interaction.response.send_message(
                "Only the staff member who ran `/loa` can confirm this.",
                ephemeral=True,
            )
            return

        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content="Confirmed. Applying LOA...", view=self
        )

        status, data = await post_to_sheet(self.payload)
        if status == 200 and isinstance(data, dict) and data.get("ok"):
            ext_label = " *(Extension)*" if self.payload.get("is_extension") else ""
            cd_label = " *(Cooldown Broken)*" if self.payload.get("cd_broken") else ""
            await interaction.followup.send(
                f"LOA{ext_label}{cd_label} logged for **{self.target_display_name}** "
                f"from `{self.payload['start_date']}` to `{self.payload['end_date']}` "
                f"(`{self.duration_days}` days) — *{self.payload['reason']}*."
            )
            await command_log.log_loa(
                "/loa", interaction.user, self.payload, data, LOA_ROLE_ID)
            await give_loa_role(interaction, self.payload)
        else:
            await interaction.followup.send(
                sheet_error(status, data),
                ephemeral=True,
            )
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if interaction.user.id != self.issuer_id:
            await interaction.response.send_message(
                "Only the staff member who ran `/loa` can cancel this.",
                ephemeral=True,
            )
            return

        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content="LOA cancelled.", view=self)
        self.stop()
async def start_date_choices(interaction: discord.Interaction, current: str):
    # "Today" is offered as a suggestion; a typed date is still accepted.
    choices = []
    typed = current.strip()[:100]
    if typed and typed.lower() != "today":
        choices.append(app_commands.Choice(name=typed, value=typed))
    label = f"Today ({today_date().strftime(DATE_FORMAT)})"
    choices.append(app_commands.Choice(name=label, value="today"))
    return choices


STAFF_ROLE_ID = int(os.environ.get("STAFF_ROLE_ID") or 1527987126942306375)
MOD_TEAM_ROLE_ID = int(os.environ.get("MOD_TEAM_ROLE_ID") or 1555118079678353488)


def can_change_tab(
    user: discord.abc.User, tab: str | None, target: discord.abc.User | None = None
) -> bool:
    """Who may change a tab. tab=None means "All"; target is the person on LOA."""
    if tab in ("Servicers", "Promoters"):
        return True
    if isinstance(user, discord.Member) and (
        user.guild.owner_id == user.id
        or any(
            role.id in (ROLE_IDS["head_of_mod"], ROLE_IDS["ownership"])
            for role in user.roles
        )
    ):
        return True
    if not isinstance(target, discord.Member):
        return False  # unknown person: stay strict
    target_roles = {role.id for role in target.roles}
    if MOD_TEAM_ROLE_ID not in target_roles:
        return tab is None  # not a moderator, so "All" has no mod entry to change
    return STAFF_ROLE_ID in target_roles  # moderator who is also staff


LOA_ROLE_ID = int(os.environ.get("LOA_ROLE_ID") or 1531329652386431056)

ROLE_FAILED = (
    "The LOA role could not be updated. Check that the bot has Manage Roles "
    "and is above the LOA role."
)

async def may_change_tab(
    user: discord.abc.User, tab: str | None, target: discord.abc.User | None
) -> bool:
    """can_change_tab, plus a sheet check for moderators missing the Discord role."""
    if not can_change_tab(user, tab, target):
        return False
    if tab is not None or target is None or can_change_tab(user, "Moderators"):
        return True
    if any(role.id == MOD_TEAM_ROLE_ID for role in getattr(target, "roles", [])):
        return True  # already judged by their roles
    status, data = await post_to_sheet({"type": "find_user", "user_id": str(target.id)})
    if not (status == 200 and isinstance(data, dict) and data.get("ok")):
        return False
    return {row["tab"] for row in data.get("rows", [])} != {"Moderators"}


MOD_TAB_DENIED = (
    "Only **Head of Mod**, **Ownership** or the server owner can change "
    "the Moderators tab for this person."
)


def is_senior(user: discord.abc.User) -> bool:
    """The server owner, Ownership or a Server Manager."""
    if not isinstance(user, discord.Member):
        return False
    senior = {ROLE_IDS["ownership"], ROLE_IDS["server_manager"]}
    return user.guild.owner_id == user.id or any(r.id in senior for r in user.roles)


def is_ownership(user: discord.abc.User) -> bool:
    """The server owner or anyone with the Ownership role."""
    if not isinstance(user, discord.Member):
        return False
    if user.guild.owner_id == user.id:
        return True
    return any(role.id == ROLE_IDS["ownership"] for role in user.roles)


OVER_14_DAY_ROLES = {"server manager", "ownership", "server owner"}


def can_approve_over_14_days(user: discord.abc.User) -> bool:
    if not isinstance(user, discord.Member):
        return False
    if user.guild_permissions.administrator:
        return True
    return any(role.name.strip().lower() in OVER_14_DAY_ROLES for role in user.roles)


@bot.tree.command(name="loa", description="Log a Leave of Absence on the staff roster")
@app_commands.describe(
    member="Staff member taking LOA (defaults to you)",
    start_date="Start date in DD/MM/YYYY format",
    end_date="End date in DD/MM/YYYY format",
    reason="Reason for the LOA",
    tab="Sheet tab to change (All includes Moderators)",
)
@app_commands.choices(
    tab=[
        app_commands.Choice(name="Servicers", value="Servicers"),
        app_commands.Choice(name="Promoters", value="Promoters"),
        app_commands.Choice(name="Moderators", value="Moderators"),
        app_commands.Choice(name="All", value="All"),
    ]
)
@app_commands.autocomplete(start_date=start_date_choices)
async def loa(
    interaction: discord.Interaction,
    start_date: str,
    end_date: str,
    reason: str,
    tab: app_commands.Choice[str],
    member: discord.Member | None = None,
):
    if not has_allowed_role(interaction.user):
        await interaction.response.send_message(
            "You don't have permission to log an LOA.",
            ephemeral=True,
        )
        return

    tab_value = None if tab.value == "All" else tab.value
    if not can_change_tab(interaction.user, tab_value, member or interaction.user):
        await interaction.response.send_message(MOD_TAB_DENIED, ephemeral=True)
        return

    parsed_start = parse_date(start_date)
    parsed_end = parse_date(end_date)

    if not parsed_start or not parsed_end:
        await interaction.response.send_message(
            "Invalid date format. Use `DD/MM/YYYY` (for example, `05/01/2027`).",
            ephemeral=True,
        )
        return

    if parsed_end < parsed_start:
        await interaction.response.send_message(
            "End date cannot be earlier than start date.",
            ephemeral=True,
        )
        return

    if parsed_end < today_date():
        await interaction.response.send_message(
            "That LOA is already over. The end date can't be in the past.",
            ephemeral=True,
        )
        return

    duration_days = (parsed_end - parsed_start).days + 1
    if duration_days < 3:
        await interaction.response.send_message(
            "An LOA must be at least **3 days**.", ephemeral=True
        )
        return

    is_extension = duration_days > 7

    if duration_days > 14 and not can_approve_over_14_days(interaction.user):
        await interaction.response.send_message(
            f"LOAs over **14 days** (`{duration_days}` days) require **Server Manager**, "
            "**Ownership**, or **Server Owner** approval.",
            ephemeral=True,
        )
        return

    target = member or interaction.user
    await interaction.response.defer(thinking=True)

    if not await may_change_tab(interaction.user, tab_value, target):
        await interaction.followup.send(MOD_TAB_DENIED, ephemeral=True)
        return

    check_status, check_data = await post_to_sheet(
        {
            "type": "loa_check",
            "user_id": str(target.id),
            "username": target.name,
            "display_name": target.display_name,
            "start_date": parsed_start.strftime(DATE_FORMAT),
            "end_date": parsed_end.strftime(DATE_FORMAT),
            "tab": tab_value,
        }
    )

    if not (
        check_status == 200 and isinstance(check_data, dict) and check_data.get("ok")
    ):
        await interaction.followup.send(
            f"Could not check the LOA cooldown (status `{check_status}`), "
            "so nothing was logged. Please try again.",
            ephemeral=True,
        )
        return

    cd_info = ""
    cd_active = bool(
        check_data.get("cdActive")
        or check_data.get("cd_active")
        or check_data.get("isRed")
    )
    cd_end = check_data.get("cdEndDate") or check_data.get("cd_end_date")
    if cd_end:
        cd_info = f" (CD end date: `{cd_end}`)"

    payload = {
        "type": "loa",
        "user_id": str(target.id),
        "username": target.name,
        "display_name": target.display_name,
        "logged_by_id": str(interaction.user.id),
        "logged_by_name": interaction.user.display_name,
        "issuer": str(interaction.user),
        "start_date": parsed_start.strftime(DATE_FORMAT),
        "end_date": parsed_end.strftime(DATE_FORMAT),
        "duration_days": duration_days,
        "is_extension": is_extension,
        "cd_broken": cd_active,
        "reason": reason.strip(),
        "tab": tab_value,
    }

    reasons_needing_confirm = []
    if cd_active:
        reasons_needing_confirm.append(
            f"**LOA cooldown is active** (red end date){cd_info}"
        )
    if is_extension:
        reasons_needing_confirm.append(
            f"**Duration is over 7 days** (`{duration_days}` days — counts as an extension)"
        )

    if reasons_needing_confirm:
        view = LoaConfirmView(
            issuer_id=interaction.user.id,
            payload=payload,
            target_display_name=target.display_name,
            duration_days=duration_days,
        )
        await interaction.followup.send(
            "Confirmation required before logging this LOA:\n- "
            + "\n- ".join(reasons_needing_confirm),
            view=view,
            ephemeral=True,
        )
        return

    status, data = await post_to_sheet(payload)

    if status == 200 and isinstance(data, dict) and data.get("ok"):
        await interaction.followup.send(
            f"LOA logged for **{target.display_name}** from `{payload['start_date']}` to `{payload['end_date']}` "
            f"(`{duration_days}` days) — *{payload['reason']}*."
        )
        await command_log.log_loa("/loa", interaction.user, payload, data, LOA_ROLE_ID)
        await give_loa_role(interaction, payload)
    else:
        await interaction.followup.send(
            sheet_error(status, data),
            ephemeral=True,
        )


@bot.tree.command(
    name="logs", description="View recent audit log entries from ActionLogs"
)
@app_commands.describe(
    limit="How many entries to show (default 10, max 25)",
    target="Filter by username, ID or mention",
    action="Filter by action type (e.g. LOA, REVERT)",
)
async def logs_cmd(
    interaction: discord.Interaction,
    limit: int = 10,
    target: str | None = None,
    action: str | None = None,
):
    if not has_allowed_role(interaction.user):
        await interaction.response.send_message(
            "You do not have permission to use this command.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True)
    safe_limit = max(1, min(25, limit))

    payload = {
        "type": "logs",
        "limit": safe_limit,
        "target": target,
        "action": action,
    }

    status, data = await post_to_sheet(payload)

    if status != 200 or not isinstance(data, dict) or not data.get("ok"):
        err = data.get("error", data) if isinstance(data, dict) else data
        await interaction.followup.send(
            f"Failed to fetch logs: `{short(err)}`", ephemeral=True
        )
        return

    entries = data.get("logs", [])
    if not entries:
        await interaction.followup.send(
            "No matching audit log entries found.", ephemeral=True
        )
        return

    lines = []
    for item in entries:
        rev_tag = " `[REVERTED]`" if item.get("reverted") else ""
        lines.append(
            f"**Case #{item.get('caseNumber', '?')}**{rev_tag} — `{item.get('action', 'UNKNOWN')}` on **{item.get('target', 'Unknown')}** "
            f"({item.get('tab') or 'N/A'}) by *{item.get('issuer') or 'Unknown'}* — *{item.get('reason') or 'N/A'}*"
        )

    for message in split_messages(lines):
        await interaction.followup.send(message, ephemeral=True)


@bot.tree.command(
    name="revert",
    description="Revert an action log case if no newer conflicting changes exist",
)
@app_commands.describe(case_number="The Case # from /logs or ActionLogs")
async def revert_cmd(interaction: discord.Interaction, case_number: int):
    if not has_allowed_role(interaction.user):
        await interaction.response.send_message(
            "You do not have permission to use this command.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(thinking=True)

    log_status, log_data = await post_to_sheet(
        {"type": "logs", "limit": 1000, "target": None, "action": None}
    )
    if not (log_status == 200 and isinstance(log_data, dict) and log_data.get("ok")):
        await interaction.followup.send(
            "Could not check which tab that case belongs to, so nothing was reverted."
        )
        return
    case = next(
        (
            item
            for item in log_data.get("logs", [])
            if str(item.get("caseNumber")) == str(case_number)
        ),
        {},
    )
    # Roster cases are logged as, for example, "Servicers (roster)".
    case_tab = str(case.get("tab") or "").removesuffix(" (roster)") or None
    removed_from = str(case.get("reason") or "").split(":")[0].lower()
    if (case.get("action") == "REMOVE_USER" and "ownership" in removed_from
            and not is_ownership(interaction.user)):
        await interaction.followup.send(
            "Only **Ownership** or the server owner can restore someone to that section."
        )
        return
    if case.get("action") == "REVERT" and str(case.get("tab", "")).endswith("(roster)"):
        await interaction.followup.send(
            "That restore can't be undone. Use `/removeuser` to remove them again.")
        return
    if case.get("action") in ("PROMOTE", "DEMOTE"):
        await interaction.followup.send(
            "Use the **↩️ Reverse** button on that entry in the logs channel.")
        return
    if case.get("action") in ("STRIKE", "BLACKLIST", "ADD_USER"):
        await interaction.followup.send(
            "That case can't be reverted. Delete the strike or blacklist row on the "
            "sheet, or use `/removeuser` for an added person."
        )
        return
    if not can_change_tab(interaction.user, case_tab):
        await interaction.followup.send(
            "Only **Head of Mod**, **Ownership** or the server owner can revert "
            "Moderators cases, or cases whose tab can't be confirmed."
        )
        return

    if case.get("action") != "REMOVE_USER":
        await do_revert(interaction, case_number, case_tab)
        return

    # Putting someone back can give roles, so ask first.
    user_id = str(case.get("userId") or "")
    if user_id:
        saved = roster_commands.load_removed().get(user_id, {}).get(case_tab, [])
        roles = ", ".join(f"<@&{role_id}>" for role_id in saved) or "None recorded"
    else:
        roles = "Any roles taken when they were removed"

    async def go(press):
        await do_revert(press, case_number, case_tab)

    await interaction.followup.send(
        embed=sure_embed(
            f"Revert **Case #{case_number}** and put **{case.get('target', '?')}** "
            f"back on **{case_tab}**?",
            Roles_they_get_back=roles),
        view=Confirm(interaction.user.id, "Yes, revert", go))


async def do_revert(interaction: discord.Interaction, case_number: int, case_tab: str | None):
    payload = {
        "type": "revert",
        "case_number": case_number,
        "issuer": str(interaction.user),
    }

    status, data = await post_to_sheet(payload)

    if status != 200 or not isinstance(data, dict) or not data.get("ok"):
        err = data.get("error", "unknown") if isinstance(data, dict) else data
        msg = data.get("message", "") if isinstance(data, dict) else ""
        await interaction.followup.send(
            f"Could not revert **Case #{case_number}**: `{short(err)}` {short(msg)}".strip()
        )
        return

    await interaction.followup.send(
        f"Reverted **Case #{data.get('revertedCase', case_number)}** "
        f"(logged as **Case #{data.get('newCase', 'N/A')}**)."
    )

    given = []
    if data.get("restored") and interaction.guild is not None:
        restored_id = "".join(ch for ch in str(data.get("discordId", "")) if ch.isdigit())
        if restored_id:
            role_text, given = await restore_roles(
                interaction.guild, int(restored_id), case_tab, interaction.user)
            await interaction.followup.send(role_text)

    # Make the role match the dates that were just restored on the sheet.
    user_id = "".join(ch for ch in str(data.get("discordId", "")) if ch.isdigit())
    await command_log.record(
        "/revert", interaction.user, int(user_id) if user_id else None,
        {"Case reverted": case_number, "New case": data.get("newCase")},
        added=given, tabs=[case_tab or "Unknown"])
    if not user_id or interaction.guild_id is None:
        await interaction.followup.send(
            "I couldn't tell whose role to update, so use `/loaend` if needed.",
            ephemeral=True,
        )
        return
    # loaEnd is the latest LOA left on any tab, so start again from that.
    ok = await clear_loa(interaction.guild_id, int(user_id))
    end = parse_date(str(data.get("loaEnd", "")))
    if ok and end and end >= today_date():
        start = parse_date(str(data.get("loaStart", ""))) or today_date()
        ok = await record_loa(
            interaction.guild_id, int(user_id),
            start.strftime(DATE_FORMAT), end.strftime(DATE_FORMAT),
            data.get("loaTab") or case_tab,
        )
    if not ok:
        await interaction.followup.send(ROLE_FAILED, ephemeral=True)


record_loa, clear_loa = loa_requests.setup(
    bot,
    post_to_sheet=post_to_sheet,
    has_allowed_role=has_allowed_role,
    can_approve_over_14_days=can_approve_over_14_days,
    parse_date=parse_date,
    timezone=TIMEZONE,
    date_format=DATE_FORMAT,
    start_date_choices=start_date_choices,
    can_change_tab=can_change_tab,
    may_change_tab=may_change_tab,
    mod_tab_denied=MOD_TAB_DENIED,
    is_ownership=is_ownership,
)

info_command.setup(bot, post_to_sheet=post_to_sheet, has_allowed_role=has_allowed_role,
                   info_role_ids={STAFF_ROLE_ID, MOD_TEAM_ROLE_ID})

restore_roles = roster_commands.setup(
    bot,
    post_to_sheet=post_to_sheet,
    has_allowed_role=has_allowed_role,
    can_change_tab=can_change_tab,
    parse_date=parse_date,
    today_date=today_date,
    date_format=DATE_FORMAT,
    start_date_choices=start_date_choices,
    clear_loa=clear_loa,
    is_ownership=is_ownership,
    staff_id=STAFF_ROLE_ID,
    mod_id=MOD_TEAM_ROLE_ID, is_senior=is_senior)

orbat_check.setup(
    bot,
    post_to_sheet=post_to_sheet,
    staff_id=STAFF_ROLE_ID,
    mod_id=MOD_TEAM_ROLE_ID,
    has_allowed_role=has_allowed_role,
)

help_command.setup(bot, has_allowed_role=has_allowed_role,
                   staff_role_ids={STAFF_ROLE_ID, MOD_TEAM_ROLE_ID})

vouch_quota.setup(bot, post_to_sheet=post_to_sheet, has_allowed_role=has_allowed_role,
                  parse_date=parse_date, today_date=today_date)

end_dates.setup(
    bot,
    post_to_sheet=post_to_sheet,
    has_allowed_role=has_allowed_role,
    staff_role_ids={STAFF_ROLE_ID, MOD_TEAM_ROLE_ID},
    parse_date=parse_date,
    today_date=today_date,
)

def can_mod_blacklist(user: discord.abc.User) -> bool:
    """Everyone who has management commands except the Management role itself."""
    if not isinstance(user, discord.Member):
        return False
    senior = {ROLE_IDS["ownership"], ROLE_IDS["server_manager"], ROLE_IDS["head_of_mod"]}
    return user.guild.owner_id == user.id or any(r.id in senior for r in user.roles)


punish_commands.setup(
    bot,
    post_to_sheet=post_to_sheet,
    has_allowed_role=has_allowed_role,
    is_ownership=is_ownership,
    can_mod_blacklist=can_mod_blacklist,
    clear_loa=clear_loa,
    timezone=TIMEZONE,
    parse_date=parse_date,
    staff_id=STAFF_ROLE_ID,
    mod_id=MOD_TEAM_ROLE_ID,
)

trial_pings.setup(
    bot,
    post_to_sheet=post_to_sheet,
    split_messages=split_messages,
    parse_date=parse_date,
    timezone=TIMEZONE,
    role_id=ROLE_IDS["management"],
    mod_role_id=ROLE_IDS["head_of_mod"],
    staff_id=STAFF_ROLE_ID,
    mod_id=MOD_TEAM_ROLE_ID,
)

command_log.setup(
    bot,
    post_to_sheet=post_to_sheet,
    has_allowed_role=has_allowed_role,
    is_ownership=is_ownership,
    can_mod_blacklist=can_mod_blacklist,
    can_change_tab=can_change_tab,
    clear_loa=clear_loa,
    record_loa=record_loa,
    parse_date=parse_date,
    today_date=today_date,
    date_format=DATE_FORMAT, is_senior=is_senior)

bot.run(DISCORD_TOKEN)