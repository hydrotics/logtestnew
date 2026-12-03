
from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, NamedTuple

import aiohttp
import discord
from discord import app_commands

from settings import CONFIG

logger = logging.getLogger("discord-log-bot.game_ban")

_ROBLOX_API = CONFIG["roblox_api"]
ROBLOX_USERS_API = str(_ROBLOX_API["users_url"])
ROBLOX_THUMBNAILS_API = str(_ROBLOX_API["thumbnails_url"])
REQUEST_TIMEOUT = float(_ROBLOX_API["request_timeout_seconds"])
BAN_LOGGING_CHANNEL_ID = int(CONFIG["game_ban"]["logging_channel_id"])

OPEN_CLOUD_RESTRICTION_URL = (
    "https://apis.roblox.com/cloud/v2/universes/{universe_id}/user-restrictions/{user_id}"
)
OPEN_CLOUD_LOGS_URL = (
    "https://apis.roblox.com/cloud/v2/universes/{universe_id}/user-restrictions:listLogs"
)

UNIVERSE_ENVS: tuple[tuple[str, str], ...] = (
    ("Main", "BAN_UNIVERSE_ID_MAIN"),
    ("Tester", "BAN_UNIVERSE_ID_TESTER"),
)

ACCEPTED_COLOUR = discord.Colour(int(CONFIG["colours"]["accepted"]))

LOG_PAGE_SIZE = 100
MAX_LOG_PAGES = 3
RECORDS_PER_PAGE = 3
MAX_HISTORY_REASON = 200
HISTORY_MERGE_WINDOW = 120
HISTORY_VIEW_TIMEOUT = 840
HISTORY_EPHEMERAL = True
UNBAN_LOG_LOOKUP_WINDOW = 120
UNBAN_LOG_MATCH_WINDOW = 300
UNBAN_LOG_LOOKUP_LIMIT = 100

_UNBAN_LOG_USER_RE = re.compile(r"\(`(\d+)`\) has been unbanned\.", re.IGNORECASE)
_UNBAN_LOG_ACTOR_RE = re.compile(r"\*\*Issued by:\*\*\s*<@!?(\d+)>", re.IGNORECASE)
_UNBAN_LOG_TIME_RE = re.compile(
    r"\*\*Issued by:\*\*.*?<t:(\d+):f>", re.IGNORECASE | re.DOTALL
)


def _role_ids(value: Any) -> tuple[int, ...]:
    """A clean, de-duplicated tuple of role IDs from a list in config/settings."""
    if not isinstance(value, (list, tuple, set)):
        return ()
    ids: list[int] = []
    for item in value:
        try:
            role_id = int(item)
        except (TypeError, ValueError):
            continue
        if role_id > 0 and role_id not in ids:
            ids.append(role_id)
    return tuple(ids)


_GAME_BAN_DEFAULTS = CONFIG["game_ban"]
REMOTE_BAN_ROLE_IDS: tuple[int, ...] = _role_ids(
    _GAME_BAN_DEFAULTS.get("remote_ban_access")
)
FETCH_BAN_ROLE_IDS: tuple[int, ...] = _role_ids(
    _GAME_BAN_DEFAULTS.get("fetch_ban_access")
)


def get_game_ban_settings() -> tuple[tuple[int, ...], tuple[int, ...]]:
    return REMOTE_BAN_ROLE_IDS, FETCH_BAN_ROLE_IDS


def apply_game_ban_settings(remote_ban_role_ids: Any, fetch_ban_role_ids: Any) -> None:
    global REMOTE_BAN_ROLE_IDS, FETCH_BAN_ROLE_IDS
    REMOTE_BAN_ROLE_IDS = _role_ids(remote_ban_role_ids)
    FETCH_BAN_ROLE_IDS = _role_ids(fetch_ban_role_ids)


MIN_USERNAME_LENGTH = 3
MAX_USERNAME_LENGTH = 20
MAX_DISPLAY_REASON = 400
MAX_PRIVATE_REASON = 1000
MAX_SHOWN_REASON = 300
MAX_HEADSHOT_BYTES = 7_500_000

_USERNAME_RE = re.compile(r"[A-Za-z0-9_]+")
_DURATION_RE = re.compile(r"(?:\d+[smhdw])+")
_DURATION_PART_RE = re.compile(r"(\d+)([smhdw])")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_PERMANENT_WORDS = {"inf", "perm", "permanent", "forever", "infinite", "indefinite"}
_STAFF_TAG_RE = re.compile(r"\s*\[staff:(\d{15,25})\]", re.IGNORECASE)
_FRACTION_RE = re.compile(r"\.(\d+)")

_NO_PERMISSION = "You don't have permission to use this command."
_BAD_USERNAME = (
    f"That isn't a valid username. Use {MIN_USERNAME_LENGTH}-{MAX_USERNAME_LENGTH} "
    "characters: letters, numbers and `_` only, with no spaces."
)
NOT_CONFIGURED_MESSAGE = (
    "The ban API isn't configured. Set `BAN_API_KEY`, `BAN_UNIVERSE_ID_MAIN` and "
    "`BAN_UNIVERSE_ID_TESTER` in `.env`."
)


class BanError(Exception):
    pass


class Restriction(NamedTuple):
    start_ts: float | None
    seconds: int | None
    reason: str
    staff_id: int | None

    @property
    def expires_ts(self) -> int | None:
        if self.seconds is None or self.start_ts is None:
            return None
        return int(self.start_ts) + self.seconds


