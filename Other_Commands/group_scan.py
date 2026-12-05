from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any, NamedTuple

import aiohttp
import discord
import sqlcipher3
from discord import app_commands

from secure_storage import (
    EncryptedTextFileTooLarge,
    ensure_encrypted_text_file,
    read_encrypted_text_file,
)
from settings import CONFIG, is_main_staff_or_owner

logger = logging.getLogger("discord-log-bot.group_scan")

_ROBLOX_GROUP = CONFIG["roblox_group"]
_ROBLOX_API = CONFIG["roblox_api"]
_RANK_REQUESTS = CONFIG["rank_requests"]
_DERANK = CONFIG["derank_check"]
_COLOURS = CONFIG["colours"]

GROUP_ID = int(_ROBLOX_GROUP["group_id"])
GROUP_ROLE: str | int | list[str | int] = _ROBLOX_GROUP["group_role"]


def get_group_rank_settings() -> tuple[int, int, int, int, str, str, str]:
    return (
        int(BOOSTER_ID),
        int(BOOSTER_BUTTON_THREAD),
        int(BOOSTER_RANK),
        int(ROLESHIFT_CHANNEL),
        str(GROUP_NAME),
        str(ROLESHIFT_FROM),
        str(ROLESHIFT_TO),
    )


def apply_group_rank_settings(
    booster_role_id: int,
    username_channel_id: int,
    booster_rank_channel_id: int,
    roleshift_channel_id: int,
    group_name: str,
    roleshift_from: str,
    roleshift_to: str,
) -> None:
    global BOOSTER_ID, BOOSTER_BUTTON_THREAD, BOOSTER_RANK, ROLESHIFT_CHANNEL
    global GROUP_NAME, ROLESHIFT_FROM, ROLESHIFT_TO

    ids = (
        booster_role_id,
        username_channel_id,
        booster_rank_channel_id,
        roleshift_channel_id,
    )
    if any(int(value) < 0 for value in ids):
        raise ValueError("Booster group-rank role and channel IDs cannot be negative.")

    labels = (group_name.strip(), roleshift_from.strip(), roleshift_to.strip())
    if any(not value for value in labels):
        raise ValueError("Group name and roleshift labels cannot be blank.")

    BOOSTER_ID = int(booster_role_id)
    BOOSTER_BUTTON_THREAD = int(username_channel_id)
    BOOSTER_RANK = int(booster_rank_channel_id)
    ROLESHIFT_CHANNEL = int(roleshift_channel_id)
    GROUP_NAME, ROLESHIFT_FROM, ROLESHIFT_TO = labels


_RANK_DEFAULTS = CONFIG["booster_group_rank"]
apply_group_rank_settings(
    int(_RANK_DEFAULTS["booster_role_id"]),
    int(_RANK_DEFAULTS["username_channel_id"]),
    int(_RANK_DEFAULTS["booster_rank_channel_id"]),
    int(_RANK_DEFAULTS["roleshift_channel_id"]),
    str(_RANK_DEFAULTS["group_name"]),
    str(_RANK_DEFAULTS["roleshift_from"]),
    str(_RANK_DEFAULTS["roleshift_to"]),
)

MIN_USERNAME_LENGTH = int(_RANK_REQUESTS["min_username_length"])
MAX_USERNAME_LENGTH = int(_RANK_REQUESTS["max_username_length"])
MAX_FILE_BYTES = int(_RANK_REQUESTS["max_file_bytes"])
LEGACY_USERS_FILE = str(_RANK_REQUESTS["legacy_users_file"]).strip()
SUBMIT_COOLDOWN = float(_RANK_REQUESTS["submit_cooldown_seconds"])

ROBLOX_PAGE_SIZE = int(_ROBLOX_API["page_size"])
ROBLOX_MAX_PAGES = int(_ROBLOX_API["max_pages"])
ROBLOX_MAX_RETRIES = int(_ROBLOX_API["max_retries"])

BOOSTER_CACHE_TTL = float(_DERANK["booster_cache_ttl_seconds"])
BOOSTER_CACHE_MIN_REFRESH = float(_DERANK["booster_cache_min_refresh_seconds"])
WINDOW_TTL = float(_DERANK["window_ttl_seconds"])
WINDOW_MAX = int(_DERANK["window_max"])
WATCH_INTERVAL = float(_DERANK["watch_interval_seconds"])
WATCH_DURATION = float(_DERANK["watch_duration_seconds"])
RANKED_HISTORY_LIMIT = int(_DERANK["ranked_history_limit"])
LIST_FIELD_LIMIT = int(_DERANK["list_field_limit"])
MAX_LIST_FIELDS = int(_DERANK["max_list_fields"])

ROBLOX_GROUPS_API = str(_ROBLOX_API["groups_url"])
ROBLOX_USERS_API = str(_ROBLOX_API["users_url"])
ROBLOX_THUMBNAILS_API = str(_ROBLOX_API["thumbnails_url"])

DEFAULT_EMBED_COLOUR = discord.Colour(int(_COLOURS["fallback_embed"]))
ACCEPTED_COLOUR = discord.Colour(int(_COLOURS["accepted"]))
DENIED_COLOUR = discord.Colour(int(_COLOURS["denied"]))
DERANKED_COLOUR = DENIED_COLOUR

PROMPT_TITLE = "Booster Rank Request"
REQUEST_BUTTON_ID = "booster:request"
RANK_BUTTON_ID = "booster:rank"
DERANK_BUTTON_ID = "booster:derank"

NOTIFY_CHANNEL = int(_DERANK["notification_channel_id"])
NOTIFIED_MAX = 500
SUBMIT_TIMES_MAX = 500

STATUS_ACCEPTED = "**Status:** Accepted"
STATUS_PENDING = "**Status:** Pending derank"
STATUS_DERANKED = "**Status:** Deranked"
STATUS_WAITING = "**Status:** Waiting for derank"
STATUS_NOT_RANKED = "**Status:** Not ranked"

_ID_RE = re.compile(r"<@!?(\d{17,20})>|(?<![\d&#:])(\d{17,20})(?!\d)")
_TOKEN_RE = re.compile(r"<(?:@&\d+|#\d+|a?:\w+:\d+|t:\d+(?::[a-zA-Z])?)>")
_URL_RE = re.compile(r"https?://\S+")
_DISPLAY_LABEL_RE = re.compile(r"^\W*(?:display\s*name|display|nick\s*name|nick)\b", re.I)
_USER_LABEL_RE = re.compile(
    r"^\W*(?:my\s+)?"
    r"(?:(?:roblox\s*|rbx\s*)?(?:user\s*name|user|name|ign|account|profile)|roblox|rbx)"
    r"\s*(?:[:=\-\u2013\u2014]|\bis\b)\s*(?P<value>\S.*)$",
    re.I,
)
_TRAILING_BRACKET_RE = re.compile(r"\s*[(\[{].*$")
_TRIM_CHARS = " \t\r\n*`~|\"'\u201c\u201d\u2018\u2019<>.,!?:;_-@/\\"
_USERNAME_RE = re.compile(r"[A-Za-z0-9]+(?:_+[A-Za-z0-9]+)*")
_SUBMIT_RE = re.compile(r"[A-Za-z0-9_]+")
_TIME_ONLY_RE = re.compile(r"^\[?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp][Mm])?\]?$")


def clean_candidate(value: str) -> str | None:
    value = _TRAILING_BRACKET_RE.sub("", value).strip(_TRIM_CHARS)
    if not MIN_USERNAME_LENGTH <= len(value) <= MAX_USERNAME_LENGTH:
        return None
    return value if _USERNAME_RE.fullmatch(value) else None


def extract_from_line(line: str) -> str | None:
    line = _URL_RE.sub(" ", _TOKEN_RE.sub(" ", line)).strip()
    if not line or _DISPLAY_LABEL_RE.match(line):
        return None
    labelled = _USER_LABEL_RE.match(line)
    if labelled:
        return clean_candidate(labelled.group("value"))
    return clean_candidate(line)


def scan_text(text: str, wanted: set[str]) -> dict[str, set[int | None]]:
    found: dict[str, set[int | None]] = {}
    current_id: int | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _ID_RE.search(line)
        if match:
            current_id = int(match.group(1) or match.group(2))
            line = _ID_RE.sub(" ", line).strip()
            if not line:
                continue
        if _TIME_ONLY_RE.match(line):
            continue
        candidate = extract_from_line(line)
        if candidate is None:
            continue
        key = candidate.lower()
        if key in wanted:
            found.setdefault(key, set()).add(current_id)
    return found


class RobloxError(Exception):
    pass


async def _roblox_request(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json: Any = None,
) -> dict[str, Any]:
    for attempt in range(ROBLOX_MAX_RETRIES + 1):
        delay = 0.0
        async with session.request(method, url, params=params, json=json) as response:
            status = response.status
            if status == 200:
                try:
                    return await response.json()
                except (aiohttp.ContentTypeError, ValueError):
                    raise RobloxError("Roblox returned an unreadable response.")
            if status == 404:
                raise RobloxError("Roblox group, role or user not found.")
            if status == 429 or status >= 500:
                if attempt == ROBLOX_MAX_RETRIES:
                    raise RobloxError(
                        f"Roblox kept rate limiting or failing (HTTP {status}). Try again later."
                    )
                try:
                    delay = float(response.headers.get("Retry-After", ""))
                except ValueError:
                    delay = float(2**attempt)
                delay = min(max(delay, 1.0), 30.0)
            else:
                raise RobloxError(f"Roblox API returned HTTP {status}.")
        await asyncio.sleep(delay)
    raise RobloxError("Roblox request failed.")


def _new_session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=float(_ROBLOX_API["request_timeout_seconds"]))
    )


