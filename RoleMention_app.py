from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands

from settings import CONFIG

logger = logging.getLogger("discord-log-bot.role-mention")


def _read_presets() -> tuple[tuple[str, int], ...]:
    configured = CONFIG.get("role_mention", {}).get("presets", [])
    if not isinstance(configured, list):
        raise RuntimeError("config.json defaults.role_mention.presets must be a list.")
    if len(configured) > 25:
        raise RuntimeError(
            "config.json defaults.role_mention.presets cannot contain "
            "more than 25 entries."
        )

    presets: list[tuple[str, int]] = []
    seen_names: set[str] = set()
    for index, value in enumerate(configured):
        if not isinstance(value, dict):
            raise RuntimeError(
                "Each config.json defaults.role_mention.presets entry must be an object."
            )
        name = value.get("visible_name")
        role_id = value.get("role_id")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name.strip()) > 100
            or isinstance(role_id, bool)
            or not isinstance(role_id, int)
            or role_id <= 0
        ):
            raise RuntimeError(
                "Each role mention preset needs a non-empty visible_name "
                "and a positive integer role_id "
                f"(entry {index + 1})."
            )
        name = name.strip()
        if name.casefold() in seen_names:
            raise RuntimeError(
                "Role mention preset visible_name values must be unique."
            )
        seen_names.add(name.casefold())
        presets.append((name, role_id))
    return tuple(presets)


def _read_access_role_ids(values: Any) -> tuple[int, ...]:
    if not isinstance(values, list):
        raise RuntimeError(
            "config.json defaults.role_mention.access_role_ids must be a list."
        )
    if len(values) > 25:
        raise RuntimeError(
            "config.json defaults.role_mention.access_role_ids cannot contain "
            "more than 25 role IDs."
        )
    role_ids: list[int] = []
    for role_id in values:
        if (
            isinstance(role_id, bool)
            or not isinstance(role_id, int)
            or role_id <= 0
        ):
            raise RuntimeError(
                "config.json defaults.role_mention.access_role_ids "
                "must contain positive Discord role IDs."
            )
        if role_id not in role_ids:
            role_ids.append(role_id)
    return tuple(role_ids)


ROLE_MENTION_PRESETS = _read_presets()
ROLE_MENTION_ACCESS_ROLE_IDS = _read_access_role_ids(
    CONFIG.get("role_mention", {}).get("access_role_ids", [])
)


def get_role_mention_settings() -> tuple[int, ...]:
    return ROLE_MENTION_ACCESS_ROLE_IDS


def apply_role_mention_settings(role_ids: Any) -> None:
    global ROLE_MENTION_ACCESS_ROLE_IDS
    ROLE_MENTION_ACCESS_ROLE_IDS = _read_access_role_ids(list(role_ids or []))
    CONFIG.setdefault("role_mention", {})["access_role_ids"] = list(
        ROLE_MENTION_ACCESS_ROLE_IDS
    )


def build_role_mention_app(*, owner_id: int) -> app_commands.ContextMenu:
    def may_use(user: discord.User | discord.Member) -> bool:
        if getattr(user, "id", None) == owner_id:
            return True
        return isinstance(user, discord.Member) and any(
            user.get_role(role_id) is not None
            for role_id in ROLE_MENTION_ACCESS_ROLE_IDS
        )

    def make_role_modal(
        *,
        message: discord.Message,
        role_choices: list[tuple[str, int]],
    ) -> discord.ui.Modal:
        options = [
            discord.SelectOption(label=name, value=name)
            for name, _ in role_choices
        ]

        class MentionRoleModal(discord.ui.Modal):
            def __init__(self) -> None:
                super().__init__(title="Mention Role", timeout=300)
                self.role_choice = discord.ui.Label(
                    text="Role to mention",
                    component=discord.ui.Select(
                        placeholder="Choose a role",
                        min_values=1,
                        max_values=1,
                        options=options,
                    ),
                )
                self.add_item(self.role_choice)
                self.message = message

            async def on_submit(self, interaction: discord.Interaction) -> None:
                if not may_use(interaction.user):
                    await interaction.response.send_message(
                        "You don't have permission to use the Mention Role app.",
                        ephemeral=True,
                    )
                    return

                guild = interaction.guild
                if guild is None:
                    await interaction.response.send_message(
                        "Use the Mention Role app inside the configured server.",
                        ephemeral=True,
                    )
                    return

                selected_values = self.role_choice.component.values
                if not selected_values:
                    await interaction.response.send_message(
                        "Select a ping role before submitting.",
                        ephemeral=True,
                    )
                    return

                selected_name = selected_values[0]
                role_id = next(
                    (
                        configured_role_id
                        for name, configured_role_id in role_choices
                        if name == selected_name
                    ),
                    None,
                )
                target_role = guild.get_role(role_id) if role_id is not None else None
                if target_role is None or target_role.id == guild.id:
                    await interaction.response.send_message(
                        "The selected ping role could not be found in this server.",
                        ephemeral=True,
                    )
                    return

                await interaction.response.defer(ephemeral=True)
                try:
                    await self.message.reply(
                        target_role.mention,
                        mention_author=False,
                        allowed_mentions=discord.AllowedMentions(
                            users=False,
                            roles=[target_role],
                            everyone=False,
                            replied_user=False,
                        ),
                    )
                except discord.HTTPException:
                    logger.warning(
                        "Could not reply with configured role mention",
                        exc_info=True,
                    )
                    await interaction.followup.send(
                        "I couldn't send that mention. Check my permissions in this "
                        "channel and try again.",
                        ephemeral=True,
                    )
                    return

                await interaction.followup.send("Mention sent.", ephemeral=True)

        return MentionRoleModal()

    @app_commands.guild_only()
    async def mention_role_callback(
        interaction: discord.Interaction,
        message: discord.Message,
    ) -> None:
        if not may_use(interaction.user):
            await interaction.response.send_message(
                "You don't have permission to use the Mention Role app.",
                ephemeral=True,
            )
            return

        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "Use the Mention Role app inside the configured server.",
                ephemeral=True,
            )
            return

        role_choices = [
            (name, role_id)
            for name, role_id in ROLE_MENTION_PRESETS
            if role_id != guild.id and guild.get_role(role_id) is not None
        ]
        if not role_choices:
            await interaction.response.send_message(
                "No configured ping roles are available in this server.",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(
            make_role_modal(message=message, role_choices=role_choices)
        )

    return app_commands.ContextMenu(
        name="Mention Role",
        callback=mention_role_callback,
    )
