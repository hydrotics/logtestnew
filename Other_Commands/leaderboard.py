from __future__ import annotations

import asyncio
import heapq
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable

import discord
from discord import app_commands

from Other_Commands import group_scan
from settings import CONFIG

logger = logging.getLogger("discord-log-bot.leaderboard")

TOP_N = 5
DERANK_CHANNEL_ID = int(CONFIG["derank_check"]["leaderboard_channel_id"])
SCAN_TIMEOUT_SECONDS = 13 * 60

_REVIEW_RE = re.compile(r"\*\*Status:\*\*\s*(Accepted|Denied) by <@!?(\d+)>\s*[·\u00b7]\s*<t:(\d+)")
_INFORMATION_RE = re.compile(r"(?im)^\s*(?:\*\*)?(?:request\s+)?information(?:\*\*)?\s*:")
_DERANK_RE = re.compile(
    r"\*\*Status:\*\*\s*Deranked by\s*<@!?(\d+)>\s*[·\u00b7]\s*<t:(\d+)"
)
_MENTION_RE = re.compile(r"<@!?(\d+)>")
_MARKDOWN_RE = re.compile(r"[*_`~]")

Counts = dict[int, int]
Parser = Callable[[discord.Message], tuple[int, int] | None]


def _month_bounds() -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + (start.month == 12), month=1 if start.month == 12 else start.month + 1)
    return start, end