class PastBan(NamedTuple):
    """One moderation record, rebuilt from Roblox's restriction change log."""

    locations: tuple[str, ...]
    start_ts: int
    seconds: int | None
    end_ts: int
    how: str
    reason: str
    staff_id: int | None
    staff_label: str | None
    kind: str = "ban"


_session: aiohttp.ClientSession | None = None


def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            connector=aiohttp.TCPConnector(limit=10, ttl_dns_cache=300),
        )
    return _session


async def close_http_session() -> None:
    """Optional: call once on bot shutdown to close the pooled session cleanly."""
    if _session is not None and not _session.closed:
        await _session.close()


def parse_duration(text: str) -> tuple[str, int | None]:
    """Returns (label, seconds). seconds is None for a permanent ban."""
    value = text.strip().lower().replace(" ", "")
    if value in _PERMANENT_WORDS:
        return "inf", None
    if not _DURATION_RE.fullmatch(value):
        raise BanError(
            "That isn't a valid duration. Use `inf` for permanent, or a time like "
            "`30m`, `12h`, `7d`, `2w` or `1d12h`."
        )
    seconds = sum(
        int(amount) * _UNIT_SECONDS[unit]
        for amount, unit in _DURATION_PART_RE.findall(value)
    )
    if seconds <= 0:
        raise BanError("The duration must be greater than zero.")
    return value, seconds


def _format_seconds(seconds: int) -> str:
    parts: list[str] = []
    for unit, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            amount, seconds = divmod(seconds, size)
            parts.append(f"{amount}{unit}")
    return "".join(parts) or "0s"


def _parse_time(value: Any) -> float | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    text = _FRACTION_RE.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _parse_api_duration(duration: Any) -> int | None:
    """Roblox sends durations like '3600s'. Missing/invalid = permanent (None)."""
    if not duration:
        return None
    try:
        return int(float(str(duration).rstrip("s")))
    except ValueError:
        return None


def _split_private_reason(info: dict[str, Any]) -> tuple[str, int | None]:
    """(reason, staff id) from a restriction / log entry."""
    private = str(info.get("privateReason") or "")
    match = _STAFF_TAG_RE.search(private)
    reason = _STAFF_TAG_RE.sub("", private).strip() or str(info.get("displayReason") or "").strip()
    return reason or "No reason provided", int(match.group(1)) if match else None


def parse_restriction(data: dict[str, Any]) -> Restriction | None:
    """The active game ban in an Open Cloud response, or None if there isn't one."""
    info = data.get("gameJoinRestriction") or {}
    if not info.get("active"):
        return None
    start_ts = _parse_time(info.get("startTime"))
    seconds = _parse_api_duration(info.get("duration"))
    if seconds is not None and start_ts is not None and start_ts + seconds <= time.time():
        return None
    reason, staff_id = _split_private_reason(info)
    return Restriction(start_ts, seconds, reason, staff_id)


def _display_reason(reason: str, limit: int = MAX_SHOWN_REASON) -> str:
    value = re.sub(r"\s+", " ", reason.strip() or "No reason provided")
    if len(value) > limit:
        value = value[: limit - 1] + "…"
    return discord.utils.escape_markdown(value)


def _duration_text(seconds: int | None) -> str:
    return "inf" if seconds is None else _format_seconds(seconds)


def _expires_text(seconds: int | None, expires_ts: int | None) -> str:
    if seconds is None:
        return "Never"
    if expires_ts is None:
        return "Unknown"
    return f"<t:{expires_ts}:R>"


def _locations_text(locations: list[str] | None) -> str:
    return " & ".join(locations) if locations else "None"


def _moderator_label(log: dict[str, Any]) -> str | None:
    """Identify moderation events not issued through this bot."""
    return "Manually"


def _history_reason_and_staff(info: dict[str, Any]) -> tuple[str, int | None]:
    private = str(info.get("privateReason") or "")
    match = _STAFF_TAG_RE.search(private)
    reason = _STAFF_TAG_RE.sub("", private).strip()
    if not reason and not match:
        reason = str(info.get("displayReason") or "").strip()
    return reason, int(match.group(1)) if match else None


def _past_bans_from_logs(logs: list[dict[str, Any]], label: str, now: float) -> list[PastBan]:
    """Turn Roblox's restriction change log into ban and unban records."""
    chains: dict[str, list[tuple[float, dict[str, Any]]]] = {}
    for log in logs:
        created = _parse_time(log.get("createTime"))
        if created is not None:
            chains.setdefault(str(log.get("place") or ""), []).append((created, log))

    results: list[PastBan] = []

    def close(current: dict[str, Any], at: float, how: str) -> bool:
        start, seconds = current["start"], current["seconds"]
        expired = seconds is not None and start + seconds <= at
        if expired:
            at, how = start + seconds, "expired"
        results.append(
            PastBan(
                (label,), int(start), seconds, int(at), how,
                current["reason"], current["staff_id"], current["staff_label"], "ban",
            )
        )
        return expired

    for chain in chains.values():
        chain.sort(key=lambda item: item[0])
        current: dict[str, Any] | None = None
        for created, log in chain:
            unban_is_expiry = False
            if current is not None:
                if log.get("active"):
                    close(current, created, "replaced")
                else:
                    unban_is_expiry = close(current, created, "lifted")
                current = None
            if log.get("active"):
                reason, staff_id = _split_private_reason(log)
                current = {
                    "start": _parse_time(log.get("startTime")) or created,
                    "seconds": _parse_api_duration(log.get("duration")),
                    "reason": reason,
                    "staff_id": staff_id,
                    "staff_label": None if staff_id else _moderator_label(log),
                }
            elif not unban_is_expiry:
                reason, staff_id = _history_reason_and_staff(log)
                results.append(
                    PastBan(
                        (label,),
                        int(created),
                        None,
                        int(created),
                        "unbanned",
                        reason,
                        staff_id,
                        None if staff_id else _moderator_label(log),
                        "unban",
                    )
                )
        if current is not None and current["seconds"] is not None:
            expiry = current["start"] + current["seconds"]
            if expiry <= now:
                close(current, expiry, "expired")
    return results


