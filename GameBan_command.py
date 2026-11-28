from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, NamedTuple

# Components V2 requires discord.py 2.6.0 or newer.
import aiohttp
import discord
from discord import app_commands

from settings import CONFIG

logger = logging.getLogger("discord-log-bot.game_ban")

# Channel every /remote_ban result is also posted to. Paste the ban_logging channel ID here
# (0 disables logging).
BAN_LOGGING_CHANNEL_ID = 1576253578937372904

_ROBLOX_API = CONFIG["roblox_api"]
ROBLOX_USERS_API = str(_ROBLOX_API["users_url"])
ROBLOX_THUMBNAILS_API = str(_ROBLOX_API["thumbnails_url"])
REQUEST_TIMEOUT = float(_ROBLOX_API["request_timeout_seconds"])

# Roblox Open Cloud "User Restrictions" endpoint (needs the universe the game belongs to).
OPEN_CLOUD_RESTRICTION_URL = (
    "https://apis.roblox.com/cloud/v2/universes/{universe_id}/user-restrictions/{user_id}"
)

# Every ban is applied to each of these games. (Label shown in Discord, .env variable holding its universe ID.)
UNIVERSE_ENVS: tuple[tuple[str, str], ...] = (
    ("Main", "BAN_UNIVERSE_ID_MAIN"),
    ("Tester", "BAN_UNIVERSE_ID_TESTER"),
)

ACCEPTED_COLOUR = discord.Colour(int(CONFIG["colours"]["accepted"]))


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


# Roles allowed to use each command. The bot owner can always use them; nobody else can.
# Empty = owner only. Changed live from /settings > Game ban (owner only); the starting values come
# from config.json -> defaults.game_ban.remote_ban_role_ids / fetch_ban_role_ids.
_GAME_BAN_DEFAULTS = CONFIG.get("game_ban", {})
REMOTE_BAN_ROLE_IDS: tuple[int, ...] = _role_ids(_GAME_BAN_DEFAULTS.get("remote_ban_role_ids"))
FETCH_BAN_ROLE_IDS: tuple[int, ...] = _role_ids(_GAME_BAN_DEFAULTS.get("fetch_ban_role_ids"))


def get_game_ban_settings() -> tuple[tuple[int, ...], tuple[int, ...]]:
    return REMOTE_BAN_ROLE_IDS, FETCH_BAN_ROLE_IDS


def apply_game_ban_settings(remote_ban_role_ids: Any, fetch_ban_role_ids: Any) -> None:
    global REMOTE_BAN_ROLE_IDS, FETCH_BAN_ROLE_IDS
    REMOTE_BAN_ROLE_IDS = _role_ids(remote_ban_role_ids)
    FETCH_BAN_ROLE_IDS = _role_ids(fetch_ban_role_ids)

MIN_USERNAME_LENGTH = 3
MAX_USERNAME_LENGTH = 20
MAX_DISPLAY_REASON = 400  # Roblox limit for the reason shown to the banned player
MAX_PRIVATE_REASON = 1000  # Roblox limit for the staff-only reason
MAX_SHOWN_REASON = 300  # keeps the reason section readable

_USERNAME_RE = re.compile(r"[A-Za-z0-9_]+")
_DURATION_RE = re.compile(r"(?:\d+[smhdw])+")
_DURATION_PART_RE = re.compile(r"(\d+)([smhdw])")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_PERMANENT_WORDS = {"inf", "perm", "permanent", "forever", "infinite", "indefinite"}
# The staff member is stored on the ban itself (in the private reason), so no database is needed.
_STAFF_TAG_RE = re.compile(r"\s*\[staff:(\d{15,25})\]\s*$")


class BanError(Exception):
    pass


class Restriction(NamedTuple):
    start_ts: float | None
    seconds: int | None  # None = permanent
    reason: str
    staff_id: int | None

    @property
    def expires_ts(self) -> int | None:
        if self.seconds is None or self.start_ts is None:
            return None
        return int(self.start_ts) + self.seconds


