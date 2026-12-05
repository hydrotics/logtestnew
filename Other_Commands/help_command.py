from __future__ import annotations

import math
import time

import discord
from discord import app_commands

SUPPORT_SERVER_URL = "https://discord.gg/rpaBxdW7wV"
PRIVACY_POLICY_URL = "https://sites.google.com/view/privacy-policy-pssbot?usp=sharing"


def format_uptime(seconds: float) -> str:
    remaining = max(0, int(seconds))
    units = (
        ("week", 7 * 24 * 60 * 60),
        ("day", 24 * 60 * 60),
        ("hour", 60 * 60),
        ("minute", 60),
        ("second", 1),
    )
    parts: list[str] = []
    for label, unit_seconds in units:
        value, remaining = divmod(remaining, unit_seconds)
        if value:
            parts.append(f"{value} {label}{'' if value == 1 else 's'}")
    return ", ".join(parts) if parts else "0 seconds"


class HelpView(discord.ui.View):
    def __init__(self, *, bot: discord.Client, started_at: float) -> None:
        super().__init__(timeout=900)
        self.bot = bot
        self.started_at = started_at
        self.page = 0

    def render_content(self) -> str:
        if self.page == 0:
            latency = self.bot.latency
            latency_text = (
                f"{round(latency * 1000)} ms"
                if math.isfinite(latency)
                else "Unavailable"
            )
            return (
                "# Bot Status\n\n"
                f"**Speed / latency:** `{latency_text}`\n"
                f"**Uptime:** {format_uptime(time.monotonic() - self.started_at)}"
                "\n\n*Page 1/2*"
            )

        return (
            "# Looking for help?\n\n"
            f"Make a ticket in our [support server]({SUPPORT_SERVER_URL}).\n\n"
            f"Read our [Privacy Policy]({PRIVACY_POLICY_URL})."
            "\n\n*Page 2/2*"
        )

    @discord.ui.button(label="<", style=discord.ButtonStyle.secondary)
    async def previous_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.page = (self.page - 1) % 2
        await interaction.response.edit_message(content=self.render_content(), view=self)

    @discord.ui.button(label=">", style=discord.ButtonStyle.secondary)
    async def next_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.page = (self.page + 1) % 2
        await interaction.response.edit_message(content=self.render_content(), view=self)


def build_help_command(
    *,
    bot: discord.Client,
    started_at: float,
) -> app_commands.Command:
    @app_commands.command(
        name="help",
        description="View bot status, support links, and the privacy policy.",
    )
    @app_commands.guild_only()
    async def help_command(interaction: discord.Interaction) -> None:
        view = HelpView(bot=bot, started_at=started_at)
        await interaction.response.send_message(
            content=view.render_content(),
            view=view,
            ephemeral=True,
        )

    return help_command
