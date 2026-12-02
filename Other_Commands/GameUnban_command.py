from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import aiohttp
import discord
from discord import app_commands

from Other_Commands import GameBan_command as game_ban
from settings import CONFIG

logger = logging.getLogger("discord-log-bot.game-unban")

REMOTE_UNBAN_ROLE_IDS: tuple[int, ...] = game_ban._role_ids(
    CONFIG["game_ban"].get("remote_unban_access")
)

def get_remote_unban_settings() -> tuple[int, ...]:
    return REMOTE_UNBAN_ROLE_IDS

def apply_remote_unban_settings(role_ids: Any) -> None:
    global REMOTE_UNBAN_ROLE_IDS
    REMOTE_UNBAN_ROLE_IDS = game_ban._role_ids(role_ids)

async def _apply_unban(
    session: aiohttp.ClientSession,
    *,
    api_key: str,
    universe_id: str,
    label: str,
    user_id: int,
    staff_id: int,
    reason: str,
) -> None:
    restriction: dict[str, Any] = {"active": False}
    # Always tag the staff member so the moderation history can show who unbanned,
    # even when no reason was given.
    tag = f" [staff:{staff_id}]"
    if reason:
        restriction["privateReason"] = (
            reason[: game_ban.MAX_PRIVATE_REASON - len(tag)] + tag
        )
        restriction["displayReason"] = reason[: game_ban.MAX_DISPLAY_REASON]
    else:
        restriction["privateReason"] = tag.strip()

    async with session.patch(
        game_ban.OPEN_CLOUD_RESTRICTION_URL.format(
            universe_id=universe_id,
            user_id=user_id,
        ),
        headers={"x-api-key": api_key, "Content-Type": "application/json"},
        json={"gameJoinRestriction": restriction},
    ) as response:
        if response.status == 200:
            return
        await game_ban._raise_api_error(response, label)

def build_game_unban_command(*, owner_id: int) -> app_commands.Command:
    def may_use(user: discord.User | discord.Member) -> bool:
        if getattr(user, "id", None) == owner_id:
            return True
        return isinstance(user, discord.Member) and any(
            user.get_role(role_id) is not None for role_id in REMOTE_UNBAN_ROLE_IDS
        )

    @app_commands.command(
        name="remote_unban",
        description="Unban a user from the game using discord",
    )
    @app_commands.describe(
        username="The Roblox username to unban",
        reason="Optional reason for the unban",
    )
    @app_commands.guild_only()
    async def remote_unban(
        interaction: discord.Interaction,
        username: str,
        reason: str | None = None,
    ) -> None:
        if not may_use(interaction.user):
            await game_ban._reject(interaction, game_ban._NO_PERMISSION)
            return

        name = username.strip()
        reason = (reason or "").strip()
        if not game_ban._valid_username(name):
            await game_ban._reject(interaction, game_ban._BAD_USERNAME)
            return

        credentials = game_ban._credentials()
        if credentials is None:
            await game_ban._reject(interaction, game_ban.NOT_CONFIGURED_MESSAGE)
            return
        api_key, universes = credentials

        await interaction.response.defer()

        async def work(
            session: aiohttp.ClientSession,
            roblox_name: str,
            roblox_id: int,
        ) -> tuple[list[str], list[str], discord.File | None]:
            existing = await game_ban._get_restrictions(
                session,
                api_key=api_key,
                universes=universes,
                user_id=roblox_id,
            )
            to_unban = [
                pair
                for pair, found in zip(universes, existing)
                if found is not None
            ]
            if not to_unban:
                raise game_ban.BanError(
                    f"Player `{roblox_name}` is not currently banned."
                )

            outcomes = await asyncio.gather(
                *(
                    _apply_unban(
                        session,
                        api_key=api_key,
                        universe_id=universe_id,
                        label=label,
                        user_id=roblox_id,
                        staff_id=interaction.user.id,
                        reason=reason,
                    )
                    for label, universe_id in to_unban
                ),
                return_exceptions=True,
            )

            unbanned_locations: list[str] = []
            failures: list[str] = []
            for (label, _), outcome in zip(to_unban, outcomes):
                if isinstance(outcome, game_ban.BanError):
                    logger.warning(
                        "Unban failed in the %s game for %s: %s",
                        label,
                        roblox_id,
                        outcome,
                    )
                    failures.append(str(outcome))
                elif isinstance(outcome, BaseException):
                    raise outcome
                else:
                    unbanned_locations.append(label)

            if not unbanned_locations:
                raise game_ban.BanError(failures[0])

            return (
                unbanned_locations,
                failures,
                await game_ban._fetch_headshot_file(session, roblox_id),
            )

        outcome = await game_ban._lookup_and_run(
            interaction,
            name,
            work,
            warn_text="Remote unban request failed",
            unexpected_text="remote unban",
            generic_message="Something went wrong while unbanning that user.",
        )
        if outcome is None:
            return

        roblox_name, roblox_id, (unbanned_locations, failures, avatar_file) = outcome
        now = int(time.time())

        def make_unban_view(
            *,
            show_log_notice: bool,
            include_avatar: bool,
            is_log_message: bool = False,
        ) -> discord.ui.LayoutView:
            return game_ban.build_ban_view(
                roblox_name=roblox_name,
                roblox_id=roblox_id,
                duration_label="",
                seconds=None,
                expires_ts=None,
                reason=reason,
                show_log_notice=show_log_notice,
                is_log_message=is_log_message,
                issued_by=interaction.user.mention,
                issued_at=now,
                avatar_file=avatar_file if include_avatar else None,
                locations=unbanned_locations,
                is_unban=True,
            )

        logged = await game_ban._send_ban_log(
            interaction,
            lambda: make_unban_view(
                show_log_notice=True,
                include_avatar=False,
                is_log_message=True,
            ),
        )
        await interaction.followup.send(
            view=make_unban_view(show_log_notice=logged, include_avatar=True),
            files=[avatar_file] if avatar_file is not None else [],
            allowed_mentions=discord.AllowedMentions.none(),
        )

        if failures:
            await interaction.followup.send(
                "The unban was applied, but not in every game:\n" + "\n".join(failures),
                ephemeral=True,
            )

    return remote_unban
