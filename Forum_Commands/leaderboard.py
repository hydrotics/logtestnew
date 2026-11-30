from __future__ import annotations

import asyncio
import heapq
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import discord
from discord import app_commands

import group_scan
from settings import CONFIG

logger = logging.getLogger("discord-log-bot.leaderboard")

TOP_N = 5
DERANK_CHANNEL_ID = int(CONFIG["derank_check"]["leaderboard_channel_id"])
REVIEW_LOOKBACK_DAYS = 3
PROGRESS_EDIT_INTERVAL = 15.0
SCAN_TIMEOUT_SECONDS = 13 * 60
BAR_WIDTH = 20

_REVIEW_RE = re.compile(r"\*\*Status:\*\*\s*(Accepted|Denied) by <@!?(\d+)>\s*[·\u00b7]\s*<t:(\d+)")
_INFORMATION_RE = re.compile(r"(?im)^\s*(?:\*\*)?(?:request\s+)?information(?:\*\*)?\s*:")
_DERANK_RE = re.compile(r"\bDeranked by\s*<@!?(\d+)>")
_MENTION_RE = re.compile(r"<@!?(\d+)>")
_MARKDOWN_RE = re.compile(r"[*_`~]")

Counts = dict[int, int]
Parser = Callable[[list[dict[str, Any]]], tuple[int, int] | None]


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
    month_start_ts: int,
    month_end_ts: int,
    accepted_only: bool,
    creation_only: bool,
) -> Parser:
    def parse(embeds: list[dict[str, Any]]) -> tuple[int, int] | None:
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


def _parse_derank(embeds: list[dict[str, Any]]) -> tuple[int, int] | None:
    content = _embed_text(embeds)
    match = _DERANK_RE.search(content) if content else None
    if match is None:
        return None
    members = set(_MENTION_RE.findall(content[:match.start()]))
    return (int(match.group(1)), len(members)) if members else None


class ScanError(Exception):
    pass


class AccessError(ScanError):
    pass


class _Progress:
    def __init__(self) -> None:
        self.total = 0.0
        self.done = 0.0

    def reset(self) -> None:
        self.total = self.done = 0.0

    def add_total(self, amount: float) -> None:
        self.total += amount

    def add_done(self, amount: float) -> None:
        self.done += amount

    def fraction(self) -> float:
        return max(0.0, min(1.0, self.done / self.total)) if self.total else 0.0


class _Tally:
    def __init__(self) -> None:
        self.counts: Counts = {}
        self.total = 0

    def add(self, staff_id: int, amount: int) -> None:
        self.counts[staff_id] = self.counts.get(staff_id, 0) + amount
        self.total += amount


async def _scan_channel(
    channel: discord.TextChannel | discord.Thread,
    bot_id: int,
    *,
    start: datetime,
    end: datetime,
    parse: Parser,
    progress: _Progress,
    label: str,
) -> tuple[Counts, int]:
    started = time.perf_counter()
    end = min(end, datetime.now(timezone.utc))
    tally = _Tally()

    if start < end:
        start_id = discord.utils.time_snowflake(start)
        end_id = discord.utils.time_snowflake(end)
        span = max(1, end_id - start_id)
        advanced = 0
        progress.add_total(span)
        try:
            async for message in channel.history(limit=None, after=discord.Object(id=start_id - 1), oldest_first=True):
                message_id = message.id
                position = min(span, max(0, message_id - start_id))
                if position > advanced:
                    progress.add_done(position - advanced)
                    advanced = position
                if message.author.id != bot_id or not message.embeds:
                    continue
                result = parse([embed.to_dict() for embed in message.embeds])
                if result is not None:
                    tally.add(*result)
        except (discord.Forbidden, discord.NotFound) as exc:
            raise AccessError("I need View Channel and Read Message History in that channel.") from exc
        except discord.HTTPException as exc:
            logger.warning("Discord history request failed for %s: %s", label, exc)
            raise ScanError("Discord couldn't read this channel. Try again shortly.") from exc
        progress.add_done(span - advanced)

    logger.info("Leaderboard scan %s: %d counted, %.1fs", label, tally.total, time.perf_counter() - started)
    return tally.counts, tally.total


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