def parse_duration(text: str) -> tuple[str, int | None]:
    """Returns (label, seconds). seconds is None for a permanent ban.
    Accepts `inf`/`perm` or combinations like `30m`, `12h`, `7d`, `1w`, `1d12h`."""
    value = text.strip().lower().replace(" ", "")
    if value in _PERMANENT_WORDS:
        return "inf", None
    if not _DURATION_RE.fullmatch(value):
        raise BanError(
            "That isn't a valid duration. Use `inf` for permanent, or a time like "
            "`30m`, `12h`, `7d`, `2w` or `1d12h`."
        )
    seconds = sum(int(amount) * _UNIT_SECONDS[unit] for amount, unit in _DURATION_PART_RE.findall(value))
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
    text = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def parse_restriction(data: dict[str, Any]) -> Restriction | None:
    """The active game ban in an Open Cloud response, or None if there isn't one
    (no ban, lifted, or already expired)."""
    info = data.get("gameJoinRestriction") or {}
    if not info.get("active"):
        return None

    start_ts = _parse_time(info.get("startTime"))
    seconds: int | None = None
    duration = info.get("duration")
    if duration:
        try:
            seconds = int(float(str(duration).rstrip("s")))
        except ValueError:
            seconds = None
    if seconds is not None and start_ts is not None and start_ts + seconds <= time.time():
        return None

    private = str(info.get("privateReason") or "")
    match = _STAFF_TAG_RE.search(private)
    staff_id = int(match.group(1)) if match else None
    reason = _STAFF_TAG_RE.sub("", private).strip() or str(info.get("displayReason") or "").strip()
    return Restriction(start_ts, seconds, reason or "No reason provided", staff_id)


def _display_reason(reason: str) -> str:
    """Keep the reason compact and safe to place after an inline label."""
    value = reason.strip() or "No reason provided"
    value = re.sub(r"\s+", " ", value)
    if len(value) > MAX_SHOWN_REASON:
        value = value[: MAX_SHOWN_REASON - 1] + "…"
    return discord.utils.escape_markdown(value)


def _duration_text(seconds: int | None) -> str:
    """Return the short duration notation used in the ban details."""
    return "inf" if seconds is None else _format_seconds(seconds)


def _expires_text(seconds: int | None, expires_ts: int | None) -> str:
    """Show permanent expiry plainly and timed expiry as a relative timestamp."""
    if seconds is None:
        return "Never"
    if expires_ts is None:
        return "Unknown"
    return f"<t:{expires_ts}:R>"


def _locations_text(locations: list[str] | None) -> str:
    """e.g. 'Main & Tester'."""
    return " & ".join(locations) if locations else "None"


async def _fetch_headshot_file(
    session: aiohttp.ClientSession, user_id: int
) -> discord.File | None:
    """Download a small Roblox headshot and return it as a Discord upload.

    Using an attachment for the V2 thumbnail avoids relying on Discord to fetch
    Roblox's image URL itself. Failure to fetch an avatar does not fail the ban.
    """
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
            image_bytes = await image_response.read()

        # Roblox headshots are tiny; avoid attaching an unexpectedly large file.
        if not image_bytes or len(image_bytes) > 7_500_000:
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
) -> discord.ui.LayoutView:
    """Build the public ban confirmation or the separate moderation log entry."""
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_colour=ACCEPTED_COLOUR)
    safe_name = discord.utils.escape_markdown(roblox_name)

    details = [
        f"**Duration:** {duration_label or _duration_text(seconds)}",
        f"**Expires:** {_expires_text(seconds, expires_ts)}",
    ]

    if is_log_message:
        # The log-channel copy states the ban reason as a quoted explanation.
        intro = (
            f"Player {safe_name} (`{roblox_id}`) has been banned for:\n"
            f"> {_display_reason(reason)}"
        )
        staff_text = issued_by or "Unknown"
        date_text = f"<t:{issued_at}:f>" if issued_at is not None else "Unknown"
        content = "\n\n".join(
            [
                "# **Player Banned**\n" + intro,
                "\n".join(
                    details
                    + [
                        f"**Locations:** {_locations_text(locations)}",
                        f"**Issued by:** {staff_text} · {date_text}",
                    ]
                ),
            ]
        )
        # Log posts intentionally have no thumbnail.
        container.add_item(discord.ui.TextDisplay(content))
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

        # Leave one blank line after the announcement, then keep each label/value inline.
        public_details = details + [f"**Reason:** {_display_reason(reason)}"]
        content = "\n\n".join(
            ["# **Successfully Banned**\n" + announcement, "\n".join(public_details)]
        )
        if avatar_file is not None:
            section = discord.ui.Section(
                discord.ui.TextDisplay(content),
                accessory=discord.ui.Thumbnail(
                    media=avatar_file,
                    description=f"{roblox_name} Roblox avatar",
                ),
            )
            container.add_item(section)
        else:
            container.add_item(discord.ui.TextDisplay(content))

    view.add_item(container)
    return view


