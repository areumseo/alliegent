"""Helpers shared by the slash-command modules: sending and reading a day."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

import discord

from .. import reports

if TYPE_CHECKING:
    from .discord_bot import AlliegentBot


async def _reply(interaction: discord.Interaction, message: str) -> None:
    """Send a possibly-long message as one response plus followups."""
    parts = reports.chunk(message)
    for part in parts:
        await interaction.followup.send(part, suppress_embeds=True)


async def _deliver(
    bot: AlliegentBot, interaction: discord.Interaction, message: str, kind: str
) -> None:
    """Post to the channel this kind belongs to, wherever it was invoked from.

    A command and its scheduled twin should land in the same place, or the
    archive ends up split across whichever channel someone happened to be in.
    Invoked from that channel already, it just replies inline — posting there
    and acknowledging here would duplicate it.
    """
    try:
        target = bot.secrets.channel_for(kind)
    except RuntimeError:
        await _reply(interaction, message)
        return

    if interaction.channel_id == target:
        await _reply(interaction, message)
        return
    # Inside a post of the target forum counts as being there: a command
    # typed in a project's post answers in that post, not in Overview.
    if getattr(interaction.channel, "parent_id", None) == target:
        await _reply(interaction, message)
        return

    await bot.notify(message, kind)
    channel = bot.get_channel(target)
    named = isinstance(channel, discord.TextChannel | discord.ForumChannel)
    name = f"#{channel.name}" if named else "its channel"
    await interaction.followup.send(f"📨 Posted to {name}.")


def parse_day(text: str | None, today: date) -> date:
    """Accept 'today', 'tomorrow', 'MM-DD', 'YYYY-MM-DD', or the Korean
    equivalents, which are shorter to type on a Korean keyboard."""
    if not text:
        return today
    # Trailing punctuation and capitalisation both come free from phone
    # keyboards; "Tomorrow." should not be a parse error.
    value = text.strip().strip(".!,").strip()
    relative = {
        "오늘": 0,
        "내일": 1,
        "모레": 2,
        "내일모레": 2,
        "today": 0,
        "tod": 0,
        "tomorrow": 1,
        "tmr": 1,
        "tmrw": 1,
        "day after tomorrow": 2,
    }
    key = value.casefold()
    if key in relative:
        return today + timedelta(days=relative[key])
    # Year-less input is assumed to mean the current year, so it is filled in
    # before parsing rather than after (strptime defaults to 1900 otherwise).
    for fmt, candidate in (
        ("%Y-%m-%d", value),
        ("%Y-%m-%d", f"{today.year}-{value}"),
        ("%Y-%m/%d", f"{today.year}-{value}"),
    ):
        try:
            return datetime.strptime(candidate, fmt).date()
        except ValueError:
            continue
    raise ValueError(
        f"Couldn't read that date: {text!r} — try today, tomorrow, 2026-08-15, or 08-15"
    )