def wanted_roles() -> set[str]:
    raw = GROUP_ROLE if isinstance(GROUP_ROLE, (list, tuple, set)) else [GROUP_ROLE]
    return {str(item).strip().lower() for item in raw if str(item).strip()}


def role_matches(role: dict[str, Any]) -> bool:
    wanted = wanted_roles()
    return (
        str(role.get("name", "")).strip().lower() in wanted or str(role.get("id")) in wanted
    )


async def fetch_role_users(
    session: aiohttp.ClientSession,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = await _roblox_request(session, "GET", f"{ROBLOX_GROUPS_API}/v1/groups/{GROUP_ID}/roles")
    all_roles = data.get("roles", [])
    roles = [r for r in all_roles if role_matches(r)]
    if not roles:
        available = ", ".join(str(r.get("name")) for r in all_roles) or "none"
        raise RobloxError(
            f"None of the configured roles were found in that group. Available roles: {available}"
        )

    users: dict[int, dict[str, Any]] = {}
    for role in roles:
        cursor: str | None = None
        for _ in range(ROBLOX_MAX_PAGES):
            params: dict[str, Any] = {"limit": ROBLOX_PAGE_SIZE, "sortOrder": "Asc"}
            if cursor:
                params["cursor"] = cursor
            page = await _roblox_request(
                session,
                "GET",
                f"{ROBLOX_GROUPS_API}/v1/groups/{GROUP_ID}/roles/{role['id']}/users",
                params=params,
            )
            for entry in page.get("data", []):
                users[int(entry.get("userId", 0))] = entry
            cursor = page.get("nextPageCursor")
            if not cursor:
                break
            await asyncio.sleep(0.25)
        else:
            raise RobloxError(
                "The booster role has more members than the configured page limit, "
                "so the list was not trusted."
            )
    return roles, list(users.values())


async def lookup_user(session: aiohttp.ClientSession, username: str) -> dict[str, Any] | None:
    data = await _roblox_request(
        session,
        "POST",
        f"{ROBLOX_USERS_API}/v1/usernames/users",
        json={"usernames": [username], "excludeBannedUsers": True},
    )
    users = data.get("data", [])
    return users[0] if users else None


async def fetch_headshot(session: aiohttp.ClientSession, user_id: int) -> str | None:
    try:
        data = await _roblox_request(
            session,
            "GET",
            f"{ROBLOX_THUMBNAILS_API}/v1/users/avatar-headshot",
            params={"userIds": user_id, "size": "150x150", "format": "Png", "isCircular": "false"},
        )
    except (RobloxError, aiohttp.ClientError, asyncio.TimeoutError):
        return None
    entries = data.get("data", [])
    if entries and entries[0].get("state") == "Completed":
        return entries[0].get("imageUrl")
    return None


_booster_cache: dict[str, Any] = {"ids": frozenset(), "names": {}, "at": float("-inf")}
_booster_lock = asyncio.Lock()


def store_booster_cache(users: list[dict[str, Any]]) -> None:
    _booster_cache["ids"] = frozenset(int(u.get("userId", 0)) for u in users)
    _booster_cache["names"] = {
        int(u.get("userId", 0)): str(u.get("name") or u.get("username") or "") for u in users
    }
    _booster_cache["at"] = time.monotonic()


async def group_status(
    session: aiohttp.ClientSession, user_id: int
) -> tuple[str, list[str]]:
    if (
        user_id in _booster_cache["ids"]
        and time.monotonic() - _booster_cache["at"] < BOOSTER_CACHE_TTL
    ):
        return "ranked", []

    data = await _roblox_request(
        session,
        "GET",
        f"{ROBLOX_GROUPS_API}/v2/users/{user_id}/groups/roles",
        params={"includeLocked": "true"},
    )
    in_group = False
    found_names: list[str] = []
    for entry in data.get("data", []):
        group = entry.get("group") or {}
        if int(group.get("id", 0)) != GROUP_ID:
            continue
        in_group = True
        held = entry.get("roles")
        held = list(held) if isinstance(held, list) else []
        if isinstance(entry.get("role"), dict):
            held.append(entry["role"])
        for role in held:
            if isinstance(role, dict):
                found_names.append(f"{role.get('name')} ({role.get('id')})")
                if role_matches(role):
                    return "ranked", found_names
    if not in_group:
        return "none", found_names

    async with _booster_lock:
        if time.monotonic() - _booster_cache["at"] >= BOOSTER_CACHE_MIN_REFRESH:
            _, users = await fetch_role_users(session)
            store_booster_cache(users)
        is_booster = user_id in _booster_cache["ids"]
    if is_booster:
        return "ranked", found_names
    logger.info("User %s is in group %s, primary roles: %s", user_id, GROUP_ID, found_names)
    return "member", found_names


def configured_colour(manager: Any) -> discord.Colour:
    colour = getattr(manager, "embed_colour", None)
    return colour if isinstance(colour, discord.Colour) else DEFAULT_EMBED_COLOUR


ROLESHIFT_BUTTON_ID = "booster:roleshift"
ROLESHIFT_CONFIRM_ID = "booster:roleshift:confirm"
ROLESHIFT_CANCEL_ID = "booster:roleshift:cancel"
_CONFIRM_COUNT_RE = re.compile(r"\((\d+)\) deranked members")
_RANK_ID_RE = re.compile(rf"{RANK_BUTTON_ID}:(\d+):([A-Za-z0-9_]+)")
_registered_fetch_clients: set[int] = set()


class Tracked(NamedTuple):
    message_id: int
    state: str
    name: str


class PendingRankRequest(NamedTuple):
    message_id: int
    ref: str
    name: str


class Candidate(NamedTuple):
    discord_id: int
    roblox_id: int
    name: str
    message_id: int | None


class DerankScan(NamedTuple):
    tracked: int
    still_boosting: int
    cleared: int
    to_derank: list[Candidate]
    manual: list[tuple[str, int]]
    from_requests: int
    from_file: int
    notes: list[str]


class Window:
    __slots__ = ("at", "guild_id", "items", "embed")

    def __init__(self, guild_id: int, items: list[Candidate], embed: discord.Embed) -> None:
        self.at = time.monotonic()
        self.guild_id = guild_id
        self.items = items
        self.embed = embed


def pack_lines(lines: list[str], limit: int, max_fields: int) -> tuple[list[str], int]:
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    shown = 0
    for line in lines:
        add = len(line) + 1
        if current and size + add > limit:
            chunks.append("\n".join(current))
            current, size = [], 0
            if len(chunks) >= max_fields:
                break
        current.append(line)
        size += add
        shown += 1
    if current and len(chunks) < max_fields:
        chunks.append("\n".join(current))
    return chunks, shown


def pack_roleshift_groups(
    entries: list[tuple[int, str]], staff_id: int, limit: int = 2000
) -> list[tuple[str, int]]:
    if not entries:
        return []
    attribution = f"- {ROLESHIFT_FROM} -> {ROLESHIFT_TO} · Deranked by <@{staff_id}>"
    if len(entries) == 1:
        discord_id, roblox_name = entries[0]
        return [
            (
                f"- {GROUP_NAME} Roblox group\n"
                f"- <@{discord_id}>\n"
                f"- {roblox_name}\n"
                f"{attribution}",
                1,
            )
        ]

    header = f"- {GROUP_NAME} Roblox group\n\n"
    suffix = f"\n\n{attribution}"
    chunks: list[tuple[str, int]] = []
    current: list[str] = []
    for index, (discord_id, roblox_name) in enumerate(entries):
        line = f"<@{discord_id}> · {roblox_name}"
        if index < len(entries) - 1:
            line += ","
        candidate = header + "\n".join([*current, line]) + suffix
        if current and len(candidate) > limit:
            chunks.append((header + "\n".join(current) + suffix, len(current)))
            current = []
        current.append(line)
    if current:
        chunks.append((header + "\n".join(current) + suffix, len(current)))
    return chunks


def pack_roleshift_messages(
    entries: list[tuple[int, str]], staff_id: int, limit: int = 2000
) -> list[str]:
    return [content for content, _ in pack_roleshift_groups(entries, staff_id, limit)]


async def resolve_usernames(
    session: aiohttp.ClientSession, names: list[str]
) -> dict[str, tuple[int, str]]:
    found: dict[str, tuple[int, str]] = {}
    for start in range(0, len(names), 100):
        data = await _roblox_request(
            session,
            "POST",
            f"{ROBLOX_USERS_API}/v1/usernames/users",
            json={"usernames": names[start : start + 100], "excludeBannedUsers": False},
        )
        for user in data.get("data", []):
            found[str(user.get("requestedUsername", "")).lower()] = (
                int(user["id"]),
                str(user.get("name")),
            )
    return found


def _request_state(text: str) -> str | None:
    if STATUS_ACCEPTED in text or STATUS_PENDING in text:
        return "accepted"
    if STATUS_DERANKED in text:
        return "deranked"
    return None


def _embed_text(embed: discord.Embed) -> str:
    return (embed.description or "") + "".join(f.value or "" for f in embed.fields)


async def ensure_members_loaded(guild: discord.Guild) -> None:
    if not guild.chunked:
        try:
            await guild.chunk()
        except discord.HTTPException:
            logger.warning("Could not load the member list for guild %s", guild.id, exc_info=True)


def _is_boosting(guild: discord.Guild, discord_id: int) -> bool:
    member = guild.get_member(discord_id)
    return member is not None and member.get_role(BOOSTER_ID) is not None


async def read_ranked_requests(
    channel: discord.TextChannel,
    bot_id: int,
) -> tuple[dict[tuple[int, int], Tracked], dict[tuple[int, str], Tracked], bool]:
    ranked: dict[tuple[int, int], Tracked] = {}
    legacy: dict[tuple[int, str], Tracked] = {}
    scanned = 0
    async for message in channel.history(limit=RANKED_HISTORY_LIMIT):
        scanned += 1
        if message.author.id != bot_id or not message.embeds:
            continue
        embed = message.embeds[0]
        state = _request_state(_embed_text(embed))
        if state is None:
            continue
        for row in message.components:
            for component in getattr(row, "children", ()):
                match = _RANK_ID_RE.fullmatch(getattr(component, "custom_id", "") or "")
                if not match:
                    continue
                discord_id, ref = int(match.group(1)), match.group(2)
                tracked = Tracked(message.id, state, embed_roblox_name(embed) or ref)
                if ref.isdigit():
                    ranked.setdefault((discord_id, int(ref)), tracked)
                else:
                    legacy.setdefault((discord_id, ref), tracked)
    return ranked, legacy, scanned >= RANKED_HISTORY_LIMIT


_pending_requests_by_id: dict[int, PendingRankRequest] = {}
_pending_request_ids_by_roblox_id: dict[int, set[int]] = {}
_pending_request_ids_by_name: dict[str, set[int]] = {}
_pending_request_cache_channel_id = 0
_pending_request_cache_bot_id = 0
_pending_request_cache_loaded = False
_pending_request_cache_lock = asyncio.Lock()


def _pending_request_from_message(
    message: discord.Message,
    bot_id: int,
) -> PendingRankRequest | None:
    if message.author.id != bot_id or not message.embeds:
        return None
    embed = message.embeds[0]
    if STATUS_NOT_RANKED not in _embed_text(embed):
        return None

    for row in message.components:
        for component in getattr(row, "children", ()):
            match = _RANK_ID_RE.fullmatch(
                getattr(component, "custom_id", "") or ""
            )
            if match:
                ref = match.group(2)
                return PendingRankRequest(
                    message.id,
                    ref,
                    embed_roblox_name(embed) or ref,
                )
    return None


def _discard_pending_request(message_id: int) -> None:
    pending = _pending_requests_by_id.pop(int(message_id), None)
    if pending is None:
        return
    if pending.ref.isdigit():
        message_ids = _pending_request_ids_by_roblox_id.get(int(pending.ref))
        if message_ids is not None:
            message_ids.discard(pending.message_id)
            if not message_ids:
                _pending_request_ids_by_roblox_id.pop(int(pending.ref), None)
    for key in {pending.ref.lower(), pending.name.lower()}:
        message_ids = _pending_request_ids_by_name.get(key)
        if message_ids is not None:
            message_ids.discard(pending.message_id)
            if not message_ids:
                _pending_request_ids_by_name.pop(key, None)


def _remember_pending_request(pending: PendingRankRequest) -> None:
    _discard_pending_request(pending.message_id)
    while len(_pending_requests_by_id) >= RANKED_HISTORY_LIMIT:
        oldest_id = min(_pending_requests_by_id)
        _discard_pending_request(oldest_id)
    _pending_requests_by_id[pending.message_id] = pending
    if pending.ref.isdigit():
        _pending_request_ids_by_roblox_id.setdefault(
            int(pending.ref), set()
        ).add(pending.message_id)
    for key in {pending.ref.lower(), pending.name.lower()}:
        _pending_request_ids_by_name.setdefault(key, set()).add(pending.message_id)


async def _ensure_pending_request_cache(
    channel: discord.TextChannel,
    bot_id: int,
) -> None:
    global _pending_request_cache_channel_id, _pending_request_cache_bot_id
    global _pending_request_cache_loaded
    if (
        _pending_request_cache_loaded
        and _pending_request_cache_channel_id == channel.id
        and _pending_request_cache_bot_id == bot_id
    ):
        return

    async with _pending_request_cache_lock:
        if (
            _pending_request_cache_loaded
            and _pending_request_cache_channel_id == channel.id
            and _pending_request_cache_bot_id == bot_id
        ):
            return

        pending_requests: list[PendingRankRequest] = []
        async for message in channel.history(limit=RANKED_HISTORY_LIMIT):
            pending = _pending_request_from_message(message, bot_id)
            if pending is not None:
                pending_requests.append(pending)

        _pending_requests_by_id.clear()
        _pending_request_ids_by_roblox_id.clear()
        _pending_request_ids_by_name.clear()
        _pending_request_cache_channel_id = channel.id
        _pending_request_cache_bot_id = bot_id
        for pending in pending_requests:
            _remember_pending_request(pending)
        _pending_request_cache_loaded = True


async def _find_cached_pending_request(
    channel: discord.TextChannel, bot_id: int, roblox_id: int | None, roblox_name: str
) -> PendingRankRequest | None:
    await _ensure_pending_request_cache(channel, bot_id)
    wanted_name = roblox_name.lower()
    candidate_ids: set[int] = set()
    if roblox_id is not None:
        candidate_ids.update(_pending_request_ids_by_roblox_id.get(roblox_id, ()))
    candidate_ids.update(_pending_request_ids_by_name.get(wanted_name, ()))

    for message_id in sorted(candidate_ids, reverse=True):
        pending = _pending_requests_by_id.get(message_id)
        if pending is None:
            continue
        if (
            (roblox_id is not None and pending.ref == str(roblox_id))
            or pending.ref.lower() == wanted_name
            or pending.name.lower() == wanted_name
        ):
            return pending
    return None


async def find_pending_request(
    channel: discord.TextChannel, bot_id: int, roblox_id: int | None, roblox_name: str
) -> discord.Message | None:
    pending = await _find_cached_pending_request(
        channel, bot_id, roblox_id, roblox_name
    )
    if pending is not None:
        try:
            message = await channel.fetch_message(pending.message_id)
        except discord.NotFound:
            _discard_pending_request(pending.message_id)
            return None
        if _pending_request_from_message(message, bot_id) is not None:
            return message
        _discard_pending_request(pending.message_id)
    return None


async def set_request_state(
    channel: discord.TextChannel, message_id: int, status: str, colour: discord.Colour
) -> bool:
    try:
        message = await channel.fetch_message(message_id)
        if not message.embeds:
            return False
        embed = message.embeds[0].copy()
        set_status(embed, status)
        embed.colour = colour
        await message.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        return True
    except discord.HTTPException:
        logger.warning("Could not update booster request message %s", message_id, exc_info=True)
        return False


class ReviewChannelUnavailable(Exception):
    pass


def read_legacy_users() -> tuple[str, str | None]:
    if not LEGACY_USERS_FILE:
        return "", None
    path = Path(LEGACY_USERS_FILE)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent.parent / path
    try:
        content = read_encrypted_text_file(path, MAX_FILE_BYTES)
        return content, None
    except FileNotFoundError:
        return "", f"{path.name} wasn't found, so only button requests were checked."
    except EncryptedTextFileTooLarge:
        return "", (
            f"{path.name} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB "
            "and was skipped."
        )
    except (OSError, RuntimeError, ValueError, sqlcipher3.Error):
        logger.warning("Could not read the users file %s", path, exc_info=True)
        return "", f"{path.name} couldn't be read."


def ensure_legacy_users_encrypted() -> None:
    if not LEGACY_USERS_FILE:
        return
    path = Path(LEGACY_USERS_FILE)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent.parent / path
    ensure_encrypted_text_file(path)


async def _ensure_booster_cache(max_age: float) -> None:
    async with _booster_lock:
        if time.monotonic() - _booster_cache["at"] >= max_age:
            async with _new_session() as session:
                _, users = await fetch_role_users(session)
            store_booster_cache(users)


async def booster_ids(max_age: float) -> frozenset[int]:
    await _ensure_booster_cache(max_age)
    return _booster_cache["ids"]


async def booster_roster(max_age: float) -> dict[int, str]:
    await _ensure_booster_cache(max_age)
    return dict(_booster_cache["names"])


async def deranked_now(
    guild: discord.Guild, items: list[Candidate], max_age: float
) -> list[Candidate]:
    ids = await booster_ids(max_age)
    await ensure_members_loaded(guild)
    return [c for c in items if c.roblox_id not in ids and not _is_boosting(guild, c.discord_id)]


REQUESTS_CACHE_TTL = 30.0
_requests_cache: dict[str, Any] = {
    "at": float("-inf"),
    "channel": 0,
    "ranked": {},
    "legacy": {},
}


async def cached_requests(
    channel: discord.TextChannel, bot_id: int
) -> tuple[dict[tuple[int, int], Tracked], dict[tuple[int, str], Tracked]]:
    if (
        _requests_cache["channel"] == channel.id
        and time.monotonic() - _requests_cache["at"] < REQUESTS_CACHE_TTL
    ):
        return _requests_cache["ranked"], _requests_cache["legacy"]
    ranked, legacy, _ = await read_ranked_requests(channel, bot_id)
    _requests_cache.update(
        {"at": time.monotonic(), "channel": channel.id, "ranked": ranked, "legacy": legacy}
    )
    return ranked, legacy


def install_member_update_hook(client: discord.Client, handler: Any) -> None:
    previous = getattr(client, "on_member_update", None)

    async def on_member_update(before: discord.Member, after: discord.Member) -> None:
        if previous is not None:
            try:
                await previous(before, after)
            except Exception:
                logger.exception("Existing on_member_update handler failed")
        try:
            await handler(before, after)
        except Exception:
            logger.exception("Booster derank notification failed")

    client.event(on_member_update)


_notified: dict[tuple[int, int], tuple[int, int]] = {}
_derank_busy: set[int] = set()
_windows: dict[int, Window] = {}
_watchers: dict[int, asyncio.Task] = {}


def store_window(message_id: int, window: Window) -> None:
    now = time.monotonic()
    for key in [k for k, w in _windows.items() if now - w.at > WINDOW_TTL]:
        del _windows[key]
    while len(_windows) >= WINDOW_MAX:
        del _windows[next(iter(_windows))]
    _windows[message_id] = window


def get_window(message_id: int) -> Window | None:
    window = _windows.get(message_id)
    if window is not None and time.monotonic() - window.at > WINDOW_TTL:
        del _windows[message_id]
        return None
    return window


def drop_from_windows(items: list[Candidate]) -> None:
    gone = {(i.discord_id, i.roblox_id) for i in items}
    for window in _windows.values():
        window.items = [c for c in window.items if (c.discord_id, c.roblox_id) not in gone]


def setup_fetch_rank(
    client: discord.Client, *, manager: Any, owner_id: int
) -> app_commands.Command:
    lock = asyncio.Lock()
    roleshift_lock = asyncio.Lock()

    def is_staff(user: discord.User | discord.Member) -> bool:
        return is_main_staff_or_owner(user, manager=manager, owner_id=owner_id)

    async def reply(interaction: discord.Interaction, message: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    def bot_id() -> int:
        return client.user.id if client.user else 0

    async def collect_derank_data(guild: discord.Guild) -> DerankScan:
        await ensure_members_loaded(guild)
        review_channel = guild.get_channel(BOOSTER_RANK) if BOOSTER_RANK else None
        legacy_text, file_note = await asyncio.to_thread(read_legacy_users)
        notes: list[str] = []

        if isinstance(review_channel, discord.TextChannel):
            ranked, legacy, truncated = await read_ranked_requests(review_channel, bot_id())
            if truncated:
                notes.append(
                    f"Only the newest {RANKED_HISTORY_LIMIT} review-channel messages were read; "
                    "older requests aren't tracked."
                )
        else:
            if not legacy_text:
                raise ReviewChannelUnavailable
            ranked, legacy = {}, {}
            notes.append(
                "The booster rank channel wasn't found, so only the users file was checked."
            )
        if file_note:
            notes.append(file_note)

        async with _new_session() as session:
            _, users = await fetch_role_users(session)
            store_booster_cache(users)
            if legacy:
                resolved = await resolve_usernames(
                    session, sorted({ref for _, ref in legacy})
                )
                for (discord_id, ref), tracked in legacy.items():
                    hit = resolved.get(ref.lower())
                    if hit:
                        ranked.setdefault(
                            (discord_id, hit[0]),
                            Tracked(tracked.message_id, tracked.state, hit[1] or tracked.name),
                        )

        booster_names = {
            int(user.get("userId", 0)): str(user.get("name") or user.get("username") or "")
            for user in users
        }
        role_lookup = {
            name.lower(): (roblox_id, name) for roblox_id, name in booster_names.items() if name
        }
        del users

        tracked_count = 0
        still_boosting = 0
        cleared = 0
        listed_roblox: set[int] = set()
        to_derank: list[Candidate] = []
        for (discord_id, roblox_id), tracked in ranked.items():
            if tracked.state == "deranked":
                continue
            if roblox_id in listed_roblox:
                continue
            tracked_count += 1
            listed_roblox.add(roblox_id)
            if _is_boosting(guild, discord_id):
                still_boosting += 1
            elif roblox_id in booster_names:
                to_derank.append(
                    Candidate(
                        discord_id,
                        roblox_id,
                        booster_names[roblox_id] or tracked.name,
                        tracked.message_id,
                    )
                )
            else:
                cleared += 1
        from_requests = tracked_count

        manual: list[tuple[str, int]] = []
        from_file = 0
        if legacy_text:
            found = scan_text(legacy_text, set(role_lookup))
            for key in sorted(found):
                roblox_id, roblox_name = role_lookup[key]
                if roblox_id in listed_roblox:
                    continue
                from_file += 1
                has_booster = False
                candidate_id: int | None = None
                for discord_id in found[key]:
                    if discord_id is None:
                        continue
                    if _is_boosting(guild, discord_id):
                        has_booster = True
                    elif candidate_id is None:
                        candidate_id = discord_id
                if has_booster:
                    still_boosting += 1
                elif candidate_id is not None:
                    to_derank.append(Candidate(candidate_id, roblox_id, roblox_name, None))
                else:
                    manual.append((roblox_name, roblox_id))
        tracked_count += from_file

        to_derank.sort(key=lambda c: c.name.lower())
        manual.sort(key=lambda row: row[0].lower())
        return DerankScan(
            tracked_count,
            still_boosting,
            cleared,
            to_derank,
            manual,
            from_requests,
            from_file,
            notes,
        )

    async def mark_deranked(guild: discord.Guild, items: list[Candidate], staff_id: int) -> int:
        # Ranked request embeds must remain completely untouched after deranking.
        return 0

    async def get_roleshift_channel(guild: discord.Guild) -> discord.abc.Messageable | None:
        if not ROLESHIFT_CHANNEL:
            return None
        channel = guild.get_channel(ROLESHIFT_CHANNEL)
        if channel is None:
            try:
                channel = await client.fetch_channel(ROLESHIFT_CHANNEL)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return None
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return None
        if channel.guild.id != guild.id:
            return None
        return channel

    notify_lock = asyncio.Lock()
    notify_warned: set[str] = set()

    async def get_notify_channel(guild: discord.Guild) -> discord.abc.Messageable | None:
        if not NOTIFY_CHANNEL:
            return None
        channel = guild.get_channel(NOTIFY_CHANNEL) or guild.get_thread(NOTIFY_CHANNEL)
        if channel is None:
            try:
                channel = await client.fetch_channel(NOTIFY_CHANNEL)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return None
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return None
        if channel.guild.id != guild.id:
            return None
        return channel

    async def tracked_ranked_accounts(
        guild: discord.Guild, discord_id: int
    ) -> list[tuple[int, str, int]]:
        roster = await booster_roster(30.0)
        if not roster:
            return []
        by_name = {name.lower(): roblox_id for roblox_id, name in roster.items() if name}
        found: dict[int, tuple[str, int]] = {}

        review_channel = guild.get_channel(BOOSTER_RANK) if BOOSTER_RANK else None
        if isinstance(review_channel, discord.TextChannel):
            ranked, legacy = await cached_requests(review_channel, bot_id())
            for (owner, roblox_id), tracked in ranked.items():
                if owner == discord_id and tracked.state != "deranked" and roblox_id in roster:
                    found[roblox_id] = (roster[roblox_id] or tracked.name, tracked.message_id)
            for (owner, ref), tracked in legacy.items():
                roblox_id = by_name.get(ref.lower())
                if owner == discord_id and tracked.state != "deranked" and roblox_id is not None:
                    found.setdefault(
                        roblox_id, (roster[roblox_id] or tracked.name, tracked.message_id)
                    )

        legacy_text, _ = await asyncio.to_thread(read_legacy_users)
        if legacy_text:
            for key, owners in scan_text(legacy_text, set(by_name)).items():
                if discord_id in owners:
                    roblox_id = by_name[key]
                    found.setdefault(roblox_id, (roster[roblox_id], 0))

        return [
            (roblox_id, name, approval_id)
            for roblox_id, (name, approval_id) in sorted(
                found.items(), key=lambda item: item[1][0].lower()
            )
        ]

    def derank_view(
        user_id: int, roblox_id: int, approval_id: int, *, disabled: bool = False
    ) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        view.add_item(MarkDerankedButton(user_id, roblox_id, approval_id, disabled=disabled))
        return view

    async def close_notification(
        key: tuple[int, int],
        staff_id: int,
        approval_id: int = 0,
        fallback: discord.Message | None = None,
    ) -> None:
        ref = _notified.pop(key, None)
        message = fallback
        if ref is not None:
            try:
                channel = client.get_channel(ref[0]) or await client.fetch_channel(ref[0])
                message = await channel.fetch_message(ref[1])
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, AttributeError):
                message = fallback
        if message is None or not message.embeds:
            return
        embed = message.embeds[0].copy()
        timestamp = int(discord.utils.utcnow().timestamp())
        set_status(embed, f"{STATUS_DERANKED} by <@{staff_id}> · <t:{timestamp}:R>")
        embed.colour = DERANKED_COLOUR
        try:
            await message.edit(
                embed=embed,
                view=derank_view(key[0], key[1], approval_id, disabled=True),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.warning("Could not update derank notification %s", message.id, exc_info=True)

    async def close_notifications(items: list[Candidate], staff_id: int) -> None:
        for item in items:
            await close_notification(
                (item.discord_id, item.roblox_id), staff_id, item.message_id or 0
            )
        drop_from_windows(items)

    class ConfirmDerankView(discord.ui.View):
        def __init__(
            self,
            *,
            message: discord.Message,
            user_id: int,
            roblox_id: int,
            roblox_name: str,
            approval_id: int,
        ) -> None:
            super().__init__(timeout=300)
            self.message = message
            self.user_id = user_id
            self.roblox_id = roblox_id
            self.roblox_name = roblox_name
            self.approval_id = approval_id
            self.used = False

        @discord.ui.button(label="Yes", style=discord.ButtonStyle.success)
        async def yes(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
            if not is_staff(interaction.user):
                await interaction.response.send_message(
                    "You need the configured staff role to do this.", ephemeral=True
                )
                return
            guild = interaction.guild
            if guild is None:
                await interaction.response.edit_message(
                    content="Use this button inside the server.", view=None
                )
                return
            if self.used:
                await interaction.response.send_message(
                    "This roleshift is already being processed.", ephemeral=True
                )
                return
            if roleshift_lock.locked():
                await interaction.response.edit_message(
                    content="Roleshifts are already being processed. Please try again shortly.",
                    view=None,
                )
                return

            self.used = True
            await interaction.response.defer()
            none = discord.AllowedMentions.none()
            async with roleshift_lock:
                channel = await get_roleshift_channel(guild)
                if channel is None:
                    await interaction.edit_original_response(
                        content="The configured roleshift channel wasn't found as a text channel in this server.",
                        view=None,
                    )
                    return

                try:
                    fresh = await self.message.channel.fetch_message(self.message.id)
                    if fresh.embeds and STATUS_DERANKED in (fresh.embeds[0].description or ""):
                        await interaction.edit_original_response(
                            content="This member is already marked as deranked, so nothing was logged.",
                            view=None,
                        )
                        return
                except discord.HTTPException:
                    pass

                candidate = Candidate(
                    self.user_id, self.roblox_id, self.roblox_name, self.approval_id or None
                )
                try:
                    items = await deranked_now(guild, [candidate], max_age=15.0)
                except (RobloxError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    logger.warning("Roblox check failed before logging a roleshift", exc_info=True)
                    await interaction.edit_original_response(
                        content=f"Couldn't check Roblox right now ({exc}). Please try again.",
                        view=None,
                    )
                    return
                if not items:
                    await interaction.edit_original_response(
                        content="That member is no longer deranked, so nothing was logged.",
                        view=None,
                    )
                    return

                try:
                    for content in pack_roleshift_messages(
                        [(self.user_id, self.roblox_name)], interaction.user.id
                    ):
                        await channel.send(content, allowed_mentions=none)
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception("Could not send the roleshift log")
                    await interaction.edit_original_response(
                        content="I couldn't send the roleshift log. Check the roleshift channel before trying again.",
                        view=None,
                    )
                    return

                failed = await mark_deranked(guild, items, interaction.user.id)
                await close_notification(
                    (self.user_id, self.roblox_id),
                    interaction.user.id,
                    self.approval_id,
                    fallback=self.message,
                )
                drop_from_windows(items)
                note = "\nThe original request message couldn't be marked as deranked." if failed else ""
                await interaction.edit_original_response(
                    content=(
                        f"Logged the roleshift for <@{self.user_id}> · `{self.roblox_name}` "
                        f"in <#{ROLESHIFT_CHANNEL}>.{note}"
                    ),
                    view=None,
                    allowed_mentions=none,
                )

        @discord.ui.button(label="No", style=discord.ButtonStyle.danger)
        async def no(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
            await interaction.response.edit_message(
                content="Roleshift cancelled.", view=None
            )

    class MarkDerankedButton(
        discord.ui.DynamicItem[discord.ui.Button],
        template=(
            rf"{DERANK_BUTTON_ID}:(?P<user_id>[0-9]+):(?P<roblox_id>[0-9]+):(?P<approval_id>[0-9]+)"
        ),
    ):
        def __init__(
            self, user_id: int, roblox_id: int, approval_id: int, *, disabled: bool = False
        ) -> None:
            super().__init__(
                discord.ui.Button(
                    label="Deranked" if disabled else "Mark as deranked",
                    style=discord.ButtonStyle.danger,
                    custom_id=f"{DERANK_BUTTON_ID}:{user_id}:{roblox_id}:{approval_id}",
                    disabled=disabled,
                )
            )
            self.user_id = user_id
            self.roblox_id = roblox_id
            self.approval_id = approval_id

        @classmethod
        async def from_custom_id(
            cls,
            interaction: discord.Interaction,
            item: discord.ui.Button,
            match,
            /,
        ) -> MarkDerankedButton:
            return cls(
                int(match["user_id"]), int(match["roblox_id"]), int(match["approval_id"])
            )

        async def callback(self, interaction: discord.Interaction) -> None:
            message = interaction.message
            if message is None:
                await reply(interaction, "I could not find this notification message.")
                return
            if not is_staff(interaction.user):
                await reply(interaction, "You need the configured staff role to do this.")
                return
            guild = interaction.guild
            if guild is None:
                await reply(interaction, "Use this button inside the server.")
                return
            if message.id in _derank_busy:
                await reply(interaction, "This notification is already being handled.")
                return

            _derank_busy.add(message.id)
            try:
                await self._review(interaction, message, guild)
            finally:
                _derank_busy.discard(message.id)

        async def _review(
            self,
            interaction: discord.Interaction,
            message: discord.Message,
            guild: discord.Guild,
        ) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            none = discord.AllowedMentions.none()

            embed = message.embeds[0] if message.embeds else None
            if embed is not None and STATUS_DERANKED in (embed.description or ""):
                await interaction.edit_original_response(
                    content="This member is already marked as deranked."
                )
                return
            roblox_name = (embed_roblox_name(embed) if embed else None) or str(self.roblox_id)

            await ensure_members_loaded(guild)
            if _is_boosting(guild, self.user_id):
                await interaction.edit_original_response(
                    content=f"<@{self.user_id}> has the booster role again, so they can't be deranked.",
                    allowed_mentions=none,
                )
                return
            try:
                ids = await booster_ids(0.0)
            except (RobloxError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.warning("Roblox check failed while preparing a derank", exc_info=True)
                await interaction.edit_original_response(
                    content=f"Couldn't check Roblox right now ({exc}). Please try again."
                )
                return
            if self.roblox_id in ids:
                await interaction.edit_original_response(
                    content=(
                        f"`{roblox_name}` is still ranked in the group. "
                        "Derank them on Roblox first, then press the button again."
                    )
                )
                return

            await interaction.edit_original_response(
                content=f"Generate roleshift for <@{self.user_id}> · `{roblox_name}`?",
                view=ConfirmDerankView(
                    message=message,
                    user_id=self.user_id,
                    roblox_id=self.roblox_id,
                    roblox_name=roblox_name,
                    approval_id=self.approval_id,
                ),
                allowed_mentions=none,
            )

    async def on_booster_role_lost(before: discord.Member, after: discord.Member) -> None:
        if not (BOOSTER_ID and NOTIFY_CHANNEL) or after.bot:
            return
        if before.get_role(BOOSTER_ID) is None or after.get_role(BOOSTER_ID) is not None:
            return

        guild = after.guild
        channel = await get_notify_channel(guild)
        if channel is None:
            if "channel" not in notify_warned:
                notify_warned.add("channel")
                logger.warning(
                    "NOTIFY_CHANNEL %s wasn't found as a text channel or thread.", NOTIFY_CHANNEL
                )
            return

        async with notify_lock:
            try:
                accounts = await tracked_ranked_accounts(guild, after.id)
            except (RobloxError, aiohttp.ClientError, asyncio.TimeoutError, discord.HTTPException):
                logger.warning(
                    "Could not check %s for a booster derank notification", after.id, exc_info=True
                )
                return

            for roblox_id, roblox_name, approval_id in accounts:
                key = (after.id, roblox_id)
                if key in _notified:
                    continue
                avatar_url: str | None = None
                try:
                    async with _new_session() as session:
                        avatar_url = await fetch_headshot(session, roblox_id)
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    pass

                embed = discord.Embed(
                    description=(
                        f"## {after.mention} · `{roblox_name}`\n"
                        f"{STATUS_WAITING}"
                    ),
                    colour=configured_colour(manager),
                )
                embed.set_author(name=after.display_name, icon_url=after.display_avatar.url)
                if avatar_url:
                    embed.set_thumbnail(url=avatar_url)
                try:
                    sent = await channel.send(
                        embed=embed,
                        view=derank_view(after.id, roblox_id, approval_id),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except discord.HTTPException:
                    logger.warning(
                        "Could not send a derank notification for %s", after.id, exc_info=True
                    )
                    continue
                _notified[key] = (channel.id, sent.id)
                while len(_notified) > NOTIFIED_MAX:
                    del _notified[next(iter(_notified))]

    def window_embed(window: Window, ready: int) -> discord.Embed:
        embed = window.embed.copy()
        if ready:
            embed.description = (
                f"{embed.description or ''}\n"
                f"**{ready}** of **{len(window.items)}** deranked and ready to log."
            )
        return embed

    class ConfirmRoleshiftView(discord.ui.View):
        def __init__(self, window_id: int) -> None:
            super().__init__(timeout=900)
            self.window_id = window_id
            self.used = False

        @discord.ui.button(
            label="Confirm",
            style=discord.ButtonStyle.success,
            custom_id=ROLESHIFT_CONFIRM_ID,
        )
        async def confirm(
            self, interaction: discord.Interaction, button: discord.ui.Button
        ) -> None:
            if not is_staff(interaction.user):
                await interaction.response.send_message(
                    "You need the configured staff role to do this.", ephemeral=True
                )
                return
            guild = interaction.guild
            window = get_window(self.window_id)
            if guild is None or window is None:
                await interaction.response.edit_message(
                    content="This list has expired. Run `/fetch_rank` again.", view=None
                )
                return
            if self.used:
                await interaction.response.send_message(
                    "This roleshift is already being processed.", ephemeral=True
                )
                return
            message_content = interaction.message.content if interaction.message else ""
            counts = list(_CONFIRM_COUNT_RE.finditer(message_content or ""))
            confirmed_count = int(counts[-1].group(1)) if counts else None
            if roleshift_lock.locked():
                await interaction.response.edit_message(
                    content="Roleshifts are already being processed. Please try again shortly.",
                    view=None,
                )
                return

            self.used = True
            await interaction.response.defer()
            async with roleshift_lock:
                channel = await get_roleshift_channel(guild)
                if channel is None:
                    await interaction.edit_original_response(
                        content="The configured roleshift channel wasn't found as a text channel in this server.",
                        view=None,
                    )
                    return
                try:
                    items = await deranked_now(guild, window.items, max_age=15.0)
                except (RobloxError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    logger.warning("Roblox check failed before logging roleshifts", exc_info=True)
                    await interaction.edit_original_response(
                        content=f"Couldn't check Roblox right now ({exc}). Please try again.",
                        view=None,
                    )
                    return
                if not items:
                    await interaction.edit_original_response(
                        content="There are no longer any deranked members to log.", view=None
                    )
                    return
                if confirmed_count is not None and len(items) != confirmed_count:
                    await interaction.edit_original_response(
                        content=(
                            "The deranked count changed. Are you sure you would like to log "
                            f"({len(items)}) deranked members?"
                        ),
                        view=ConfirmRoleshiftView(self.window_id),
                    )
                    return

                groups = pack_roleshift_groups(
                    [(c.discord_id, c.name) for c in items], interaction.user.id
                )
                sent_messages = 0
                sent_items = 0
                try:
                    for content, count in groups:
                        await channel.send(
                            content,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                        sent_messages += 1
                        sent_items += count
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception("Could not send roleshift logs to the roleshift channel")
                    if sent_items:
                        done = items[:sent_items]
                        await mark_deranked(guild, done, interaction.user.id)
                        await close_notifications(done, interaction.user.id)
                    await interaction.edit_original_response(
                        content=(
                            f"I could only send {sent_messages} of {len(groups)} roleshift log message(s). "
                            f"{sent_items} member(s) were logged and marked; the rest were not. "
                            "Check the roleshift channel before trying again."
                        ),
                        view=None,
                    )
                    return

                failed = await mark_deranked(guild, items, interaction.user.id)
                await close_notifications(items, interaction.user.id)
                note = (
                    f"\n{failed} request message(s) couldn't be marked as deranked."
                    if failed
                    else ""
                )
                await interaction.edit_original_response(
                    content=(
                        f"Successfully logged {len(items)} deranked member(s) in "
                        f"<#{ROLESHIFT_CHANNEL}>.{note}"
                    ),
                    view=None,
                )

        @discord.ui.button(
            label="Cancel",
            style=discord.ButtonStyle.danger,
            custom_id=ROLESHIFT_CANCEL_ID,
        )
        async def cancel(
            self, interaction: discord.Interaction, button: discord.ui.Button
        ) -> None:
            if not is_staff(interaction.user):
                await interaction.response.send_message(
                    "You need the configured staff role to do this.", ephemeral=True
                )
                return
            await interaction.response.edit_message(
                content="Roleshift logging cancelled.", view=None
            )

    class RoleshiftView(discord.ui.View):
        def __init__(self, *, enabled: bool = True, count: int | None = None) -> None:
            super().__init__(timeout=None)
            self.log_roleshifts.disabled = not enabled
            if count:
                self.log_roleshifts.label = f"Log roleshifts ({count})"

        @discord.ui.button(
            label="Log roleshifts",
            style=discord.ButtonStyle.primary,
            custom_id=ROLESHIFT_BUTTON_ID,
        )
        async def log_roleshifts(
            self, interaction: discord.Interaction, button: discord.ui.Button
        ) -> None:
            if not is_staff(interaction.user):
                await reply(interaction, "You need the configured staff role to do this.")
                return
            guild = interaction.guild
            if guild is None:
                await reply(interaction, "Run this button inside the server.")
                return
            message = interaction.message
            window = get_window(message.id) if message else None
            if window is None or message is None:
                await reply(interaction, "This list has expired. Run `/fetch_rank` again.")
                return
            if not window.items:
                await reply(interaction, "Everyone on this list has already been logged.")
                return
            if not ROLESHIFT_CHANNEL:
                await reply(
                    interaction,
                    "Set the roleshift channel in `config.json` (`booster_group_rank`) first.",
                )
                return
            if roleshift_lock.locked():
                await reply(interaction, "Roleshifts are already being processed. Please try again shortly.")
                return

            await interaction.response.defer(ephemeral=True, thinking=True)
            async with roleshift_lock:
                if await get_roleshift_channel(guild) is None:
                    await interaction.edit_original_response(
                        content="The configured roleshift channel wasn't found as a text channel in this server.",
                    )
                    return
                try:
                    items = await deranked_now(guild, window.items, max_age=30.0)
                except (RobloxError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    logger.warning("Roblox check failed while preparing roleshifts", exc_info=True)
                    await interaction.edit_original_response(
                        content=f"Couldn't check Roblox right now ({exc}). Please try again."
                    )
                    return
                if not items:
                    await interaction.edit_original_response(
                        content="No one on this list has been unranked yet."
                    )
                    return
                await interaction.edit_original_response(
                    content=(
                        "Are you sure you would like to log "
                        f"({len(items)}) deranked members?"
                    ),
                    view=ConfirmRoleshiftView(message.id),
                )

    async def watch_window(interaction: discord.Interaction, message_id: int) -> None:
        deadline = time.monotonic() + WATCH_DURATION
        shown = 0
        try:
            while time.monotonic() + WATCH_INTERVAL < deadline:
                await asyncio.sleep(WATCH_INTERVAL)
                window = get_window(message_id)
                guild = interaction.guild
                if window is None or guild is None or not window.items:
                    return
                try:
                    ready = len(
                        await deranked_now(guild, window.items, max_age=BOOSTER_CACHE_TTL)
                    )
                except (RobloxError, aiohttp.ClientError, asyncio.TimeoutError):
                    continue
                if ready != shown:
                    shown = ready
                    try:
                        await interaction.edit_original_response(
                            embed=window_embed(window, shown),
                            view=RoleshiftView(enabled=shown > 0, count=shown),
                        )
                    except discord.HTTPException:
                        return
                if shown and shown >= len(window.items):
                    return
            window = get_window(message_id)
            if window is not None and window.items and shown == 0:
                try:
                    await interaction.edit_original_response(view=RoleshiftView(enabled=True))
                except discord.HTTPException:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Derank watcher failed")

    async def publish_window(
        interaction: discord.Interaction,
        guild: discord.Guild,
        embed: discord.Embed,
        items: list[Candidate],
        **extra: Any,
    ) -> None:
        kwargs: dict[str, Any] = {"embed": embed, "ephemeral": True, "wait": True, **extra}
        if items:
            kwargs["view"] = RoleshiftView(enabled=False)
        message = await interaction.followup.send(**kwargs)
        if not items:
            return
        store_window(message.id, Window(guild.id, items, embed.copy()))
        previous = _watchers.pop(guild.id, None)
        if previous is not None:
            previous.cancel()
        task = asyncio.create_task(watch_window(interaction, message.id))
        _watchers[guild.id] = task
        task.add_done_callback(
            lambda t, gid=guild.id: _watchers.get(gid) is t and _watchers.pop(gid, None)
        )

    async def run_derank_check(interaction: discord.Interaction, guild: discord.Guild) -> None:
        try:
            scan = await collect_derank_data(guild)
        except ReviewChannelUnavailable:
            await reply(interaction, "The `BOOSTER_RANK` channel wasn't found as a text channel.")
            return
        except discord.HTTPException:
            logger.exception("Could not read the booster review channel")
            await reply(
                interaction,
                "I couldn't read the review channel. I need View Channel and Read Message History there.",
            )
            return
        except RobloxError as exc:
            await reply(interaction, f"Roblox lookup failed: {exc}")
            return
        except (aiohttp.ClientError, asyncio.TimeoutError):
            logger.exception("Roblox request failed")
            await reply(interaction, "Couldn't reach Roblox. Please try again later.")
            return

        need = len(scan.to_derank)
        description = (
            f"**{need}** user{'s' if need != 1 else ''} still need{'s' if need == 1 else ''} "
            "to be deranked.\nThe **Log roleshifts** button unlocks once you've deranked someone."
            if need
            else "Nobody still needs to be deranked."
        )
        embed = discord.Embed(
            title="Booster Derank Check",
            description=description,
            colour=DENIED_COLOUR if need else ACCEPTED_COLOUR,
        )
        embed.add_field(name="Tracked", value=f"`{scan.tracked}`", inline=True)
        embed.add_field(name="Still boosting", value=f"`{scan.still_boosting}`", inline=True)
        embed.add_field(name="Already cleared", value=f"`{scan.cleared}`", inline=True)
        embed.add_field(
            name="Sources",
            value=(
                f"Approved users: `{scan.from_requests}`\n"
                f"Old thread users: `{scan.from_file}`"
            ),
            inline=False,
        )

        if scan.to_derank:
            rows = [
                f"`{index}.` **<@{c.discord_id}>** · `{c.name}`"
                + ("" if guild.get_member(c.discord_id) else " · *left server*")
                for index, c in enumerate(scan.to_derank, 1)
            ]
            chunks, shown = pack_lines(rows, LIST_FIELD_LIMIT, MAX_LIST_FIELDS)
            for position, chunk in enumerate(chunks):
                embed.add_field(
                    name=f"Needs deranking ({need})" if position == 0 else "\u200b",
                    value=chunk,
                    inline=False,
                )
            if shown < len(rows):
                embed.add_field(
                    name="\u200b",
                    value=f"*+{len(rows) - shown} more, all included when logging.*",
                    inline=False,
                )
        if scan.manual:
            manual_rows = [f"`{name}`" for name, _ in scan.manual]
            chunks, shown = pack_lines(manual_rows, LIST_FIELD_LIMIT, 1)
            value = chunks[0]
            if shown < len(manual_rows):
                value += f"\n*+{len(manual_rows) - shown} more.*"
            embed.add_field(
                name=f"No Discord ID above the name ({len(scan.manual)})",
                value=value,
                inline=False,
            )
        if scan.notes:
            embed.set_footer(text=" · ".join(scan.notes)[:2048])
        await publish_window(interaction, guild, embed, scan.to_derank)

    @app_commands.command(
        name="fetch_rank",
        description="Find all ranked boosters who need deranking (button requests and the users file).",
    )
    @app_commands.guild_only()
    async def fetch_rank(interaction: discord.Interaction) -> None:
        if not is_staff(interaction.user):
            await reply(
                interaction,
                "You need the configured main staff role or bot owner access to use this command.",
            )
            return
        guild = interaction.guild
        if guild is None:
            await reply(interaction, "Run this command inside the server.")
            return
        if not (GROUP_ID and wanted_roles() and BOOSTER_ID):
            await reply(
                interaction,
                "Set `roblox_group.group_id` and `roblox_group.group_role`, and the booster role "
                "under `booster_group_rank`, in `config.json` first.",
            )
            return
        if guild.get_role(BOOSTER_ID) is None:
            await reply(interaction, "The configured booster role wasn't found in this server.")
            return
        if lock.locked():
            await reply(interaction, "A scan is already running. Try again in a moment.")
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        async with lock:
            await run_derank_check(interaction, guild)

    client_key = id(client)
    if client_key not in _registered_fetch_clients:
        client.add_view(RoleshiftView())
        client.add_dynamic_items(MarkDerankedButton)
        install_member_update_hook(client, on_booster_role_lost)
        _registered_fetch_clients.add(client_key)

    return fetch_rank


_registered_clients: set[int] = set()
_prompt_messages: dict[int, int] = {}
_busy: set[int] = set()
_submit_times: dict[int, float] = {}
_submit_lock = asyncio.Lock()

_STATUS_RE = re.compile(r"\*\*Status:\*\*.*$", re.M)
_NAME_IN_CODE_RE = re.compile(r"`([A-Za-z0-9_]{3,20})`")


def set_status(embed: discord.Embed, status: str) -> None:
    if embed.description and _STATUS_RE.search(embed.description):
        embed.description = _STATUS_RE.sub(lambda _: status, embed.description)
        return
    index = next((i for i, f in enumerate(embed.fields) if f.name == "Information"), None)
    if index is None:
        embed.description = f"{embed.description or ''}\n{status}".strip()
        return
    value = embed.fields[index].value or ""
    value = _STATUS_RE.sub(lambda _: status, value) if _STATUS_RE.search(value) else f"{value}\n{status}"
    embed.set_field_at(index, name="Information", value=value, inline=False)


def embed_roblox_name(embed: discord.Embed) -> str | None:
    for text in [embed.description or "", *[f.value or "" for f in embed.fields]]:
        match = _NAME_IN_CODE_RE.search(text)
        if match:
            return match.group(1)
    return None


def _has_request_button(components: Any) -> bool:
    for component in components or ():
        if getattr(component, "custom_id", None) == REQUEST_BUTTON_ID:
            return True
        if _has_request_button(getattr(component, "children", ())):
            return True
    return False


def setup_booster_user_prompt(
    client: discord.Client,
    *,
    manager: Any,
    owner_id: int,
) -> app_commands.Command:
    def text_channel(guild: discord.Guild | None, channel_id: int) -> discord.TextChannel | None:
        channel = guild.get_channel(channel_id) if guild and channel_id else None
        return channel if isinstance(channel, discord.TextChannel) else None

    def is_staff(user: discord.User | discord.Member) -> bool:
        return is_main_staff_or_owner(user, manager=manager, owner_id=owner_id)

    async def reply(interaction: discord.Interaction, message: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    def bot_id() -> int:
        return client.user.id if client.user else 0

    def lacks_booster_role(user: discord.User | discord.Member) -> bool:
        return (
            bool(BOOSTER_ID)
            and isinstance(user, discord.Member)
            and user.get_role(BOOSTER_ID) is None
            and not is_staff(user)
        )

    def rank_view(user_id: int, ref: str, *, disabled: bool = False) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        view.add_item(MarkRankedButton(user_id, ref, disabled=disabled))
        return view

    async def notify_ranked(
        interaction: discord.Interaction, user_id: int, roblox_name: str | None
    ) -> bool:
        guild = interaction.guild
        target: discord.abc.User | None = (
            guild.get_member(user_id) if guild is not None else None
        ) or client.get_user(user_id)
        try:
            if target is None:
                target = await client.fetch_user(user_id)
            embed = discord.Embed(
                title="Ranked as booster in the group",
                description="> You have been successfully ranked!",
                colour=ACCEPTED_COLOUR,
                timestamp=discord.utils.utcnow(),
            )
            if roblox_name:
                embed.add_field(name="Roblox username", value=f"`{roblox_name}`", inline=False)
            if guild is not None:
                embed.set_footer(
                    text=guild.name, icon_url=guild.icon.url if guild.icon else None
                )
            await target.send(embed=embed)
            return True
        except (discord.Forbidden, discord.HTTPException):
            logger.info("Could not DM booster rank notice to %s; using channel fallback", user_id)

        if guild is None or not BOOSTER_BUTTON_THREAD:
            return False
        try:
            channel = guild.get_channel(BOOSTER_BUTTON_THREAD) or await client.fetch_channel(
                BOOSTER_BUTTON_THREAD
            )
            ping = await channel.send(
                f"<@{user_id}>, you have been ranked! ✅",
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=user_id)]),
            )
            await ping.delete()
            return True
        except (discord.HTTPException, AttributeError):
            logger.warning("Could not send booster rank fallback ping to %s", user_id, exc_info=True)
            return False

    class ConfirmRemoveRequestView(discord.ui.View):
        def __init__(self, *, message: discord.Message) -> None:
            super().__init__(timeout=300)
            self.message = message

        @discord.ui.button(label="Yes", style=discord.ButtonStyle.success)
        async def yes(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
            if not is_staff(interaction.user):
                await interaction.response.send_message(
                    "You need the configured staff role to do this.", ephemeral=True
                )
                return
            await interaction.response.defer()
            try:
                await self.message.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                logger.exception("Could not delete booster request message %s", self.message.id)
                await interaction.edit_original_response(
                    content="I couldn't delete the request message. Check my permissions and try again.",
                    view=None,
                )
                return
            _discard_pending_request(self.message.id)
            _requests_cache["at"] = float("-inf")
            await interaction.edit_original_response(content="Request removed.", view=None)

        @discord.ui.button(label="No", style=discord.ButtonStyle.danger)
        async def no(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
            await interaction.response.edit_message(content="Request kept.", view=None)

    class MarkRankedButton(
        discord.ui.DynamicItem[discord.ui.Button],
        template=rf"{RANK_BUTTON_ID}:(?P<user_id>[0-9]+):(?P<ref>[A-Za-z0-9_]+)",
    ):
        def __init__(self, user_id: int, ref: str, *, disabled: bool = False) -> None:
            super().__init__(
                discord.ui.Button(
                    label="Ranked" if disabled else "Mark as ranked",
                    style=discord.ButtonStyle.success,
                    custom_id=f"{RANK_BUTTON_ID}:{user_id}:{ref}",
                    disabled=disabled,
                )
            )
            self.user_id = user_id
            self.ref = ref

        @classmethod
        async def from_custom_id(
            cls,
            interaction: discord.Interaction,
            item: discord.ui.Button,
            match,
            /,
        ) -> MarkRankedButton:
            return cls(int(match["user_id"]), match["ref"])

        async def callback(self, interaction: discord.Interaction) -> None:
            message = interaction.message
            if message is None:
                await reply(interaction, "I could not find this request message.")
                return
            if not is_staff(interaction.user):
                await reply(interaction, "You need the configured staff role to review requests.")
                return
            if message.id in _busy:
                await reply(interaction, "This request is already being reviewed.")
                return

            _busy.add(message.id)
            try:
                await self._review(interaction, message)
            finally:
                _busy.discard(message.id)

        async def _review(
            self, interaction: discord.Interaction, message: discord.Message
        ) -> None:
            await interaction.response.defer()

            if not message.embeds:
                await interaction.followup.send("This request has no embed to update.", ephemeral=True)
                return
            embed = message.embeds[0].copy()
            if _request_state(_embed_text(embed)) is not None:
                await interaction.followup.send(
                    "This request has already been reviewed.", ephemeral=True
                )
                return
            roblox_name = embed_roblox_name(embed) or (None if self.ref.isdigit() else self.ref)
            shown_name = f"`{roblox_name}`" if roblox_name else "That user"

            try:
                async with _new_session() as session:
                    if self.ref.isdigit():
                        roblox_id: int | None = int(self.ref)
                    else:
                        user = await lookup_user(session, self.ref)
                        roblox_id = int(user["id"]) if user else None
                    if roblox_id is None:
                        await interaction.followup.send(
                            f"I couldn't find the Roblox user {shown_name}.", ephemeral=True
                        )
                        return
                    status, _ = await group_status(session, roblox_id)
            except RobloxError as exc:
                await interaction.followup.send(f"Roblox lookup failed: {exc}", ephemeral=True)
                return
            except (aiohttp.ClientError, asyncio.TimeoutError):
                logger.exception("Roblox request failed during rank check")
                await interaction.followup.send(
                    "Couldn't reach Roblox. Please try again later.", ephemeral=True
                )
                return

            if status != "ranked":
                reason = "is not in the group" if status == "none" else "is not ranked in the group"
                if status == "none":
                    await interaction.followup.send(
                        f"{shown_name} {reason}.\n**Remove request?**",
                        view=ConfirmRemoveRequestView(message=message),
                        ephemeral=True,
                    )
                    return
                await interaction.followup.send(f"{shown_name} {reason}.", ephemeral=True)
                return

            timestamp = int(discord.utils.utcnow().timestamp())
            set_status(
                embed,
                f"{STATUS_ACCEPTED} by {interaction.user.mention} · <t:{timestamp}:R>",
            )
            embed.colour = ACCEPTED_COLOUR

            try:
                await message.edit(
                    embed=embed,
                    view=rank_view(self.user_id, self.ref, disabled=True),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                logger.exception("Could not update booster request message %s", message.id)
                await interaction.followup.send(
                    "The user is ranked, but I couldn't update the message.", ephemeral=True
                )
                return

            _discard_pending_request(message.id)
            _requests_cache["at"] = float("-inf")
            notified = await notify_ranked(interaction, self.user_id, roblox_name)
            note = "" if notified else " I couldn't notify the user."
            await interaction.followup.send(f"Marked as ranked.{note}", ephemeral=True)

    class RankRequestModal(discord.ui.Modal, title="Request your booster rank"):
        username = discord.ui.Label(
            text="Roblox username",
            description="Only users in the group will be accepted for approval.",
            component=discord.ui.TextInput(
                style=discord.TextStyle.short,
                min_length=MIN_USERNAME_LENGTH,
                max_length=MAX_USERNAME_LENGTH,
                required=True,
                placeholder="Your Roblox username",
            ),
        )

        async def on_submit(self, interaction: discord.Interaction) -> None:
            if lacks_booster_role(interaction.user):
                await reply(
                    interaction, "You need the server booster role to request a booster rank."
                )
                return

            name = (self.username.component.value or "").strip()
            if (
                not MIN_USERNAME_LENGTH <= len(name) <= MAX_USERNAME_LENGTH
                or not _SUBMIT_RE.fullmatch(name)
            ):
                await reply(
                    interaction,
                    f"That isn't a valid username. Use {MIN_USERNAME_LENGTH}-{MAX_USERNAME_LENGTH} "
                    "characters: letters, numbers and `_` only, with no spaces.",
                )
                return

            channel = text_channel(interaction.guild, BOOSTER_RANK)
            if channel is None:
                await reply(interaction, "Rank requests are currently unavailable.")
                return

            now = time.monotonic()
            wait = SUBMIT_COOLDOWN - (now - _submit_times.get(interaction.user.id, float("-inf")))
            if wait > 0:
                await reply(
                    interaction,
                    f"Please wait {int(wait) + 1} seconds before submitting another request.",
                )
                return
            if len(_submit_times) > SUBMIT_TIMES_MAX:
                for user_id in [
                    uid for uid, at in _submit_times.items() if now - at >= SUBMIT_COOLDOWN
                ]:
                    del _submit_times[user_id]
            _submit_times[interaction.user.id] = now

            await interaction.response.defer(ephemeral=True)

            roblox_name = name
            roblox_id: int | None = None
            avatar_url: str | None = None
            try:
                async with _new_session() as session:
                    user = await lookup_user(session, name)
                    if user is None:
                        await reply(
                            interaction,
                            f"I couldn't find a Roblox user named `{name}`. Check the spelling and try again.",
                        )
                        return
                    roblox_name = str(user.get("name") or name)
                    roblox_id = int(user["id"])
                    status, _found_roles = await group_status(session, roblox_id)
                    if status == "none":
                        await reply(
                            interaction,
                            f"`{roblox_name}` isn't in the group. Join the group first, "
                            "then submit your request again to be ranked.",
                        )
                        return
                    if status == "ranked":
                        await reply(
                            interaction,
                            f"`{roblox_name}` is already ranked as booster in the group, "
                            "so this request was denied.",
                        )
                        return
                    avatar_url = await fetch_headshot(session, roblox_id)
            except (RobloxError, aiohttp.ClientError, asyncio.TimeoutError):
                logger.warning("Roblox lookup failed for booster request %s", name, exc_info=True)

            user_obj = interaction.user
            timestamp = int(discord.utils.utcnow().timestamp())
            embed = discord.Embed(
                description=(
                    f"## Roblox username: `{roblox_name}`\n"
                    f"**Submitted by:** {user_obj.mention} · <t:{timestamp}:R>\n"
                    f"{STATUS_NOT_RANKED}"
                ),
                colour=configured_colour(manager),
            )
            embed.set_author(name=user_obj.display_name, icon_url=user_obj.display_avatar.url)
            if avatar_url:
                embed.set_thumbnail(url=avatar_url)

            async with _submit_lock:
                try:
                    existing = await _find_cached_pending_request(
                        channel, bot_id(), roblox_id, roblox_name
                    )
                except discord.HTTPException:
                    logger.warning(
                        "Could not check for an existing request for %s", roblox_name, exc_info=True
                    )
                    existing = None
                if existing is not None:
                    await reply(
                        interaction,
                        f"`{roblox_name}` already has a request awaiting approval. "
                        "Please wait for staff to review it instead of submitting another.",
                    )
                    return

                try:
                    sent_message = await channel.send(
                        embed=embed,
                        view=rank_view(user_obj.id, str(roblox_id) if roblox_id else roblox_name),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except discord.HTTPException:
                    logger.exception("Could not forward booster rank request from %s", user_obj.id)
                    await reply(
                        interaction, "Your request could not be sent. Please try again later."
                    )
                    return

                pending = _pending_request_from_message(sent_message, bot_id())
                if pending is not None:
                    _remember_pending_request(pending)

            _requests_cache["at"] = float("-inf")
            await reply(interaction, "Your rank request has been sent to staff.")

    class PromptView(discord.ui.LayoutView):
        def __init__(self) -> None:
            super().__init__(timeout=None)

            container = discord.ui.Container(accent_colour=configured_colour(manager))
            container.add_item(discord.ui.TextDisplay(f"## {PROMPT_TITLE}"))
            container.add_item(discord.ui.Separator(visible=True))
            container.add_item(
                discord.ui.TextDisplay(
                    "Click the button below & enter your Roblox username to "
                    "request the booster rank in the group.\n"
                    "You will receive a DM or a mention in this channel once ranked."
                )
            )
            container.add_item(discord.ui.Separator(visible=True))
            container.add_item(
                discord.ui.TextDisplay(
                    "### Join the Mythic Reliques group before requesting\n"
                    "> https://www.roblox.com/share/g/33955777"
                )
            )
            container.add_item(discord.ui.Separator(visible=True))

            button = discord.ui.Button(
                label="Request rank",
                style=discord.ButtonStyle.primary,
                custom_id=REQUEST_BUTTON_ID,
            )
            button.callback = self.request_rank
            container.add_item(discord.ui.ActionRow(button))
            self.add_item(container)

        async def request_rank(self, interaction: discord.Interaction) -> None:
            if text_channel(interaction.guild, BOOSTER_RANK) is None:
                await reply(interaction, "Rank requests are currently unavailable.")
                return
            if lacks_booster_role(interaction.user):
                await reply(
                    interaction, "You need the server booster role to request a booster rank."
                )
                return
            await interaction.response.send_modal(RankRequestModal())

    async def find_prompt_message(channel: discord.TextChannel) -> discord.Message | None:
        prompt_id = _prompt_messages.get(channel.id)
        if prompt_id is not None:
            try:
                return await channel.fetch_message(prompt_id)
            except discord.NotFound:
                _prompt_messages.pop(channel.id, None)
            except discord.HTTPException:
                logger.exception("Could not fetch tracked booster prompt in channel %s", channel.id)
                return None
        try:
            async for old in channel.history(limit=50):
                if client.user is None or old.author.id != client.user.id:
                    continue
                if any(
                    embed.title == PROMPT_TITLE for embed in old.embeds
                ) or _has_request_button(old.components):
                    _prompt_messages[channel.id] = old.id
                    return old
        except discord.HTTPException:
            logger.exception("Could not search for the booster prompt in channel %s", channel.id)
        return None

    @app_commands.command(
        name="booster-user-prompt",
        description="Send the booster rank request button to the configured channel.",
    )
    @app_commands.guild_only()
    async def booster_user_prompt(interaction: discord.Interaction) -> None:
        if not is_staff(interaction.user):
            await reply(
                interaction,
                "You need the configured main staff role or bot owner access to use this command.",
            )
            return
        guild = interaction.guild
        if guild is None:
            await reply(interaction, "Run this command inside the server.")
            return
        if not (BOOSTER_BUTTON_THREAD and BOOSTER_RANK):
            await reply(
                interaction,
                "Set the username channel and booster rank channel under "
                "`booster_group_rank` in `config.json` first.",
            )
            return
        if text_channel(guild, BOOSTER_RANK) is None:
            await reply(interaction, "The booster rank channel wasn't found as a text channel.")
            return

        await interaction.response.defer(ephemeral=True)
        try:
            prompt_channel = guild.get_channel(BOOSTER_BUTTON_THREAD) or await client.fetch_channel(
                BOOSTER_BUTTON_THREAD
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            await reply(interaction, "I couldn't access the configured username channel.")
            return
        if not isinstance(prompt_channel, discord.TextChannel):
            await reply(interaction, "The username channel ID must be a text channel.")
            return

        try:
            old_prompt = await find_prompt_message(prompt_channel)
            if old_prompt is not None:
                try:
                    await old_prompt.delete()
                except discord.NotFound:
                    pass
            message = await prompt_channel.send(view=PromptView())
            _prompt_messages[prompt_channel.id] = message.id
        except discord.HTTPException:
            logger.exception("Could not send booster prompt")
            await reply(
                interaction,
                f"I could not send the prompt to {prompt_channel.mention}. Check my permissions there.",
            )
            return

        await reply(interaction, f"Booster rank prompt sent to {prompt_channel.mention}.")

    client_key = id(client)
    if client_key not in _registered_clients:
        client.add_view(PromptView())
        client.add_dynamic_items(MarkRankedButton)
        _registered_clients.add(client_key)

    return booster_user_prompt