def build_status_view(
    *,
    roblox_name: str,
    roblox_id: int,
    restriction: Restriction | None,
    locations: list[str] | None = None,
) -> discord.ui.LayoutView:
    """Build the compact, text-only /fetch_ban result with a green accent."""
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
    view.add_item(container)
    return view


async def _lookup_user(session: aiohttp.ClientSession, username: str) -> dict[str, Any] | None:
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
            return None  # nothing stored for this user = not banned
        if response.status == 200:
            return parse_restriction(await response.json())
        await _raise_api_error(response, label)
    return None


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
        restriction["duration"] = f"{seconds}s"  # omitted = permanent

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
    universes: list[tuple[str, str]] = []
    for label, env_name in UNIVERSE_ENVS:
        value = os.getenv(env_name, "").strip()
        if value.isdigit():
            universes.append((label, value))
    if not api_key or not universes:
        return None
    return api_key, universes


NOT_CONFIGURED_MESSAGE = (
    "The ban API isn't configured. Set `BAN_API_KEY`, `BAN_UNIVERSE_ID_MAIN` and "
    "`BAN_UNIVERSE_ID_TESTER` in `.env`."
)


async def _send_ban_log(
    interaction: discord.Interaction,
    view_factory: Callable[[], discord.ui.LayoutView],
) -> bool:
    """Post a fresh Components V2 copy and report whether it is in the log channel."""
    if not BAN_LOGGING_CHANNEL_ID:
        return False
    if interaction.channel_id == BAN_LOGGING_CHANNEL_ID:
        return True  # the public command result itself is already in the log channel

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
        # Build a separate LayoutView instance for the log message.
        await channel.send(
            view=view_factory(),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return True
    except discord.HTTPException:
        logger.warning("Could not send to the ban logging channel", exc_info=True)
        return False



def build_game_ban_commands(
    *, manager: Any, owner_id: int
) -> tuple[app_commands.Command, app_commands.Command]:
    def may_use(user: discord.User | discord.Member, role_ids: tuple[int, ...]) -> bool:
        # Only the bot owner, or a member holding one of the roles chosen in /settings.
        if getattr(user, "id", None) == owner_id:
            return True
        return isinstance(user, discord.Member) and any(
            user.get_role(role_id) is not None for role_id in role_ids
        )

    async def fail(interaction: discord.Interaction, message: str) -> None:
        # The deferred reply is public, so remove it and send the error privately.
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass
        await interaction.followup.send(message, ephemeral=True)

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
            await interaction.response.send_message(
                "You don't have permission to use this command.",
                ephemeral=True,
            )
            return

        name = roblox_username.strip()
        reason = reason.strip()
        if not _valid_username(name):
            await interaction.response.send_message(
                f"That isn't a valid username. Use {MIN_USERNAME_LENGTH}-{MAX_USERNAME_LENGTH} "
                "characters: letters, numbers and `_` only, with no spaces.",
                ephemeral=True,
            )
            return
        if not reason:
            await interaction.response.send_message("The reason can't be blank.", ephemeral=True)
            return
        try:
            duration_label, seconds = parse_duration(duration)
        except BanError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        credentials = _credentials()
        if credentials is None:
            await interaction.response.send_message(NOT_CONFIGURED_MESSAGE, ephemeral=True)
            return
        api_key, universes = credentials

        await interaction.response.defer()

        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
            ) as session:
                user = await _lookup_user(session, name)
                if user is None:
                    await fail(
                        interaction,
                        f"I couldn't find a Roblox user named `{name}`. Check the spelling and try again.",
                    )
                    return
                roblox_name = str(user.get("name") or name)
                roblox_id = int(user["id"])

                # Do not overwrite an existing active ban; direct staff to /fetch_ban.
                # A game where they're already banned is left alone; the ban is only
                # applied to the games where they aren't.
                to_ban: list[tuple[str, str]] = []
                for label, universe_id in universes:
                    existing_restriction = await _get_restriction(
                        session,
                        api_key=api_key,
                        universe_id=universe_id,
                        label=label,
                        user_id=roblox_id,
                    )
                    if existing_restriction is None:
                        to_ban.append((label, universe_id))
                if not to_ban:
                    await fail(
                        interaction,
                        f"Player `{roblox_name}` is already banned. Use /fetch_ban to view more info.",
                    )
                    return

                banned_locations: list[str] = []
                failures: list[str] = []
                for label, universe_id in to_ban:
                    try:
                        await _apply_ban(
                            session,
                            api_key=api_key,
                            universe_id=universe_id,
                            label=label,
                            user_id=roblox_id,
                            reason=reason,
                            seconds=seconds,
                            staff_id=interaction.user.id,
                        )
                        banned_locations.append(label)
                    except BanError as exc:
                        logger.warning("Ban failed in the %s game for %s: %s", label, roblox_id, exc)
                        failures.append(str(exc))
                if not banned_locations:
                    await fail(interaction, failures[0])
                    return

                avatar_file = await _fetch_headshot_file(session, roblox_id)
        except BanError as exc:
            await fail(interaction, str(exc))
            return
        except (aiohttp.ClientError, asyncio.TimeoutError):
            logger.warning("Remote ban request failed for %s", name, exc_info=True)
            await fail(interaction, "Couldn't reach Roblox. Please try again later.")
            return
        except Exception:
            logger.exception("Unexpected error during remote ban of %s", name)
            await fail(interaction, "Something went wrong while banning that user.")
            return

        now = int(time.time())

        expires_ts = None if seconds is None else now + seconds

        def make_ban_view(
            *, show_log_notice: bool, include_avatar: bool, is_log_message: bool = False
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

        # Send the log copy first so the public confirmation only claims it was logged
        # when Discord confirms that the log-channel message was sent.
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
    async def fetch_ban(interaction: discord.Interaction, roblox_username: str) -> None:
        if not may_use(interaction.user, FETCH_BAN_ROLE_IDS):
            await interaction.response.send_message(
                "You don't have permission to use this command.",
                ephemeral=True,
            )
            return

        name = roblox_username.strip()
        if not _valid_username(name):
            await interaction.response.send_message(
                f"That isn't a valid username. Use {MIN_USERNAME_LENGTH}-{MAX_USERNAME_LENGTH} "
                "characters: letters, numbers and `_` only, with no spaces.",
                ephemeral=True,
            )
            return

        credentials = _credentials()
        if credentials is None:
            await interaction.response.send_message(NOT_CONFIGURED_MESSAGE, ephemeral=True)
            return
        api_key, universes = credentials

        await interaction.response.defer()

        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
            ) as session:
                user = await _lookup_user(session, name)
                if user is None:
                    await fail(
                        interaction,
                        f"I couldn't find a Roblox user named `{name}`. Check the spelling and try again.",
                    )
                    return
                roblox_name = str(user.get("name") or name)
                roblox_id = int(user["id"])

                banned_in: list[tuple[str, Restriction]] = []
                for label, universe_id in universes:
                    found = await _get_restriction(
                        session,
                        api_key=api_key,
                        universe_id=universe_id,
                        label=label,
                        user_id=roblox_id,
                    )
                    if found is not None:
                        banned_in.append((label, found))
        except BanError as exc:
            await fail(interaction, str(exc))
            return
        except (aiohttp.ClientError, asyncio.TimeoutError):
            logger.warning("Ban lookup failed for %s", name, exc_info=True)
            await fail(interaction, "Couldn't reach Roblox. Please try again later.")
            return
        except Exception:
            logger.exception("Unexpected error during ban lookup of %s", name)
            await fail(interaction, "Something went wrong while looking up that user.")
            return

        view = build_status_view(
            roblox_name=roblox_name,
            roblox_id=roblox_id,
            # Ban details come from the first game they're banned in (Main before Tester).
            restriction=banned_in[0][1] if banned_in else None,
            locations=[label for label, _ in banned_in],
        )
        await interaction.followup.send(
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    return remote_ban, fetch_ban