def _merge_past_bans(groups: list[list[PastBan]]) -> list[PastBan]:
    """Combine matching bans applied to several games."""
    merged: list[PastBan] = []
    for ban in sorted((b for group in groups for b in group), key=lambda b: b.start_ts, reverse=True):
        for index, other in enumerate(merged):
            if (
                other.seconds == ban.seconds
                and other.kind == ban.kind
                and other.reason == ban.reason
                and other.staff_id == ban.staff_id
                and abs(other.start_ts - ban.start_ts) <= HISTORY_MERGE_WINDOW
                and not set(other.locations) & set(ban.locations)
            ):
                merged[index] = other._replace(
                    locations=other.locations + ban.locations,
                    end_ts=max(other.end_ts, ban.end_ts),
                )
                break
        else:
            merged.append(ban)
    merged.sort(key=lambda b: b.start_ts, reverse=True)
    return merged


_HOW_TEXT = {
    "expired": "expired",
    "lifted": "lifted early",
    "replaced": "replaced by a new ban",
}


def _record_text(number: int, ban: PastBan) -> str:
    issued_by = f"<@{ban.staff_id}>" if ban.staff_id else (ban.staff_label or "Unknown")
    fields = [
        f"### Record #{number} · {ban.kind.title()}",
        f"**Issued:** <t:{ban.start_ts}:f> · {issued_by}",
    ]
    if ban.kind == "ban":
        fields.append(f"**Duration:** {_duration_text(ban.seconds)}")
    fields.append(f"**Locations:** {_locations_text(list(ban.locations))}")
    if ban.reason or ban.kind == "ban":
        fields.append(
            f"**Reason:** {_display_reason(ban.reason, MAX_HISTORY_REASON)}"
        )
    return "\n".join(fields)


class _GreyButton(discord.ui.Button):
    def __init__(
        self,
        label: str,
        handler: Callable[[discord.Interaction], Awaitable[None]],
        disabled: bool = False,
    ) -> None:
        super().__init__(style=discord.ButtonStyle.secondary, label=label, disabled=disabled)
        self._handler = handler

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._handler(interaction)


class _GatedView(discord.ui.LayoutView):
    """Only people allowed to use /fetch_ban can press its buttons."""

    def __init__(
        self,
        timeout: float | None,
        may_view: Callable[[discord.User | discord.Member], bool],
    ) -> None:
        super().__init__(timeout=timeout)
        self.may_view = may_view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.may_view(interaction.user):
            return True
        await interaction.response.send_message(_NO_PERMISSION, ephemeral=True)
        return False


