from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Callable

import discord
from discord import app_commands

logger = logging.getLogger("discord-log-bot.settings")

ApplyMainSettings = Callable[[int, int], None]
ApplyForumSettings = Callable[[int, int, bool, int, int], None]
ApplyCreationSettings = Callable[[int, int], None]
ApplyBoosterSettings = Callable[[int, int, int], None]
GetBoosterSettings = Callable[[], tuple[int, int, int]]
ApplyGroupRankSettings = Callable[[int, int, int, int, str, str, str], None]
GetGroupRankSettings = Callable[[], tuple[int, int, int, int, str, str, str]]
ApplyGameBanSettings = Callable[[list[int], list[int]], None]
GetGameBanSettings = Callable[[], tuple[tuple[int, ...], tuple[int, ...]]]
ApplyRemoteUnbanSettings = Callable[[list[int]], None]
GetRemoteUnbanSettings = Callable[[], tuple[int, ...]]
ApplyRoleMentionSettings = Callable[[list[int]], None]
GetRoleMentionSettings = Callable[[], tuple[int, ...]]

CONFIG_PATH = Path(
    os.getenv("BOT_CONFIG_PATH") or Path(__file__).resolve().with_name("config.json")
)
_HEX_COLOUR_RE = re.compile(r"#?[0-9a-fA-F]{6}")
_ANY_TYPE_KEYS = {("roblox_group", "group_role")}
_GAME_BAN_ROLE_LIST_KEYS = {
    "remote_ban_access",
    "fetch_ban_access",
    "remote_unban_access",
}


def _is_colour_key(section: str, key: str) -> bool:
    return section == "colours" or key.endswith("_colour")


def _check_value(section: str, key: str, value: Any) -> None:
    """Raise a clear error for a value that can't be used."""
    problem: str | None = None
    if key in _GAME_BAN_ROLE_LIST_KEYS and section == "game_ban":
        if not isinstance(value, list) or any(
            isinstance(role_id, bool)
            or not isinstance(role_id, int)
            or role_id <= 0
            for role_id in value
        ):
            problem = "must be a list of positive Discord role IDs"
    elif (section, key) in _ANY_TYPE_KEYS:
        if isinstance(value, bool) or not isinstance(value, (str, int, list)):
            problem = "must be a number, text, or a list"
    elif _is_colour_key(section, key):
        if not (isinstance(value, str) and _HEX_COLOUR_RE.fullmatch(value.strip())):
            problem = 'must be a hex colour like "#242429"'
    elif key.endswith("_id"):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            problem = "must be a whole number, 0 or higher"
    elif key == "auto_create_enabled":
        if not isinstance(value, bool):
            problem = "must be true or false"
    elif isinstance(value, bool) or not isinstance(value, (str, int, float, list)):
        problem = "must be text, a number, or a list"
    if problem:
        raise RuntimeError(
            f"config.json defaults.{section}.{key} {problem} (got {value!r})."
        )


def _load_config() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"Config file not found: {CONFIG_PATH}") from exc
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Could not read {CONFIG_PATH}: {exc}") from exc

    defaults = raw.get("defaults") if isinstance(raw, dict) else None
    if not isinstance(defaults, dict):
        raise RuntimeError(f'{CONFIG_PATH} needs a "defaults" section.')

    merged: dict[str, dict[str, Any]] = {}
    for section, values in defaults.items():
        if section.startswith("_"):
            continue
        if not isinstance(values, dict):
            raise RuntimeError(f"config.json defaults.{section} must be an object.")
        merged[section] = {}
        for key, value in values.items():
            if key.startswith("_"):
                continue
            _check_value(section, key, value)
            if _is_colour_key(section, key):
                value = int(str(value).strip().lstrip("#"), 16)
            merged[section][key] = value
    return merged


CONFIG = _load_config()
UI_TIMEOUT = float(CONFIG["bot"]["ui_timeout_seconds"])
DEFAULT_EMBED_COLOUR = int(CONFIG["colours"]["fallback_embed"])

DEFAULT_SETTINGS = {
    name: dict(CONFIG[name])
    for name in (
        "main",
        "forum",
        "creation",
        "booster",
        "booster_group_rank",
        "game_ban",
    )
}

# Keep the bot-wide configuration in one place. DEFAULT_SETTINGS remains
# available with its original shape for compatibility with existing imports.
BOT_SETTINGS = CONFIG["bot"]