def _percent(fraction: float, *, done: bool) -> int:
    return 100 if done else min(99, max(0, int(fraction * 100)))


def _bar(percent: int) -> str:
    filled = round(BAR_WIDTH * percent / 100)
    return "█" * filled + "░" * (BAR_WIDTH - filled)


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

        ticker: asyncio.Task[None] | None = None
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            bot_id = interaction.client.user.id if interaction.client.user else 0
            month_start, next_month = _month_bounds()
            month_start_ts = int(month_start.timestamp())
            month_end_ts = int(next_month.timestamp())
            review_start = month_start - timedelta(days=REVIEW_LOOKBACK_DAYS)
            no_mentions = discord.AllowedMentions.none()
            titles = ("Creation Reviews", "Booster Rank Requests", "Booster Deranks")
            channels = (creation_channel, booster_channel, roleshift_channel)
            parsers: tuple[Parser, ...] = (
                _make_review_parser(
                    month_start_ts=month_start_ts,
                    month_end_ts=month_end_ts,
                    accepted_only=False,
                    creation_only=True,
                ),
                _make_review_parser(
                    month_start_ts=month_start_ts,
                    month_end_ts=month_end_ts,
                    accepted_only=True,
                    creation_only=False,
                ),
                _parse_derank,
            )
            starts = (review_start, review_start, month_start)
            view = LeaderboardView(titles, month_start, next_month)
            progresses = [_Progress() for _ in titles]

            def render_loading() -> str:
                fractions: list[float] = []
                lines: list[str] = []
                for index, title in enumerate(titles):
                    if channels[index] is None:
                        continue
                    state = view.results[index]
                    done = state is not None
                    fraction = 1.0 if done else progresses[index].fraction()
                    fractions.append(fraction)
                    if isinstance(state, str):
                        status = "failed"
                    elif done:
                        status = "done"
                    else:
                        status = f"{_percent(fraction, done=False)}%"
                    lines.append(f"{title}: {status}")
                overall = sum(fractions) / len(fractions) if fractions else 0.0
                complete = all(view.results[i] is not None for i, channel in enumerate(channels) if channel is not None)
                percent = _percent(overall, done=complete)
                return f"# Staff Leaderboard\n\n`{_bar(percent)}` {percent}%\n\n" + "\n".join(lines)

            async def safe_edit(**kwargs: Any) -> None:
                try:
                    await interaction.edit_original_response(allowed_mentions=no_mentions, **kwargs)
                except discord.HTTPException:
                    logger.exception("Could not update leaderboard message")

            await safe_edit(content=render_loading())

            async def run_ticker() -> None:
                last = ""
                while True:
                    await asyncio.sleep(PROGRESS_EDIT_INTERVAL)
                    content = render_loading()
                    if content != last:
                        last = content
                        await safe_edit(content=content)

            ticker = asyncio.create_task(run_ticker())

            async def run_board(index: int) -> None:
                channel = channels[index]
                if channel is None:
                    view.results[index] = "Channel not configured. Check `/settings`."
                    return
                try:
                    counts, total = await _scan_channel(
                        channel,
                        bot_id,
                        start=starts[index],
                        end=next_month,
                        parse=parsers[index],
                        progress=progresses[index],
                        label=titles[index],
                    )
                    view.results[index] = (_top(counts), total)
                except ScanError as exc:
                    view.results[index] = str(exc)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Unexpected leaderboard error: %s", titles[index])
                    view.results[index] = "Something went wrong scanning this channel."

            try:
                await asyncio.wait_for(
                    asyncio.gather(*(run_board(index) for index in range(len(titles)))),
                    timeout=SCAN_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                for index, state in enumerate(view.results):
                    if state is None and channels[index] is not None:
                        view.results[index] = "Scan took too long and was stopped. Try again when the channel is quieter."

            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)
            ticker = None
            await safe_edit(content=view.render_content(), view=view)
        finally:
            if ticker is not None:
                ticker.cancel()
                await asyncio.gather(ticker, return_exceptions=True)
            lock.release()

    return leaderboard