class HistoryPagerView(_GatedView):
    """The moderation history pager."""

    def __init__(
        self,
        *,
        roblox_name: str,
        roblox_id: int,
        past_bans: tuple[PastBan, ...],
        may_view: Callable[[discord.User | discord.Member], bool],
    ) -> None:
        pages = max(1, -(-len(past_bans) // RECORDS_PER_PAGE))
        super().__init__(HISTORY_VIEW_TIMEOUT if pages > 1 else None, may_view)
        self.pages = pages
        self.roblox_name = roblox_name
        self.roblox_id = roblox_id
        self.past_bans = past_bans
        self.page = 0
        self.interaction: discord.Interaction | None = None
        self.buttons: tuple[_GreyButton, _GreyButton] | None = None
        self._render()

    def _render(self) -> None:
        self.clear_items()
        container = discord.ui.Container(accent_colour=ACCEPTED_COLOUR)
        count = len(self.past_bans)
        container.add_item(
            discord.ui.TextDisplay(
                "# **Moderation History**\n"
                f"{discord.utils.escape_markdown(self.roblox_name)} (`{self.roblox_id}`) · "
                f"{count} past moderation{'' if count == 1 else 's'}"
            )
        )
        start = self.page * RECORDS_PER_PAGE
        for number, ban in enumerate(
            self.past_bans[start : start + RECORDS_PER_PAGE],
            start=start,
        ):
            container.add_item(discord.ui.Separator())
            case_number = count - number
            container.add_item(
                discord.ui.TextDisplay(_record_text(case_number, ban))
            )
        if self.pages > 1:
            self.buttons = (
                _GreyButton("<", lambda i: self.turn_page(i, -1), self.page <= 0),
                _GreyButton(">", lambda i: self.turn_page(i, 1), self.page >= self.pages - 1),
            )
            container.add_item(discord.ui.Separator())
            container.add_item(discord.ui.TextDisplay(f"-# Page {self.page + 1}/{self.pages}"))
            container.add_item(discord.ui.ActionRow(*self.buttons))
        self.add_item(container)

    async def turn_page(self, interaction: discord.Interaction, step: int) -> None:
        self.page = min(max(self.page + step, 0), self.pages - 1)
        self._render()
        await interaction.response.edit_message(view=self)

    async def on_timeout(self) -> None:
        if self.interaction is not None and self.buttons is not None:
            for button in self.buttons:
                button.disabled = True
            try:
                await self.interaction.edit_original_response(view=self)
            except discord.HTTPException:
                pass
            self.interaction = None


class HistoryLayoutView(_GatedView):
    """The /fetch_ban result when the player has past bans."""

    def __init__(
        self,
        *,
        roblox_name: str,
        roblox_id: int,
        past_bans: list[PastBan],
        may_view: Callable[[discord.User | discord.Member], bool],
    ) -> None:
        super().__init__(HISTORY_VIEW_TIMEOUT, may_view)
        self.roblox_name = roblox_name
        self.roblox_id = roblox_id
        self.past_bans: tuple[PastBan, ...] = tuple(past_bans)
        self.message: discord.Message | None = None
        self.history_button = _GreyButton("Moderation History", self.show_history)

    async def show_history(self, interaction: discord.Interaction) -> None:
        pager = HistoryPagerView(
            roblox_name=self.roblox_name,
            roblox_id=self.roblox_id,
            past_bans=self.past_bans,
            may_view=self.may_view,
        )
        await interaction.response.send_message(
            view=pager,
            ephemeral=HISTORY_EPHEMERAL,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        pager.interaction = interaction

    async def on_timeout(self) -> None:
        self.history_button.disabled = True
        self.past_bans = ()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
            self.message = None


async def _fetch_headshot_file(
    session: aiohttp.ClientSession,
    user_id: int,
) -> discord.File | None:
    """Download a small Roblox headshot and return it as a Discord upload."""
    try:
        async with session.get(
            f"{ROBLOX_THUMBNAILS_API}/v1/users/avatar-headshot",
            params={
                "userIds": user_id,
                "size": "150x150",
                "format": "Png",
                "isCircular": "false",
            },
        ) as response:
            if response.status != 200:
                return None
            payload = await response.json()

        entries = payload.get("data", [])
        if not entries or entries[0].get("state") != "Completed":
            return None
        image_url = entries[0].get("imageUrl")
        if not image_url:
            return None

        async with session.get(str(image_url)) as image_response:
            if image_response.status != 200:
                return None
            if (image_response.content_length or 0) > MAX_HEADSHOT_BYTES:
                return None
            image_bytes = await image_response.read()

        if not image_bytes or len(image_bytes) > MAX_HEADSHOT_BYTES:
            return None

        return discord.File(
            fp=io.BytesIO(image_bytes),
            filename=f"roblox_{user_id}_headshot.png",
        )
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        logger.debug("Could not fetch Roblox headshot for %s", user_id, exc_info=True)
        return None


def build_ban_view(
    *,
    roblox_name: str,
    roblox_id: int,
    duration_label: str,
    seconds: int | None,
    expires_ts: int | None,
    reason: str,
    show_log_notice: bool,
    is_log_message: bool = False,
    issued_by: str | None = None,
    issued_at: int | None = None,
    avatar_file: discord.File | None = None,
    locations: list[str] | None = None,
    is_unban: bool = False,
) -> discord.ui.LayoutView:
    """Build the public moderation confirmation or its separate log entry."""
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_colour=ACCEPTED_COLOUR)
    safe_name = discord.utils.escape_markdown(roblox_name)

    details = [] if is_unban else [
        f"**Duration:** {duration_label or _duration_text(seconds)}",
        f"**Expires:** {_expires_text(seconds, expires_ts)}",
    ]

    if is_log_message:
        if is_unban:
            intro = f"Player {safe_name} (`{roblox_id}`) has been unbanned."
            if reason.strip():
                details.append(f"**Reason:** {_display_reason(reason)}")
            title = "# **Player Unbanned**"
        else:
            intro = (
                f"Player {safe_name} (`{roblox_id}`) has been banned for:\n"
                f"> {_display_reason(reason)}"
            )
            title = "# **Player Banned**"
        staff_text = issued_by or "Unknown"
        date_text = f"<t:{issued_at}:f>" if issued_at is not None else "Unknown"
        content = "\n\n".join(
            [
                title + "\n" + intro,
                "\n".join(
                    details
                    + [
                        f"**Locations:** {_locations_text(locations)}",
                        f"**Issued by:** {staff_text} · {date_text}",
                    ]
                ),
            ]
        )
        container.add_item(discord.ui.TextDisplay(content))
    else:
        if is_unban:
            if BAN_LOGGING_CHANNEL_ID and show_log_notice:
                announcement = (
                    f"The unban for {safe_name} (`{roblox_id}`) was logged in "
                    f"<#{BAN_LOGGING_CHANNEL_ID}>."
                )
            elif BAN_LOGGING_CHANNEL_ID:
                announcement = (
                    f"The unban for {safe_name} (`{roblox_id}`) was applied, but could not be "
                    f"logged in <#{BAN_LOGGING_CHANNEL_ID}>."
                )
            else:
                announcement = (
                    f"The unban for {safe_name} (`{roblox_id}`) was applied. "
                    "No logging channel is configured."
                )
            title = "# **Successfully Unbanned**"
            public_details = (
                [f"**Reason:** {_display_reason(reason)}"] if reason.strip() else []
            )
        else:
            if BAN_LOGGING_CHANNEL_ID and show_log_notice:
                announcement = (
                    f"The ban for {safe_name} (`{roblox_id}`) was logged in "
                    f"<#{BAN_LOGGING_CHANNEL_ID}>."
                )
            elif BAN_LOGGING_CHANNEL_ID:
                announcement = (
                    f"The ban for {safe_name} (`{roblox_id}`) was applied, but could not be "
                    f"logged in <#{BAN_LOGGING_CHANNEL_ID}>."
                )
            else:
                announcement = (
                    f"The ban for {safe_name} (`{roblox_id}`) was applied. "
                    "No logging channel is configured."
                )
            title = "# **Successfully Banned**"
            public_details = details + [f"**Reason:** {_display_reason(reason)}"]

        content = "\n\n".join(
            [title + "\n" + announcement, "\n".join(public_details)]
        )
        text = discord.ui.TextDisplay(content)
        if avatar_file is not None:
            container.add_item(
                discord.ui.Section(
                    text,
                    accessory=discord.ui.Thumbnail(
                        media=avatar_file,
                        description=f"{roblox_name} Roblox avatar",
                    ),
                )
            )
        else:
            container.add_item(text)

    view.add_item(container)
    return view


def build_status_view(
    *,
    roblox_name: str,
    roblox_id: int,
    restriction: Restriction | None,
    locations: list[str] | None = None,
    past_bans: list[PastBan] | None = None,
    may_view: Callable[[discord.User | discord.Member], bool] | None = None,
) -> discord.ui.LayoutView:
    """Build the compact, text-only /fetch_ban result with a green accent."""
    if past_bans and may_view is not None:
        view: discord.ui.LayoutView = HistoryLayoutView(
            roblox_name=roblox_name,
            roblox_id=roblox_id,
            past_bans=past_bans,
            may_view=may_view,
        )
    else:
        view = discord.ui.LayoutView(timeout=None)

    container = discord.ui.Container(accent_colour=ACCEPTED_COLOUR)
    safe_name = discord.utils.escape_markdown(roblox_name)

    if restriction is None:
        content = (
            "# **Ban Info**\n"
            f"{safe_name} (`{roblox_id}`) is not currently banned from the game."
        )
    else:
        issued_by = f"<@{restriction.staff_id}>" if restriction.staff_id else "Unknown"
        issued_at = (
            f"<t:{int(restriction.start_ts)}:f>"
            if restriction.start_ts is not None
            else "Unknown"
        )
        content = (
            "# **Ban Info**\n"
            f"{safe_name} (`{roblox_id}`) is currently banned from the game.\n\n"
            f"**Duration:** {_duration_text(restriction.seconds)}\n"
            f"**Expires:** {_expires_text(restriction.seconds, restriction.expires_ts)}\n"
            f"**Locations:** {_locations_text(locations)}\n"
            f"**Reason:** {_display_reason(restriction.reason)}\n"
            f"**Issued:** {issued_by} · {issued_at}"
        )

    container.add_item(discord.ui.TextDisplay(content))
    if isinstance(view, HistoryLayoutView):
        container.add_item(discord.ui.ActionRow(view.history_button))
    view.add_item(container)
    return view


async def _lookup_user(
    session: aiohttp.ClientSession,
    username: str,
) -> dict[str, Any] | None:
    async with session.post(
        f"{ROBLOX_USERS_API}/v1/usernames/users",
        json={"usernames": [username], "excludeBannedUsers": False},
    ) as response:
        if response.status == 429:
            raise BanError("Roblox is rate limiting username lookups. Try again shortly.")
        if response.status != 200:
            raise BanError(f"Roblox username lookup failed (HTTP {response.status}).")
        data = await response.json()
    users = data.get("data", [])
    return users[0] if users else None


async def _raise_api_error(response: aiohttp.ClientResponse, label: str) -> None:
    try:
        detail = str((await response.json()).get("message") or "")[:200]
    except (aiohttp.ContentTypeError, ValueError):
        detail = ""

    if response.status in (401, 403):
        raise BanError(
            f"The ban API key was rejected for the {label} game. Check `BAN_API_KEY` and that "
            "it has user-restrictions read and write access for that game."
        )
    if response.status == 404:
        raise BanError(
            f"The {label} game (universe) or user wasn't found. "
            f"Check `BAN_UNIVERSE_ID_{label.upper()}`."
        )
    if response.status == 429:
        raise BanError("The ban API is rate limiting requests. Try again shortly.")
    raise BanError(
        f"The ban API returned HTTP {response.status} for the {label} game. {detail}".strip()
    )


async def _get_restriction(
    session: aiohttp.ClientSession,
    *,
    api_key: str,
    universe_id: str,
    label: str,
    user_id: int,
) -> Restriction | None:
    async with session.get(
        OPEN_CLOUD_RESTRICTION_URL.format(universe_id=universe_id, user_id=user_id),
        headers={"x-api-key": api_key},
    ) as response:
        if response.status == 404:
            return None
        if response.status == 200:
            return parse_restriction(await response.json())
        await _raise_api_error(response, label)
    return None


async def _get_restrictions(
    session: aiohttp.ClientSession,
    *,
    api_key: str,
    universes: list[tuple[str, str]],
    user_id: int,
) -> list[Restriction | None]:
    outcomes = await asyncio.gather(
        *(
            _get_restriction(
                session,
                api_key=api_key,
                universe_id=universe_id,
                label=label,
                user_id=user_id,
            )
            for label, universe_id in universes
        ),
        return_exceptions=True,
    )
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
    return list(outcomes)  # type: ignore[arg-type]


async def _get_past_bans(
    session: aiohttp.ClientSession,
    *,
    api_key: str,
    universe_id: str,
    label: str,
    user_id: int,
) -> list[PastBan]:
    """Finished bans for a user in one game, from the restriction change log."""
    logs: list[dict[str, Any]] = []
    token: str | None = None
    try:
        for _ in range(MAX_LOG_PAGES):
            params: dict[str, Any] = {
                "maxPageSize": LOG_PAGE_SIZE,
                "filter": f"user == 'users/{user_id}'",
            }
            if token:
                params["pageToken"] = token

            async with session.get(
                OPEN_CLOUD_LOGS_URL.format(universe_id=universe_id),
                headers={"x-api-key": api_key},
                params=params,
            ) as response:
                if response.status != 200:
                    if response.status != 404:
                        logger.warning(
                            "Ban history lookup returned HTTP %s for the %s game",
                            response.status,
                            label,
                        )
                    break
                data = await response.json()

            logs.extend(data.get("logs") or [])
            token = data.get("nextPageToken")
            if not token:
                break

        return _past_bans_from_logs(logs, label, time.time())

    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        logger.warning(
            "Could not load ban history for %s (%s game)",
            user_id,
            label,
            exc_info=True,
        )
    except Exception:
        logger.exception("Unexpected error while reading ban history for %s", user_id)
    return []


async def _get_ban_history(
    session: aiohttp.ClientSession,
    *,
    api_key: str,
    universes: list[tuple[str, str]],
    user_id: int,
) -> list[PastBan]:
    groups = await asyncio.gather(
        *(
            _get_past_bans(
                session,
                api_key=api_key,
                universe_id=universe_id,
                label=label,
                user_id=user_id,
            )
            for label, universe_id in universes
        )
    )
    return _merge_past_bans(list(groups))


async def _apply_ban(
    session: aiohttp.ClientSession,
    *,
    api_key: str,
    universe_id: str,
    label: str,
    user_id: int,
    reason: str,
    seconds: int | None,
    staff_id: int,
) -> None:
    tag = f" [staff:{staff_id}]"
    restriction: dict[str, Any] = {
        "active": True,
        "privateReason": reason[: MAX_PRIVATE_REASON - len(tag)] + tag,
        "displayReason": reason[:MAX_DISPLAY_REASON],
        "excludeAltAccounts": False,
    }
    if seconds is not None:
        restriction["duration"] = f"{seconds}s"

    async with session.patch(
        OPEN_CLOUD_RESTRICTION_URL.format(universe_id=universe_id, user_id=user_id),
        headers={"x-api-key": api_key, "Content-Type": "application/json"},
        json={"gameJoinRestriction": restriction},
    ) as response:
        if response.status == 200:
            return
        await _raise_api_error(response, label)


def _valid_username(name: str) -> bool:
    return MIN_USERNAME_LENGTH <= len(name) <= MAX_USERNAME_LENGTH and bool(
        _USERNAME_RE.fullmatch(name)
    )


def _credentials() -> tuple[str, list[tuple[str, str]]] | None:
    """(api key, [(label, universe id), ...]) for every configured game, or None."""
    api_key = os.getenv("BAN_API_KEY", "").strip()
    universes = [
        (label, value)
        for label, env_name in UNIVERSE_ENVS
        if (value := os.getenv(env_name, "").strip()).isdigit()
    ]
    if not api_key or not universes:
        return None
    return api_key, universes


async def _send_ban_log(
    interaction: discord.Interaction,
    view_factory: Callable[[], discord.ui.LayoutView],
    *,
    force: bool = False,
) -> bool:
    """Post a fresh Components V2 copy and report whether it is in the log channel."""
    if not BAN_LOGGING_CHANNEL_ID:
        return False
    if interaction.channel_id == BAN_LOGGING_CHANNEL_ID and not force:
        return True

    client = interaction.client
    channel = client.get_channel(BAN_LOGGING_CHANNEL_ID)
    if channel is None:
        try:
            channel = await client.fetch_channel(BAN_LOGGING_CHANNEL_ID)
        except discord.HTTPException:
            logger.warning("Could not find the ban logging channel %s", BAN_LOGGING_CHANNEL_ID)
            return False

    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        logger.warning("Ban logging channel %s isn't a text channel or thread", BAN_LOGGING_CHANNEL_ID)
        return False

    try:
        await channel.send(
            view=view_factory(),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return True
    except discord.HTTPException:
        logger.warning("Could not send to the ban logging channel", exc_info=True)
        return False


def _component_text(value: Any) -> str:
    if isinstance(value, dict):
        pieces = [str(value["content"])] if isinstance(value.get("content"), str) else []
        pieces.extend(_component_text(child) for child in value.values())
        return "\n".join(piece for piece in pieces if piece)
    if isinstance(value, (list, tuple)):
        return "\n".join(_component_text(child) for child in value)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return _component_text(to_dict())
        except (TypeError, ValueError):
            return ""
    return ""


def _moderation_log_text(message: discord.Message) -> str:
    pieces = [str(getattr(message, "content", "") or "")]
    pieces.append(_component_text(message.components))
    for embed in getattr(message, "embeds", ()):
        pieces.extend(
            (
                str(embed.title or ""),
                str(embed.description or ""),
                *(f"{field.name}\n{field.value}" for field in embed.fields),
            )
        )
    return "\n".join(piece for piece in pieces if piece)


async def _resolve_unban_staff_from_discord(
    client: discord.Client,
    roblox_id: int,
    records: list[PastBan],
) -> list[PastBan]:
    """Use the bot's moderation log when Roblox omits unban privateReason."""
    unresolved = [
        (index, record)
        for index, record in enumerate(records)
        if record.kind == "unban" and record.staff_id is None
    ]
    if not unresolved or not BAN_LOGGING_CHANNEL_ID:
        return records

    channel = client.get_channel(BAN_LOGGING_CHANNEL_ID)
    if channel is None:
        try:
            channel = await client.fetch_channel(BAN_LOGGING_CHANNEL_ID)
        except discord.HTTPException:
            logger.warning(
                "Could not read the moderation log channel %s for unban attribution",
                BAN_LOGGING_CHANNEL_ID,
                exc_info=True,
            )
            return records
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        logger.warning(
            "Moderation log channel %s cannot be searched for unban attribution",
            BAN_LOGGING_CHANNEL_ID,
        )
        return records

    windows: list[dict[str, Any]] = []
    for index, record in sorted(unresolved, key=lambda item: item[1].start_ts):
        start = record.start_ts - UNBAN_LOG_LOOKUP_WINDOW
        end = record.start_ts + UNBAN_LOG_LOOKUP_WINDOW
        if windows and start <= windows[-1]["end"]:
            windows[-1]["end"] = max(windows[-1]["end"], end)
            windows[-1]["records"].append((index, record))
        else:
            windows.append({"start": start, "end": end, "records": [(index, record)]})

    assignments: dict[int, tuple[int, int]] = {}
    bot_user_id = getattr(getattr(client, "user", None), "id", None)
    for window in windows:
        try:
            async for message in channel.history(
                after=datetime.fromtimestamp(window["start"], tz=timezone.utc),
                before=datetime.fromtimestamp(window["end"], tz=timezone.utc),
                limit=UNBAN_LOG_LOOKUP_LIMIT,
                oldest_first=True,
            ):
                if bot_user_id and getattr(message.author, "id", None) != bot_user_id:
                    continue
                text = _moderation_log_text(message)
                if "Player Unbanned" not in text:
                    continue
                user_match = _UNBAN_LOG_USER_RE.search(text)
                actor_match = _UNBAN_LOG_ACTOR_RE.search(text)
                if (
                    user_match is None
                    or int(user_match.group(1)) != roblox_id
                    or actor_match is None
                ):
                    continue

                issued_match = _UNBAN_LOG_TIME_RE.search(text)
                logged_at = (
                    int(issued_match.group(1))
                    if issued_match is not None
                    else int(message.created_at.timestamp())
                )
                candidates = [
                    (index, abs(record.start_ts - logged_at))
                    for index, record in window["records"]
                    if abs(record.start_ts - logged_at) <= UNBAN_LOG_MATCH_WINDOW
                ]
                if not candidates:
                    continue
                index, distance = min(candidates, key=lambda item: item[1])
                previous = assignments.get(index)
                if previous is None or distance < previous[0]:
                    assignments[index] = (distance, int(actor_match.group(1)))
        except discord.HTTPException:
            logger.warning(
                "Could not search the moderation log around unban records for %s",
                roblox_id,
                exc_info=True,
            )

    if not assignments:
        return records

    resolved = list(records)
    for index, (_, staff_id) in assignments.items():
        resolved[index] = resolved[index]._replace(staff_id=staff_id, staff_label=None)
    return resolved


async def _fail(interaction: discord.Interaction, message: str) -> None:
    """Remove the deferred response and send the error privately."""
    try:
        await interaction.delete_original_response()
    except discord.HTTPException:
        pass
    await interaction.followup.send(message, ephemeral=True)


async def _reject(interaction: discord.Interaction, message: str) -> None:
    await interaction.response.send_message(message, ephemeral=True)


async def _lookup_and_run(
    interaction: discord.Interaction,
    name: str,
    work: Callable[[aiohttp.ClientSession, str, int], Awaitable[Any]],
    *,
    warn_text: str,
    unexpected_text: str,
    generic_message: str,
) -> tuple[str, int, Any] | None:
    """Look the Roblox user up and turn failures into private error messages."""
    try:
        session = _get_session()
        user = await _lookup_user(session, name)
        if user is None:
            await _fail(
                interaction,
                f"I couldn't find a Roblox user named `{name}`. Check the spelling and try again.",
            )
            return None

        roblox_name = str(user.get("name") or name)
        roblox_id = int(user["id"])
        return roblox_name, roblox_id, await work(session, roblox_name, roblox_id)

    except BanError as exc:
        await _fail(interaction, str(exc))
    except (aiohttp.ClientError, asyncio.TimeoutError):
        logger.warning("%s for %s", warn_text, name, exc_info=True)
        await _fail(interaction, "Couldn't reach Roblox. Please try again later.")
    except Exception:
        logger.exception("Unexpected error during %s of %s", unexpected_text, name)
        await _fail(interaction, generic_message)

    return None


def build_game_ban_commands(
    *,
    manager: Any,
    owner_id: int,
) -> tuple[app_commands.Command, app_commands.Command]:

    def may_use(
        user: discord.User | discord.Member,
        role_ids: tuple[int, ...],
    ) -> bool:
        if getattr(user, "id", None) == owner_id:
            return True
        return isinstance(user, discord.Member) and any(
            user.get_role(role_id) is not None for role_id in role_ids
        )

    @app_commands.command(
        name="remote_ban",
        description="Ban a user from the game using discord",
    )
    @app_commands.describe(
        roblox_username="The Roblox username to ban",
        reason="Why they are being banned",
        duration="inf for permanent, or a time like 30m, 12h, 7d, 2w, 1d12h",
    )
    @app_commands.guild_only()
    async def remote_ban(
        interaction: discord.Interaction,
        roblox_username: str,
        reason: str,
        duration: str,
    ) -> None:
        if not may_use(interaction.user, REMOTE_BAN_ROLE_IDS):
            await _reject(interaction, _NO_PERMISSION)
            return

        name = roblox_username.strip()
        reason = reason.strip()

        if not _valid_username(name):
            await _reject(interaction, _BAD_USERNAME)
            return
        if not reason:
            await _reject(interaction, "The reason can't be blank.")
            return

        try:
            duration_label, seconds = parse_duration(duration)
        except BanError as exc:
            await _reject(interaction, str(exc))
            return

        credentials = _credentials()
        if credentials is None:
            await _reject(interaction, NOT_CONFIGURED_MESSAGE)
            return
        api_key, universes = credentials

        await interaction.response.defer()

        async def work(
            session: aiohttp.ClientSession,
            roblox_name: str,
            roblox_id: int,
        ):
            existing = await _get_restrictions(
                session,
                api_key=api_key,
                universes=universes,
                user_id=roblox_id,
            )
            to_ban = [
                pair
                for pair, found in zip(universes, existing)
                if found is None
            ]
            if not to_ban:
                raise BanError(
                    f"Player `{roblox_name}` is already banned. Use /fetch_ban to view more info."
                )

            outcomes = await asyncio.gather(
                *(
                    _apply_ban(
                        session,
                        api_key=api_key,
                        universe_id=universe_id,
                        label=label,
                        user_id=roblox_id,
                        reason=reason,
                        seconds=seconds,
                        staff_id=interaction.user.id,
                    )
                    for label, universe_id in to_ban
                ),
                return_exceptions=True,
            )

            banned_locations: list[str] = []
            failures: list[str] = []

            for (label, _), outcome in zip(to_ban, outcomes):
                if isinstance(outcome, BanError):
                    logger.warning(
                        "Ban failed in the %s game for %s: %s",
                        label,
                        roblox_id,
                        outcome,
                    )
                    failures.append(str(outcome))
                elif isinstance(outcome, BaseException):
                    raise outcome
                else:
                    banned_locations.append(label)

            if not banned_locations:
                raise BanError(failures[0])

            return (
                banned_locations,
                failures,
                await _fetch_headshot_file(session, roblox_id),
            )

        outcome = await _lookup_and_run(
            interaction,
            name,
            work,
            warn_text="Remote ban request failed",
            unexpected_text="remote ban",
            generic_message="Something went wrong while banning that user.",
        )
        if outcome is None:
            return

        roblox_name, roblox_id, (banned_locations, failures, avatar_file) = outcome

        now = int(time.time())
        expires_ts = None if seconds is None else now + seconds

        def make_ban_view(
            *,
            show_log_notice: bool,
            include_avatar: bool,
            is_log_message: bool = False,
        ) -> discord.ui.LayoutView:
            return build_ban_view(
                roblox_name=roblox_name,
                roblox_id=roblox_id,
                duration_label=duration_label,
                seconds=seconds,
                expires_ts=expires_ts,
                reason=reason,
                show_log_notice=show_log_notice,
                is_log_message=is_log_message,
                issued_by=interaction.user.mention,
                issued_at=now,
                avatar_file=avatar_file if include_avatar else None,
                locations=banned_locations,
            )

        logged = await _send_ban_log(
            interaction,
            lambda: make_ban_view(
                show_log_notice=True,
                include_avatar=False,
                is_log_message=True,
            ),
        )

        await interaction.followup.send(
            view=make_ban_view(show_log_notice=logged, include_avatar=True),
            files=[avatar_file] if avatar_file is not None else [],
            allowed_mentions=discord.AllowedMentions.none(),
        )

        if failures:
            await interaction.followup.send(
                "The ban was applied, but not in every game:\n" + "\n".join(failures),
                ephemeral=True,
            )

    @app_commands.command(
        name="fetch_ban",
        description="Check whether a user is banned from the game",
    )
    @app_commands.describe(roblox_username="The Roblox username to look up")
    @app_commands.guild_only()
    async def fetch_ban(
        interaction: discord.Interaction,
        roblox_username: str,
    ) -> None:
        if not may_use(interaction.user, FETCH_BAN_ROLE_IDS):
            await _reject(interaction, _NO_PERMISSION)
            return

        name = roblox_username.strip()

        if not _valid_username(name):
            await _reject(interaction, _BAD_USERNAME)
            return

        credentials = _credentials()
        if credentials is None:
            await _reject(interaction, NOT_CONFIGURED_MESSAGE)
            return
        api_key, universes = credentials

        # FIX: Defer the initial interaction privately.
        await interaction.response.defer(ephemeral=True)

        async def work(
            session: aiohttp.ClientSession,
            roblox_name: str,
            roblox_id: int,
        ):
            return await asyncio.gather(
                _get_restrictions(
                    session,
                    api_key=api_key,
                    universes=universes,
                    user_id=roblox_id,
                ),
                _get_ban_history(
                    session,
                    api_key=api_key,
                    universes=universes,
                    user_id=roblox_id,
                ),
            )

        outcome = await _lookup_and_run(
            interaction,
            name,
            work,
            warn_text="Ban lookup failed",
            unexpected_text="ban lookup",
            generic_message="Something went wrong while looking up that user.",
        )
        if outcome is None:
            return

        roblox_name, roblox_id, (restrictions, past_bans) = outcome
        past_bans = await _resolve_unban_staff_from_discord(
            interaction.client,
            roblox_id,
            past_bans,
        )
        banned_in = [
            (label, restriction)
            for (label, _), restriction in zip(universes, restrictions)
            if restriction is not None
        ]

        view = build_status_view(
            roblox_name=roblox_name,
            roblox_id=roblox_id,
            restriction=banned_in[0][1] if banned_in else None,
            locations=[label for label, _ in banned_in],
            past_bans=past_bans,
            may_view=lambda member: may_use(member, FETCH_BAN_ROLE_IDS),
        )

        sent = await interaction.followup.send(
            view=view,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

        if isinstance(view, HistoryLayoutView):
            view.message = sent

    return remote_ban, fetch_ban