def _build_runtime_defaults() -> dict[str, int | str | bool]:
    """Read and validate the settings consumed during bot startup."""
    try:
        group_name = str(CONFIG["booster_group_rank"]["group_name"]).strip()
        roleshift_from = str(CONFIG["booster_group_rank"]["roleshift_from"]).strip()
        roleshift_to = str(CONFIG["booster_group_rank"]["roleshift_to"]).strip()
        embed_colour_value = int(CONFIG["main"]["embed_colour"])

        if not group_name or not roleshift_from or not roleshift_to:
            raise ValueError("booster_group_rank text values cannot be blank")
        if not 0 <= embed_colour_value <= 0xFFFFFF:
            raise ValueError("main.embed_colour must be a six-digit hex colour")

        return {
            "forum_channel_id": int(CONFIG["forum"]["forum_channel_id"]),
            "staff_role_id": int(CONFIG["main"]["staff_role_id"]),
            "forum_manager_role_id": int(CONFIG["forum"]["forum_manager_role_id"]),
            "target_role_id": int(CONFIG["forum"]["target_role_id"]),
            "guild_id": int(CONFIG["forum"]["guild_id"]),
            "creation_prompt_channel_id": int(
                CONFIG["creation"]["creation_prompt_channel_id"]
            ),
            "creation_approve_channel_id": int(
                CONFIG["creation"]["creation_approve_channel_id"]
            ),
            "booster_role_id": int(CONFIG["booster"]["booster_role_id"]),
            "staff_team_role_id": int(CONFIG["booster"]["staff_team_role_id"]),
            "reveal_archive_channel_id": int(
                CONFIG["booster"]["reveal_archive_channel_id"]
            ),
            "group_rank_booster_role_id": int(
                CONFIG["booster_group_rank"]["booster_role_id"]
            ),
            "group_rank_username_channel_id": int(
                CONFIG["booster_group_rank"]["username_channel_id"]
            ),
            "group_rank_channel_id": int(
                CONFIG["booster_group_rank"]["booster_rank_channel_id"]
            ),
            "roleshift_channel_id": int(
                CONFIG["booster_group_rank"]["roleshift_channel_id"]
            ),
            "group_name": group_name,
            "roleshift_from": roleshift_from,
            "roleshift_to": roleshift_to,
            "embed_colour_value": embed_colour_value,
            "auto_create_enabled": bool(CONFIG["forum"]["auto_create_enabled"]),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(
            f"{CONFIG_PATH} contains a missing or invalid startup setting: {exc}"
        ) from exc


# Normalised startup values are consumed by main.py instead of repeating
# conversions and validation there.
DEFAULT_RUNTIME_SETTINGS = _build_runtime_defaults()


def is_main_staff_or_owner(user: Any, *, manager: Any, owner_id: int) -> bool:
    if getattr(user, "id", None) == owner_id:
        return True
    role_id = int(getattr(manager, "staff_role_id", 0) or 0)
    return (
        bool(role_id)
        and isinstance(user, discord.Member)
        and user.get_role(role_id) is not None
    )


def build_settings_command(
    *,
    owner_id: int,
    manager: Any,
    apply_main_settings: ApplyMainSettings,
    apply_forum_settings: ApplyForumSettings,
    apply_creation_settings: ApplyCreationSettings,
    apply_booster_settings: ApplyBoosterSettings,
    get_booster_settings: GetBoosterSettings,
    apply_group_rank_settings: ApplyGroupRankSettings,
    get_group_rank_settings: GetGroupRankSettings,
    apply_game_ban_settings: ApplyGameBanSettings,
    get_game_ban_settings: GetGameBanSettings,
    apply_remote_unban_settings: ApplyRemoteUnbanSettings | None = None,
    get_remote_unban_settings: GetRemoteUnbanSettings | None = None,
    apply_role_mention_settings: ApplyRoleMentionSettings | None = None,
    get_role_mention_settings: GetRoleMentionSettings | None = None,
) -> app_commands.Command:
    async def reply(interaction: discord.Interaction, message: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    def _has_role(user: Any, role_id: int) -> bool:
        return (
            bool(role_id)
            and isinstance(user, discord.Member)
            and any(role.id == role_id for role in user.roles)
        )

    def is_main_staff(user: Any) -> bool:
        return _has_role(user, int(getattr(manager, "staff_role_id", 0) or 0))

    def is_booster_staff(user: Any) -> bool:
        return _has_role(user, int(get_booster_settings()[1] or 0))

    def is_forum_manager(user: Any) -> bool:
        return _has_role(user, int(getattr(manager, "forum_manager_role_id", 0) or 0))

    def can_use_general_settings(user: Any) -> bool:
        return user.id == owner_id or is_main_staff(user) or is_booster_staff(user)

    # Forum settings are restricted to the bot owner and forum manager role.
    # Having the booster staff role alone does NOT grant forum config access.
    def can_use_forum_config(user: Any) -> bool:
        return user.id == owner_id or is_forum_manager(user)

    def can_use_settings(user: Any) -> bool:
        return can_use_general_settings(user) or can_use_forum_config(user)

    def can_use_booster_config(user: Any) -> bool:
        return user.id == owner_id or is_booster_staff(user)

    def can_manage_group_rank(user: Any) -> bool:
        return is_main_staff_or_owner(user, manager=manager, owner_id=owner_id)

    def can_manage_game_ban(user: Any) -> bool:
        return getattr(user, "id", None) == owner_id

    async def validate_submit_context(
        interaction: discord.Interaction,
        allowed: Callable[[Any], bool] | None = None,
    ) -> bool:
        if not (allowed or can_use_general_settings)(interaction.user):
            await reply(interaction, "You don't have permission to change settings.")
            return False
        if interaction.guild is None:
            await reply(
                interaction,
                "Run this command inside the server you want to configure.",
            )
            return False
        if manager.job.running or manager.lock.locked():
            await reply(
                interaction,
                "Settings cannot be changed while a logging job is running. "
                "Try again when it finishes.",
            )
            return False
        return True

    class MainConfigModal(discord.ui.Modal, title="Main Config"):
        staff_role = discord.ui.Label(
            text="Staff role",
            description="Can run all commands except booster commands.",
            component=discord.ui.RoleSelect(
                placeholder="Select a staff role (optional)",
                min_values=0,
                max_values=1,
                required=False,
            ),
        )
        embed_colour_field = discord.ui.Label(
            text="Global embed colour",
            description="Enter a hex colour, for example #242429.",
            component=discord.ui.TextInput(
                style=discord.TextStyle.short,
                min_length=6,
                max_length=7,
                required=True,
                placeholder="#242429",
            ),
        )

        def __init__(self) -> None:
            super().__init__(timeout=UI_TIMEOUT)
            self.staff_role.component.default_values = (
                [discord.Object(id=manager.staff_role_id)]
                if manager.staff_role_id
                else []
            )
            current_colour = getattr(
                manager,
                "embed_colour",
                discord.Colour(DEFAULT_EMBED_COLOUR),
            )
            self.embed_colour_field.component.default = (
                f"#{int(current_colour.value):06x}"
            )

        async def on_submit(self, interaction: discord.Interaction) -> None:
            if not await validate_submit_context(interaction):
                return
            guild = interaction.guild
            assert guild is not None

            role_values = self.staff_role.component.values
            staff_role_id = int(role_values[0].id) if role_values else 0
            if staff_role_id == guild.id:
                await reply(
                    interaction,
                    "The @everyone role cannot be used as the staff role. "
                    "Choose a specific staff role or leave it blank.",
                )
                return
            if staff_role_id and guild.get_role(staff_role_id) is None:
                await reply(
                    interaction,
                    "The selected staff role could not be found in this server.",
                )
                return

            raw_colour = self.embed_colour_field.component.value.strip()
            if raw_colour.startswith("#"):
                raw_colour = raw_colour[1:]
            if not re.fullmatch(r"[0-9a-fA-F]{6}", raw_colour):
                await reply(
                    interaction,
                    "Enter a valid six-digit hex colour, such as `#242429`.",
                )
                return
            colour_value = int(raw_colour, 16)

            try:
                apply_main_settings(staff_role_id, colour_value)
            except Exception:
                logger.exception("Could not save main bot settings")
                await reply(
                    interaction,
                    "I could not save the main settings. Check the bot logs and try again.",
                )
                return

            staff_text = f"<@&{staff_role_id}>" if staff_role_id else "not set"
            await reply(
                interaction,
                "**Main settings saved.**\n"
                f"Staff role: {staff_text}\n"
                f"Global embed colour: `#{colour_value:06x}`",
            )

    class ForumConfigModal(discord.ui.Modal, title="Forum Config"):
        forum_channel = discord.ui.Label(
            text="Forum channel",
            description="Choose the forum where member logs should be created.",
            component=discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.forum],
                placeholder="Select a forum channel",
                min_values=1,
                max_values=1,
                required=True,
            ),
        )
        target_role = discord.ui.Label(
            text="Member role to create logs for",
            description=(
                "Members with this role get logs. Leave blank to disable member logging."
            ),
            component=discord.ui.RoleSelect(
                placeholder="Select the member role (optional)",
                min_values=0,
                max_values=1,
                required=False,
            ),
        )
        auto_create = discord.ui.Label(
            text="Auto create logs",
            description=(
                "Create logs for current matching members and when members join or gain the role."
            ),
            component=discord.ui.Select(
                placeholder="Enable or disable automatic log creation",
                min_values=1,
                max_values=1,
                required=True,
                options=[
                    discord.SelectOption(
                        label="True",
                        value="true",
                        description="Automatically create logs for matching members.",
                    ),
                    discord.SelectOption(
                        label="False",
                        value="false",
                        description="Do not automatically create member logs.",
                    ),
                ],
            ),
        )

        forum_manager_role = discord.ui.Label(
            text="Forum manager role",
            description="Can use forum commands and this section.",
            component=discord.ui.RoleSelect(
                placeholder="Select the forum manager role (optional)",
                min_values=0,
                max_values=1,
                required=False,
            ),
        )

        def __init__(self) -> None:
            super().__init__(timeout=UI_TIMEOUT)
            self.forum_channel.component.default_values = (
                [discord.Object(id=manager.forum_channel_id)]
                if manager.forum_channel_id
                else []
            )
            self.target_role.component.default_values = (
                [discord.Object(id=manager.role_id)] if manager.role_id else []
            )
            _fm_id = int(getattr(manager, "forum_manager_role_id", 0) or 0)
            self.forum_manager_role.component.default_values = (
                [discord.Object(id=_fm_id)] if _fm_id else []
            )
            self.auto_create.component.options = [
                discord.SelectOption(
                    label="True",
                    value="true",
                    description="Automatically create logs for matching members.",
                    default=manager.auto_log_enabled,
                ),
                discord.SelectOption(
                    label="False",
                    value="false",
                    description="Do not automatically create member logs.",
                    default=not manager.auto_log_enabled,
                ),
            ]

        async def on_submit(self, interaction: discord.Interaction) -> None:
            if not await validate_submit_context(interaction, can_use_forum_config):
                return
            guild = interaction.guild
            assert guild is not None

            forum_values = self.forum_channel.component.values
            if not forum_values:
                await reply(interaction, "Choose a forum channel before saving these settings.")
                return
            forum_id = int(forum_values[0].id)
            try:
                forum = guild.get_channel(forum_id)
                if forum is None:
                    forum = await interaction.client.fetch_channel(forum_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await reply(
                    interaction,
                    "I could not access that channel. Make sure it belongs to this server and try again.",
                )
                return

            if not isinstance(forum, discord.ForumChannel) or forum.guild.id != guild.id:
                await reply(
                    interaction,
                    "The selected channel must be a forum channel in this server.",
                )
                return

            role_values = self.target_role.component.values
            target_role_id = int(role_values[0].id) if role_values else 0
            if target_role_id == guild.id:
                await reply(
                    interaction,
                    "The @everyone role cannot be used as the member-log role. "
                    "Choose a specific role or leave it blank to disable member logging.",
                )
                return
            if target_role_id and guild.get_role(target_role_id) is None:
                await reply(
                    interaction,
                    "The selected member role could not be found in this server.",
                )
                return

            manager_values = self.forum_manager_role.component.values
            forum_manager_role_id = int(manager_values[0].id) if manager_values else 0
            if forum_manager_role_id == guild.id:
                await reply(
                    interaction,
                    "The @everyone role cannot be used as the forum manager role. "
                    "Choose a specific staff role or leave it blank.",
                )
                return
            if forum_manager_role_id and guild.get_role(forum_manager_role_id) is None:
                await reply(
                    interaction,
                    "The selected forum manager role could not be found in this server.",
                )
                return

            auto_values = self.auto_create.component.values
            if not auto_values or auto_values[0] not in {"true", "false"}:
                await reply(interaction, "Choose True or False for automatic log creation.")
                return
            auto_create_enabled = auto_values[0] == "true"
            if auto_create_enabled and not target_role_id:
                await reply(
                    interaction,
                    "Select a member role before enabling automatic log creation.",
                )
                return

            try:
                apply_forum_settings(
                    forum.id,
                    target_role_id,
                    auto_create_enabled,
                    guild.id,
                    forum_manager_role_id,
                )
            except Exception:
                logger.exception("Could not save forum settings")
                await reply(
                    interaction,
                    "I could not save the forum settings. Check the bot logs and try again.",
                )
                return

            target_text = f"<@&{target_role_id}>" if target_role_id else "not set"
            manager_text = f"<@&{forum_manager_role_id}>" if forum_manager_role_id else "not set"
            await reply(
                interaction,
                "**Forum settings saved.**\n"
                f"Forum channel: {forum.mention}\n"
                f"Member role to create logs for: {target_text}\n"
                f"Auto create logs: **{auto_create_enabled}**\n"
                f"Forum manager role: {manager_text}",
            )

    class CreationApprovalModal(discord.ui.Modal, title="Creation Approval"):
        prompt_channel = discord.ui.Label(
            text="Creation prompt channel",
            description="Text channel where users upload their creations.",
            component=discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder="Select the prompt channel (optional)",
                min_values=0,
                max_values=1,
                required=False,
            ),
        )
        approve_channel = discord.ui.Label(
            text="Creation approval channel",
            description="Text channel where staff review submissions.",
            component=discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder="Select the approval channel (optional)",
                min_values=0,
                max_values=1,
                required=False,
            ),
        )

        def __init__(self) -> None:
            super().__init__(timeout=UI_TIMEOUT)
            self.prompt_channel.component.default_values = (
                [discord.Object(id=manager.creation_prompt_channel_id)]
                if manager.creation_prompt_channel_id
                else []
            )
            self.approve_channel.component.default_values = (
                [discord.Object(id=manager.creation_approve_channel_id)]
                if manager.creation_approve_channel_id
                else []
            )

        async def on_submit(self, interaction: discord.Interaction) -> None:
            if not await validate_submit_context(interaction):
                return
            guild = interaction.guild
            assert guild is not None

            prompt_values = self.prompt_channel.component.values
            approve_values = self.approve_channel.component.values
            if bool(prompt_values) != bool(approve_values):
                await reply(
                    interaction,
                    "Choose both creation channels, or clear both to disable creation submissions.",
                )
                return

            prompt_id = 0
            approve_id = 0
            if prompt_values and approve_values:
                prompt_id = int(prompt_values[0].id)
                approve_id = int(approve_values[0].id)
                prompt = guild.get_channel(prompt_id)
                approve = guild.get_channel(approve_id)
                if not isinstance(prompt, discord.TextChannel) or not isinstance(
                    approve, discord.TextChannel
                ):
                    await reply(
                        interaction,
                        "Both creation channels must be text channels in this server.",
                    )
                    return
                if prompt.id == approve.id:
                    await reply(
                        interaction,
                        "The creation prompt and approval channels must be different.",
                    )
                    return

            try:
                apply_creation_settings(prompt_id, approve_id)
            except Exception:
                logger.exception("Could not save creation approval settings")
                await reply(
                    interaction,
                    "I could not save the creation approval settings. Check the bot logs and try again.",
                )
                return

            prompt_text = f"<#{prompt_id}>" if prompt_id else "not set"
            approve_text = f"<#{approve_id}>" if approve_id else "not set"
            await reply(
                interaction,
                "**Creation approval settings saved.**\n"
                f"Creation prompt channel: {prompt_text}\n"
                f"Creation approval channel: {approve_text}",
            )

    class BoosterConfigModal(discord.ui.Modal, title="Booster Config"):
        booster_role = discord.ui.Label(
            text="Booster role",
            description="Members with this role can view their booster reveal.",
            component=discord.ui.RoleSelect(
                placeholder="Select the booster role",
                min_values=0,
                max_values=1,
                required=False,
            ),
        )
        staff_team_role = discord.ui.Label(
            text="Staff team role",
            description=(
                "Members with this role can upload, trace and manage booster reveals."
            ),
            component=discord.ui.RoleSelect(
                placeholder="Select the staff team role",
                min_values=0,
                max_values=1,
                required=False,
            ),
        )
        reveal_archive_channel = discord.ui.Label(
            text="Reveal archive channel",
            description="Text channel used to archive reveals so they survive restarts.",
            component=discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder="Select the reveal archive channel",
                min_values=0,
                max_values=1,
                required=False,
            ),
        )

        def __init__(self) -> None:
            super().__init__(timeout=UI_TIMEOUT)
            booster_role_id, staff_team_role_id, archive_channel_id = (
                get_booster_settings()
            )
            self.booster_role.component.default_values = (
                [discord.Object(id=booster_role_id)] if booster_role_id else []
            )
            self.staff_team_role.component.default_values = (
                [discord.Object(id=staff_team_role_id)] if staff_team_role_id else []
            )
            self.reveal_archive_channel.component.default_values = (
                [discord.Object(id=archive_channel_id)] if archive_channel_id else []
            )

        async def on_submit(self, interaction: discord.Interaction) -> None:
            if not can_use_booster_config(interaction.user):
                await reply(
                    interaction,
                    "Only the booster staff team role can change booster settings.",
                )
                return
            guild = interaction.guild
            if guild is None:
                await reply(
                    interaction,
                    "Run this command inside the server you want to configure.",
                )
                return

            booster_values = self.booster_role.component.values
            booster_role_id = int(booster_values[0].id) if booster_values else 0
            if booster_role_id == guild.id:
                await reply(
                    interaction,
                    "The @everyone role cannot be used as the booster role. "
                    "Choose a specific role.",
                )
                return
            if booster_role_id and guild.get_role(booster_role_id) is None:
                await reply(
                    interaction,
                    "The selected booster role could not be found in this server.",
                )
                return

            staff_values = self.staff_team_role.component.values
            staff_team_role_id = int(staff_values[0].id) if staff_values else 0
            if staff_team_role_id == guild.id:
                await reply(
                    interaction,
                    "The @everyone role cannot be used as the staff team role. "
                    "Choose a specific role.",
                )
                return
            if staff_team_role_id and guild.get_role(staff_team_role_id) is None:
                await reply(
                    interaction,
                    "The selected staff team role could not be found in this server.",
                )
                return

            archive_values = self.reveal_archive_channel.component.values
            archive_channel_id = int(archive_values[0].id) if archive_values else 0
            if archive_channel_id:
                archive = guild.get_channel(archive_channel_id)
                if not isinstance(archive, discord.TextChannel):
                    await reply(
                        interaction,
                        "The reveal archive channel must be a text channel in this server.",
                    )
                    return

            _, previous_staff_team_role_id, _ = get_booster_settings()

            try:
                apply_booster_settings(
                    booster_role_id,
                    staff_team_role_id,
                    archive_channel_id,
                )
            except Exception:
                logger.exception("Could not save booster settings")
                await reply(
                    interaction,
                    "I could not save the booster settings. Check the bot logs and try again.",
                )
                return

            booster_text = f"<@&{booster_role_id}>" if booster_role_id else "not set"
            staff_text = f"<@&{staff_team_role_id}>" if staff_team_role_id else "not set"
            archive_text = f"<#{archive_channel_id}>" if archive_channel_id else "not set"
            message = (
                "**Booster settings saved.**\n"
                f"Booster role: {booster_text}\n"
                f"Staff team role: {staff_text}\n"
                f"Reveal archive channel: {archive_text}"
            )
            if staff_team_role_id != previous_staff_team_role_id:
                message += (
                    "\nRestart the bot to apply the staff team role to the reveal "
                    "history and stress-test tools."
                )
            await reply(interaction, message)

    class BoosterGroupRankChannelsModal(discord.ui.Modal, title="Booster Group Rank"):
        booster_role = discord.ui.Label(
            text="Booster role",
            description="Discord role used to check whether a member is still boosting.",
            component=discord.ui.RoleSelect(
                placeholder="Select the Discord booster role",
                min_values=1,
                max_values=1,
                required=True,
            ),
        )
        username_channel = discord.ui.Label(
            text="Username channel",
            description="Text channel where the booster username-request button is posted.",
            component=discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder="Select the username channel",
                min_values=1,
                max_values=1,
                required=True,
            ),
        )
        booster_rank_channel = discord.ui.Label(
            text="Booster rank channel",
            description="Text channel where booster rank requests are reviewed.",
            component=discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder="Select the booster rank channel",
                min_values=1,
                max_values=1,
                required=True,
            ),
        )
        roleshift_channel = discord.ui.Label(
            text="Roleshift forum post ID",
            description="Forum post where confirmed roleshift logs are posted.",
            component=discord.ui.TextInput(
                style=discord.TextStyle.short,
                min_length=1,
                max_length=20,
                required=True,
                placeholder="Discord forum post ID",
            ),
        )

        def __init__(self) -> None:
            super().__init__(timeout=UI_TIMEOUT)
            (
                booster_role_id,
                username_channel_id,
                booster_rank_channel_id,
                roleshift_channel_id,
                _,
                _,
                _,
            ) = get_group_rank_settings()
            self.booster_role.component.default_values = (
                [discord.Object(id=booster_role_id)] if booster_role_id else []
            )
            self.username_channel.component.default_values = (
                [discord.Object(id=username_channel_id)] if username_channel_id else []
            )
            self.booster_rank_channel.component.default_values = (
                [discord.Object(id=booster_rank_channel_id)]
                if booster_rank_channel_id
                else []
            )
            self.roleshift_channel.component.default = (
                str(roleshift_channel_id) if roleshift_channel_id else ""
            )

        async def on_submit(self, interaction: discord.Interaction) -> None:
            if not await validate_submit_context(interaction, can_manage_group_rank):
                return
            guild = interaction.guild
            assert guild is not None

            role_values = self.booster_role.component.values
            username_channel_values = self.username_channel.component.values
            rank_channel_values = self.booster_rank_channel.component.values
            if not role_values or not username_channel_values or not rank_channel_values:
                await reply(
                    interaction,
                    "Select the booster role, username channel and booster rank channel.",
                )
                return

            booster_role_id = int(role_values[0].id)
            if booster_role_id == guild.id or guild.get_role(booster_role_id) is None:
                await reply(
                    interaction,
                    "The selected booster role could not be found in this server.",
                )
                return

            username_channel_id = int(username_channel_values[0].id)
            username_channel = guild.get_channel(username_channel_id)
            if not isinstance(username_channel, discord.TextChannel):
                await reply(
                    interaction,
                    "The username channel must be a text channel in this server.",
                )
                return

            booster_rank_channel_id = int(rank_channel_values[0].id)
            booster_rank_channel = guild.get_channel(booster_rank_channel_id)
            if not isinstance(booster_rank_channel, discord.TextChannel):
                await reply(
                    interaction,
                    "The booster rank channel must be a text channel in this server.",
                )
                return

            raw_roleshift_thread_id = (
                self.roleshift_channel.component.value or ""
            ).strip()
            if (
                not raw_roleshift_thread_id.isdigit()
                or int(raw_roleshift_thread_id) <= 0
            ):
                await reply(interaction, "Enter a valid Discord forum post ID.")
                return

            roleshift_channel_id = int(raw_roleshift_thread_id)
            roleshift_thread = guild.get_thread(roleshift_channel_id)
            if roleshift_thread is None:
                try:
                    roleshift_thread = await interaction.client.fetch_channel(
                        roleshift_channel_id
                    )
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    await reply(interaction, "I couldn't access that forum post.")
                    return

            if (
                not isinstance(roleshift_thread, discord.Thread)
                or roleshift_thread.guild is None
                or roleshift_thread.guild.id != guild.id
            ):
                await reply(
                    interaction,
                    "The roleshift ID must belong to a forum post in this server.",
                )
                return

            roleshift_parent = roleshift_thread.parent
            if roleshift_parent is None:
                try:
                    roleshift_parent = await interaction.client.fetch_channel(
                        roleshift_thread.parent_id
                    )
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    await reply(
                        interaction,
                        "I couldn't access the forum containing that post.",
                    )
                    return

            if not isinstance(roleshift_parent, discord.ForumChannel):
                await reply(
                    interaction,
                    "The roleshift ID must belong to a post inside a forum channel.",
                )
                return

            current = get_group_rank_settings()
            try:
                apply_group_rank_settings(
                    booster_role_id,
                    username_channel_id,
                    booster_rank_channel_id,
                    roleshift_channel_id,
                    current[4],
                    current[5],
                    current[6],
                )
            except Exception:
                logger.exception("Could not apply booster group-rank settings")
                await reply(
                    interaction,
                    "I could not apply the booster group-rank settings. Check the bot logs and try again.",
                )
                return

            await reply(
                interaction,
                "**Booster group-rank settings updated for this session.**\n"
                f"Booster role: <@&{booster_role_id}>\n"
                f"Username channel: {username_channel.mention}\n"
                f"Booster rank channel: {booster_rank_channel.mention}\n"
                f"Roleshift forum post: {roleshift_thread.mention}\n\n"
                "The values in `config.json` will be applied again on the next restart.",
            )

    class GameBanConfigModal(discord.ui.Modal, title="Game Ban Config"):
        remote_ban_roles = discord.ui.Label(
            text="Roles for /remote_ban",
            description="Roles allowed to use the /remote_ban command.",
            component=discord.ui.RoleSelect(
                placeholder="Select roles that can use /remote_ban",
                min_values=0,
                max_values=25,
                required=False,
            ),
        )
        fetch_ban_roles = discord.ui.Label(
            text="Roles for /fetch_ban",
            description="Roles allowed to use the /fetch_ban command.",
            component=discord.ui.RoleSelect(
                placeholder="Select roles that can use /fetch_ban",
                min_values=0,
                max_values=25,
                required=False,
            ),
        )
        remote_unban_roles = discord.ui.Label(
            text="Roles for /remote_unban",
            description="Roles allowed to use the /remote_unban command.",
            component=discord.ui.RoleSelect(
                placeholder="Select roles that can use /remote_unban",
                min_values=0,
                max_values=25,
                required=False,
            ),
        )

        def __init__(self) -> None:
            super().__init__(timeout=UI_TIMEOUT)

            # The runtime game-ban module may not have been initialised from
            # config.json yet. Read its current values first, then fall back to
            # the configured defaults so roles are pre-selected on first open.
            try:
                runtime_remote_ids, runtime_fetch_ids = get_game_ban_settings()
            except Exception:
                logger.exception(
                    "Could not read the current game-ban role settings; "
                    "using config.json defaults instead."
                )
                runtime_remote_ids, runtime_fetch_ids = (), ()
            try:
                runtime_unban_ids = (
                    get_remote_unban_settings()
                    if get_remote_unban_settings is not None
                    else ()
                )
            except Exception:
                logger.exception(
                    "Could not read the current remote-unban role settings; "
                    "using config.json defaults instead."
                )
                runtime_unban_ids = ()

            def normalise_role_ids(values: Any) -> list[int]:
                role_ids: list[int] = []
                for value in values or ():
                    if isinstance(value, bool):
                        continue
                    try:
                        role_id = int(value)
                    except (TypeError, ValueError):
                        continue
                    if role_id > 0 and role_id not in role_ids:
                        role_ids.append(role_id)
                return role_ids[:25]

            configured_game_ban = CONFIG.get("game_ban", {})
            remote_ids = normalise_role_ids(runtime_remote_ids)
            fetch_ids = normalise_role_ids(runtime_fetch_ids)
            unban_ids = normalise_role_ids(runtime_unban_ids)

            if not remote_ids:
                remote_ids = normalise_role_ids(
                    configured_game_ban.get("remote_ban_access", [])
                )
            if not fetch_ids:
                fetch_ids = normalise_role_ids(
                    configured_game_ban.get("fetch_ban_access", [])
                )
            if not unban_ids:
                unban_ids = normalise_role_ids(
                    configured_game_ban.get("remote_unban_access", [])
                )

            self.remote_ban_roles.component.default_values = [
                discord.Object(id=role_id) for role_id in remote_ids
            ]
            self.fetch_ban_roles.component.default_values = [
                discord.Object(id=role_id) for role_id in fetch_ids
            ]
            self.remote_unban_roles.component.default_values = [
                discord.Object(id=role_id) for role_id in unban_ids
            ]

        async def on_submit(self, interaction: discord.Interaction) -> None:
            # Owner only, checked again here in case the modal is ever reached another way.
            if not can_manage_game_ban(interaction.user):
                await reply(
                    interaction, "Only the bot owner can change game ban settings."
                )
                return
            guild = interaction.guild
            if guild is None:
                await reply(
                    interaction,
                    "Run this command inside the server you want to configure.",
                )
                return

            remote_ids = [int(role.id) for role in self.remote_ban_roles.component.values]
            fetch_ids = [int(role.id) for role in self.fetch_ban_roles.component.values]
            unban_ids = [int(role.id) for role in self.remote_unban_roles.component.values]
            for role_id in (*remote_ids, *fetch_ids, *unban_ids):
                if role_id == guild.id:
                    await reply(
                        interaction,
                        "The @everyone role cannot be used here. Choose specific roles "
                        "or clear the list.",
                    )
                    return
                if guild.get_role(role_id) is None:
                    await reply(
                        interaction,
                        "One of the selected roles could not be found in this server.",
                    )
                    return

            try:
                apply_game_ban_settings(remote_ids, fetch_ids)
                if apply_remote_unban_settings is not None:
                    apply_remote_unban_settings(unban_ids)
                # Keep the in-memory config aligned with the current session.
                # config.json remains the persistent source across restarts.
                CONFIG.setdefault("game_ban", {})["remote_ban_access"] = list(
                    remote_ids
                )
                CONFIG.setdefault("game_ban", {})["fetch_ban_access"] = list(
                    fetch_ids
                )
                CONFIG.setdefault("game_ban", {})["remote_unban_access"] = list(
                    unban_ids
                )
            except Exception:
                logger.exception("Could not apply game ban settings")
                await reply(
                    interaction,
                    "I could not apply the game ban settings. Check the bot logs and try again.",
                )
                return

            remote_text = (
                ", ".join(f"<@&{role_id}>" for role_id in remote_ids)
                if remote_ids
                else "not set"
            )
            fetch_text = (
                ", ".join(f"<@&{role_id}>" for role_id in fetch_ids)
                if fetch_ids
                else "not set"
            )
            unban_text = (
                ", ".join(f"<@&{role_id}>" for role_id in unban_ids)
                if unban_ids
                else "not set"
            )
            await reply(
                interaction,
                "**Game ban settings updated for this session.**\n"
                f"/remote_ban roles: {remote_text}\n"
                f"/fetch_ban roles: {fetch_text}\n"
                f"/remote_unban roles: {unban_text}\n\n"
                "To keep these after a restart, set "
                "`game_ban.remote_ban_access`, `game_ban.fetch_ban_access`, and "
                "`game_ban.remote_unban_access` in `config.json`.",
            )

    class RoleMentionConfigModal(discord.ui.Modal, title="Ping Roles Whitelist"):
        access_roles = discord.ui.Label(
            text="Roles for Mention Role",
            description="Members with any selected role can use the Mention Role app.",
            component=discord.ui.RoleSelect(
                placeholder="Select roles that can use Mention Role",
                min_values=0,
                max_values=25,
                required=False,
            ),
        )

        def __init__(self) -> None:
            super().__init__(timeout=UI_TIMEOUT)
            try:
                configured_ids = (
                    get_role_mention_settings()
                    if get_role_mention_settings is not None
                    else CONFIG.get("role_mention", {}).get("access_role_ids", [])
                )
            except Exception:
                logger.exception("Could not read the ping roles whitelist")
                configured_ids = CONFIG.get("role_mention", {}).get(
                    "access_role_ids", []
                )

            role_ids: list[int] = []
            for value in configured_ids or []:
                if isinstance(value, bool):
                    continue
                try:
                    role_id = int(value)
                except (TypeError, ValueError):
                    continue
                if role_id > 0 and role_id not in role_ids:
                    role_ids.append(role_id)
            self.access_roles.component.default_values = [
                discord.Object(id=role_id) for role_id in role_ids[:25]
            ]

        async def on_submit(self, interaction: discord.Interaction) -> None:
            if not can_manage_game_ban(interaction.user):
                await reply(
                    interaction,
                    "Only the bot owner can change the ping roles whitelist.",
                )
                return
            guild = interaction.guild
            if guild is None:
                await reply(
                    interaction,
                    "Run this command inside the server you want to configure.",
                )
                return

            role_ids = [int(role.id) for role in self.access_roles.component.values]
            for role_id in role_ids:
                if role_id == guild.id:
                    await reply(
                        interaction,
                        "The @everyone role cannot be used here. Choose specific "
                        "roles or clear the list.",
                    )
                    return
                if guild.get_role(role_id) is None:
                    await reply(
                        interaction,
                        "One of the selected roles could not be found in this server.",
                    )
                    return

            try:
                if apply_role_mention_settings is None:
                    raise RuntimeError("Ping roles whitelist settings are unavailable.")
                apply_role_mention_settings(role_ids)
            except Exception:
                logger.exception("Could not apply the ping roles whitelist")
                await reply(
                    interaction,
                    "I could not apply the ping roles whitelist. Check the bot logs "
                    "and try again.",
                )
                return

            roles_text = (
                ", ".join(f"<@&{role_id}>" for role_id in role_ids)
                if role_ids
                else "not set"
            )
            await reply(
                interaction,
                "**Ping roles whitelist updated for this session.**\n"
                f"Mention Role app roles: {roles_text}\n\n"
                "To keep these after a restart, set "
                "`role_mention.access_role_ids` in `config.json`.",
            )

    class SettingsMenuView(discord.ui.View):
        def __init__(
            self,
            *,
            show_main_config: bool = True,
            show_forum_config: bool = True,
            show_booster_config: bool = True,
            show_booster_group_rank: bool = True,
            show_creation_approval: bool = True,
            show_game_ban: bool = False,
            show_role_mention: bool = False,
        ) -> None:
            super().__init__(timeout=UI_TIMEOUT)

            # Remove buttons for settings sections the user cannot access.
            if not show_main_config:
                self.remove_item(self.main_config)

            if not show_forum_config:
                self.remove_item(self.forum_config)

            if not show_booster_config:
                self.remove_item(self.booster_config)

            if not show_booster_group_rank:
                self.remove_item(self.booster_group_rank)

            if not show_creation_approval:
                self.remove_item(self.creation_approval)

            # The Game ban button only exists on the owner's menu.
            if not show_game_ban:
                self.remove_item(self.game_ban)

            if not show_role_mention:
                self.remove_item(self.role_mention)

        async def _owner_only(
            self, interaction: discord.Interaction, section: str = "general"
        ) -> bool:
            if section == "game_ban":
                if not can_manage_game_ban(interaction.user):
                    await reply(
                        interaction,
                        "Only the bot owner can use game ban settings.",
                    )
                    return False
            elif section == "role_mention":
                if not can_manage_game_ban(interaction.user):
                    await reply(
                        interaction,
                        "Only the bot owner can change the ping roles whitelist.",
                    )
                    return False
            elif section == "booster":
                if not can_use_booster_config(interaction.user):
                    await reply(
                        interaction,
                        "Only the booster staff team role can use booster settings.",
                    )
                    return False
            elif section == "forum":
                if not can_use_forum_config(interaction.user):
                    await reply(
                        interaction,
                        "You need the forum manager role to use forum settings.",
                    )
                    return False
            elif section == "group_rank":
                if not can_manage_group_rank(interaction.user):
                    await reply(
                        interaction,
                        "You need the configured main staff role or bot owner access "
                        "to use booster group-rank settings.",
                    )
                    return False
            elif not can_use_general_settings(interaction.user):
                await reply(interaction, "You don't have permission to use these settings.")
                return False
            if interaction.guild is None:
                await reply(interaction, "Use these settings inside the configured server.")
                return False
            return True

        @discord.ui.button(
            label="Main config",
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        async def main_config(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            if await self._owner_only(interaction):
                await interaction.response.send_modal(MainConfigModal())

        @discord.ui.button(
            label="Forum config",
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        async def forum_config(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            if await self._owner_only(interaction, section="forum"):
                await interaction.response.send_modal(ForumConfigModal())

        @discord.ui.button(
            label="Booster config",
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        async def booster_config(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            if await self._owner_only(interaction, section="booster"):
                await interaction.response.send_modal(BoosterConfigModal())

        @discord.ui.button(
            label="Booster group rank",
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        async def booster_group_rank(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            if await self._owner_only(interaction, section="group_rank"):
                await interaction.response.send_modal(BoosterGroupRankChannelsModal())

        @discord.ui.button(
            label="Creation approval",
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        async def creation_approval(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            if await self._owner_only(interaction):
                await interaction.response.send_modal(CreationApprovalModal())

        @discord.ui.button(
            label="Game ban",
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        async def game_ban(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            if await self._owner_only(interaction, section="game_ban"):
                await interaction.response.send_modal(GameBanConfigModal())

        @discord.ui.button(
            label="Ping Roles whitelist",
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        async def role_mention(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            if await self._owner_only(interaction, section="role_mention"):
                await interaction.response.send_modal(RoleMentionConfigModal())

    @app_commands.command(
        name="settings",
        description="Configure bot logging, roles, embed colour and creation channels (staff only).",
    )
    @app_commands.guild_only()
    async def settings(interaction: discord.Interaction) -> None:
        if not can_use_settings(interaction.user):
            await interaction.response.send_message(
                "You don't have permission to use `/settings`.",
                ephemeral=True,
            )
            return

        if interaction.guild is None:
            await interaction.response.send_message(
                "Run this command inside the server you want to configure.",
                ephemeral=True,
            )
            return

        # Only add buttons for sections the current user is authorised to access.
        view = SettingsMenuView(
            show_main_config=can_use_general_settings(interaction.user),
            show_forum_config=can_use_forum_config(interaction.user),
            show_booster_config=can_use_booster_config(interaction.user),
            show_booster_group_rank=can_manage_group_rank(interaction.user),
            show_creation_approval=can_use_general_settings(interaction.user),
            show_game_ban=can_manage_game_ban(interaction.user),
            show_role_mention=(
                can_manage_game_ban(interaction.user)
                and apply_role_mention_settings is not None
                and get_role_mention_settings is not None
            ),
        )

        await interaction.response.send_message(
            "Choose a configuration section:",
            view=view,
            ephemeral=True,
        )

    return settings