def _embed_text(embeds: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for embed in embeds:
        parts.extend((embed.get("title") or "", embed.get("description") or ""))
        parts.append((embed.get("author") or {}).get("name") or "")
        parts.append((embed.get("footer") or {}).get("text") or "")
        for field in embed.get("fields") or []:
            parts.extend((field.get("name") or "", field.get("value") or ""))
    return "\n".join(parts)


def _sent_during(message: discord.Message, start: datetime, end: datetime) -> bool:
    created_at = message.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return start <= created_at < end


def _has_button(
    message: discord.Message,
    *,
    custom_id_prefix: str,
    style: discord.ButtonStyle,
) -> bool:
    for row in message.components:
        for component in getattr(row, "children", ()):
            custom_id = getattr(component, "custom_id", "") or ""
            if (
                custom_id.startswith(f"{custom_id_prefix}:")
                and getattr(component, "style", None) == style
            ):
                return True
    return False


def _has_creation_information(embeds: list[dict[str, Any]]) -> bool:
    for embed in embeds:
        for field in embed.get("fields") or []:
            name = _MARKDOWN_RE.sub("", field.get("name") or "").strip().casefold()
            value = (field.get("value") or "").strip()
            if name in ("information", "request information") and value:
                return True
            if value and _INFORMATION_RE.search(value):
                return True
        description = embed.get("description") or ""
        if description and _INFORMATION_RE.search(description):
            return True
    return False


def _make_review_parser(
    *,
    message_start: datetime,
    message_end: datetime,
    month_start_ts: int,
    month_end_ts: int,
    accepted_only: bool,
    creation_only: bool,
) -> Parser:
    def parse(message: discord.Message) -> tuple[int, int] | None:
        if not _sent_during(message, message_start, message_end):
            return None
        if not creation_only and not _has_button(
            message,
            custom_id_prefix=group_scan.RANK_BUTTON_ID,
            style=discord.ButtonStyle.success,
        ):
            return None
        embeds = [embed.to_dict() for embed in message.embeds]
        if creation_only != _has_creation_information(embeds):
            return None
        match = _REVIEW_RE.search(_embed_text(embeds))
        if match is None or (accepted_only and match.group(1) != "Accepted"):
            return None
        reviewed_at = int(match.group(3))
        if not month_start_ts <= reviewed_at < month_end_ts:
            return None
        return int(match.group(2)), 1

    return parse


def _make_derank_parser(message_start: datetime, message_end: datetime) -> Parser:
    month_start_ts = int(message_start.timestamp())
    month_end_ts = int(message_end.timestamp())

    def parse(message: discord.Message) -> tuple[int, int] | None:
        if not _sent_during(message, message_start, message_end):
            return None
        if not _has_button(
            message,
            custom_id_prefix=group_scan.DERANK_BUTTON_ID,
            style=discord.ButtonStyle.danger,
        ):
            return None
        content = _embed_text([embed.to_dict() for embed in message.embeds])
        match = _DERANK_RE.search(content)
        if match is None or not month_start_ts <= int(match.group(2)) < month_end_ts:
            return None
        members = set(_MENTION_RE.findall(content[:match.start()]))
        return (int(match.group(1)), len(members)) if members else None

    return parse


async def _scan_channel_many(
    channel: discord.TextChannel | discord.Thread,
    bot_id: int,
    *,
    start: datetime,
    end: datetime,
    parsers: tuple[Parser, ...],
    labels: tuple[str, ...],
) -> list[tuple[Counts, int]]:
    started = time.perf_counter()
    end = min(end, datetime.now(timezone.utc))
    tallies = [_Tally() for _ in parsers]

    if start < end:
        start_id = discord.utils.time_snowflake(start)
        try:
            async for message in channel.history(
                limit=None,
                after=discord.Object(id=start_id - 1),
                oldest_first=True,
            ):
                if message.author.id != bot_id or not message.embeds:
                    continue
                for tally, parse in zip(tallies, parsers):
                    result = parse(message)
                    if result is not None:
                        tally.add(*result)
        except (discord.Forbidden, discord.NotFound) as exc:
            raise AccessError("I need View Channel and Read Message History in that channel.") from exc
        except discord.HTTPException as exc:
            logger.warning("Discord history request failed for %s: %s", ", ".join(labels), exc)
            raise ScanError("Discord couldn't read this channel. Try again shortly.") from exc

    results = [(tally.counts, tally.total) for tally in tallies]
    logger.info(
        "Leaderboard scan %s: %s; %.1fs",
        ", ".join(labels),
        ", ".join(str(tally.total) for tally in tallies),
        time.perf_counter() - started,
    )
    return results


async def _scan_channel(
    channel: discord.TextChannel | discord.Thread,
    bot_id: int,
    *,
    start: datetime,
    end: datetime,
    parse: Parser,
    label: str,
) -> tuple[Counts, int]:
    return (
        await _scan_channel_many(
            channel,
            bot_id,
            start=start,
            end=end,
            parsers=(parse,),
            labels=(label,),
        )
    )[0]


class ScanError(Exception):
    pass


class AccessError(ScanError):
    pass


class _Tally:
    def __init__(self) -> None:
        self.counts: Counts = {}
        self.total = 0

    def add(self, staff_id: int, amount: int) -> None:
        self.counts[staff_id] = self.counts.get(staff_id, 0) + amount
        self.total += amount


def _top(counts: Counts) -> list[tuple[int, int]]:
    return heapq.nlargest(TOP_N, counts.items(), key=lambda item: (item[1], -item[0]))


def _board_text(title: str, rows: list[tuple[int, int]], total: int) -> str:
    header = f"## {title}"
    if not rows:
        return f"{header}\n\n*Nothing yet this month.*"
    lines = [
        f"{index}. <@{staff_id}> · {round(count * 100 / total) if total else 0}% · {count}/{total} done"
        for index, (staff_id, count) in enumerate(rows, 1)
    ]
    return header + "\n\n" + "\n".join(lines)


class LeaderboardView(discord.ui.View):
    def __init__(self, titles: tuple[str, ...], month_start: datetime, next_month: datetime) -> None:
        super().__init__(timeout=900)
        self.titles = titles
        self.results: list[Any] = [None] * len(titles)
        self.month_start = month_start
        self.next_month = next_month
        self.page = 0

    def render_content(self) -> str:
        title = self.titles[self.page]
        state = self.results[self.page]
        if state is None:
            board = f"## {title}\n\n*No data.*"
        elif isinstance(state, str):
            board = f"## {title}\n\n*{state}*"
        else:
            rows, total = state
            board = _board_text(title, rows, total)
        month_info = f"*{self.month_start.strftime('%B %Y')} · Resets <t:{int(self.next_month.timestamp())}:R>*"
        return f"# Staff Leaderboard\n{month_info}\n\n{board}\n\n*Category {self.page + 1}/{len(self.titles)}*"

    @discord.ui.button(label=">", style=discord.ButtonStyle.secondary)
    async def next_category(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = (self.page + 1) % len(self.titles)
        await interaction.response.edit_message(
            content=self.render_content(),
            view=self,
            allowed_mentions=discord.AllowedMentions.none(),
        )


def build_leaderboard_command(*, manager: Any, owner_id: int) -> app_commands.Command:
    lock = asyncio.Lock()

    async def reply(interaction: discord.Interaction, message: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    def text_channel(guild: discord.Guild, channel_id: int) -> discord.TextChannel | None:
        channel = guild.get_channel(channel_id) if channel_id else None
        return channel if isinstance(channel, discord.TextChannel) else None

    def log_channel(guild: discord.Guild, channel_id: int) -> discord.TextChannel | discord.Thread | None:
        channel = guild.get_channel_or_thread(channel_id) if channel_id else None
        return channel if isinstance(channel, (discord.TextChannel, discord.Thread)) else None

    @app_commands.command(
        name="leaderboard",
        description="Top staff this month for creation reviews, booster ranks and deranks.",
    )
    @app_commands.guild_only()
    async def leaderboard(interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await reply(interaction, "Run this command inside the server.")
            return

        creation_channel = text_channel(guild, int(getattr(manager, "creation_approve_channel_id", 0) or 0))
        booster_channel = text_channel(guild, int(group_scan.BOOSTER_RANK or 0))
        roleshift_channel = log_channel(guild, DERANK_CHANNEL_ID)
        if creation_channel is None and booster_channel is None and roleshift_channel is None:
            await reply(
                interaction,
                "None of the creation approval, booster rank or roleshift channels are configured. Check `/settings`.",
            )
            return

        if lock.locked():
            await reply(interaction, "A leaderboard scan is already running. Try again in a moment.")
            return
        await lock.acquire()

        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            bot_id = interaction.client.user.id if interaction.client.user else 0
            month_start, next_month = _month_bounds()
            month_start_ts = int(month_start.timestamp())
            month_end_ts = int(next_month.timestamp())
            no_mentions = discord.AllowedMentions.none()
            titles = ("Creation Reviews", "Booster Rank Requests", "Booster Deranks")
            channels = (
                creation_channel,
                booster_channel,
                booster_channel or roleshift_channel,
            )
            parsers: tuple[Parser, ...] = (
                _make_review_parser(
                    message_start=month_start,
                    message_end=next_month,
                    month_start_ts=month_start_ts,
                    month_end_ts=month_end_ts,
                    accepted_only=False,
                    creation_only=True,
                ),
                _make_review_parser(
                    message_start=month_start,
                    message_end=next_month,
                    month_start_ts=month_start_ts,
                    month_end_ts=month_end_ts,
                    accepted_only=True,
                    creation_only=False,
                ),
                _make_derank_parser(month_start, next_month),
            )
            starts = (month_start, month_start, month_start)
            view = LeaderboardView(titles, month_start, next_month)

            async def safe_edit(**kwargs: Any) -> None:
                try:
                    await interaction.edit_original_response(allowed_mentions=no_mentions, **kwargs)
                except discord.HTTPException:
                    logger.exception("Could not update leaderboard message")

            async def run_board(index: int) -> None:
                channel = channels[index]
                if channel is None:
                    view.results[index] = "Channel not configured. Check `/settings`."
                    return
                shared_booster_channel = (
                    channels[1] is not None
                    and channels[2] is not None
                    and channels[1].id == channels[2].id
                )
                if shared_booster_channel and index == 2:
                    return
                result_indices = (
                    (1, 2) if shared_booster_channel and index == 1 else (index,)
                )
                try:
                    if shared_booster_channel and index == 1:
                        results = await _scan_channel_many(
                            channel,
                            bot_id,
                            start=starts[index],
                            end=next_month,
                            parsers=(parsers[1], parsers[2]),
                            labels=(titles[1], titles[2]),
                        )
                        for result_index, (counts, total) in zip((1, 2), results):
                            view.results[result_index] = (_top(counts), total)
                        return
                    counts, total = await _scan_channel(
                        channel,
                        bot_id,
                        start=starts[index],
                        end=next_month,
                        parse=parsers[index],
                        label=titles[index],
                    )
                    view.results[index] = (_top(counts), total)
                except ScanError as exc:
                    for result_index in result_indices:
                        view.results[result_index] = str(exc)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Unexpected leaderboard error: %s", titles[index])
                    for result_index in result_indices:
                        view.results[result_index] = "Something went wrong scanning this channel."

            try:
                await asyncio.wait_for(
                    asyncio.gather(*(run_board(index) for index in range(len(titles)))),
                    timeout=SCAN_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                for index, state in enumerate(view.results):
                    if state is None and channels[index] is not None:
                        view.results[index] = "Scan took too long and was stopped. Try again when the channel is quieter."

            await safe_edit(content=view.render_content(), view=view)
        finally:
            lock.release()

    return leaderboard
