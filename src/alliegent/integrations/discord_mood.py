"""#mood on Discord: check-ins posted in the channel, and the mood commands."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from .. import mood, reports
from .discord_common import _deliver, parse_day

if TYPE_CHECKING:
    from .discord_bot import AlliegentBot

log = logging.getLogger(__name__)


async def handle_message(bot: AlliegentBot, message: discord.Message) -> None:
    """A #mood message is the day's check-in: a score, a note, a long entry
    or a voice memo. Nothing it says is logged or echoed back."""
    day = mood.checkin_day(datetime.now(bot.config.tz))
    # "@alliegent 3" is a score too: a mention here is not a question.
    # Not strip_mentions, which joins lines -- and the line breaks are
    # what keep a multi-line entry from being read as a one-line note.
    content = message.content
    if bot.user is not None:
        for form in (f"<@{bot.user.id}>", f"<@!{bot.user.id}>"):
            content = content.replace(form, "")
    reply = mood.parse_reply(content)
    voice = next(
        (a for a in message.attachments if (a.content_type or "").startswith("audio/")),
        None,
    )
    if voice is not None:
        try:
            async with message.channel.typing():
                spoken = await _transcribe(bot, voice)
        except mood.VoiceUnavailable as exc:
            log.error("voice memo not transcribed: %s", exc)
            await message.reply(
                f"⚠️ Could not transcribe that ({exc}). Type it instead.",
                mention_author=False,
            )
            return
        except Exception as exc:
            # The type only: a message from deep in the decoder could
            # carry part of what was said.
            log.error("voice memo failed: %s", type(exc).__name__)
            await message.reply(
                "⚠️ Could not transcribe that. Type it instead.", mention_author=False
            )
            return
        # Spoken words are an entry, never a note: a note is the one thing
        # a summary may quote, and a transcript was not written to be.
        parts = [reply.raw_text, reply.note, spoken]
        raw = "\n".join(p for p in parts if p) or None
        reply = mood.Reply(score=reply.score, raw_text=raw)
    if reply == mood.Reply():
        return
    entry = bot.mood.record(
        day, score=reply.score, note=reply.note, raw_text=reply.raw_text
    )
    await message.reply(
        mood.confirmation(entry, wrote=reply.raw_text is not None),
        mention_author=False,
    )
    await send_notice(bot, day, " ".join(t for t in (content, reply.raw_text) if t))


async def send_notice(bot: AlliegentBot, day: date, written: str) -> None:
    """After a check-in: point to people if what was written says danger,
    otherwise send whichever offer the rules call for, if any."""
    if mood.mentions_crisis(written):
        # Every time, never on a cooldown: this is the one message that
        # must not be skipped for having been sent before.
        await bot.notify(mood.SAFETY_NOW, "mood")
        bot.mood.log_prompt(day, "safety")
        return
    notice = mood.due_notice(bot.mood, day)
    if notice is not None:
        kind, text = notice
        await bot.notify(text, "mood")
        bot.mood.log_prompt(day, kind)


async def _transcribe(bot: AlliegentBot, attachment: discord.Attachment) -> str:
    """Transcribe on this machine; the audio is deleted straight after."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / (Path(attachment.filename).name or "memo.ogg")
        await attachment.save(path)
        return await asyncio.to_thread(
            mood.transcribe, path, bot.config.mood.whisper_model
        )


def register(bot: AlliegentBot) -> None:
    tree = bot.tree

    @tree.command(name="checkin", description="Record today's mood, 1-5")
    @app_commands.describe(
        score="1 (low) to 5 (high), or a face",
        note="One line, optional",
    )
    async def checkin_cmd(
        interaction: discord.Interaction, score: str, note: str | None = None
    ) -> None:
        # Seen only by whoever typed it, unless it was typed in #mood itself:
        # a check-in made from a shared channel must not be posted there.
        private = interaction.channel_id != bot.secrets.discord_mood_channel_id
        if bot.mood is None:
            await interaction.response.send_message(
                "⚠️ DISCORD_MOOD_CHANNEL_ID is not set.", ephemeral=True
            )
            return
        value = mood.parse_score(score)
        if value is None:
            await interaction.response.send_message(
                "⚠️ A score is 1 to 5, or a face.", ephemeral=True
            )
            return
        day = mood.checkin_day(datetime.now(bot.config.tz))
        entry = bot.mood.upsert(day, value, note)
        await interaction.response.send_message(
            mood.confirmation(entry), ephemeral=private
        )
        await send_notice(bot, day, note or "")

    @tree.command(name="week", description="The last seven days in #mood")
    async def week_cmd(interaction: discord.Interaction) -> None:
        private = interaction.channel_id != bot.secrets.discord_mood_channel_id
        await interaction.response.defer(ephemeral=private)
        if bot.mood is None:
            await interaction.followup.send("⚠️ DISCORD_MOOD_CHANNEL_ID is not set.")
            return
        day = mood.checkin_day(datetime.now(bot.config.tz))
        message = await bot.jobs.build_mood_week(day)
        if message is None:
            await interaction.followup.send("No check-ins in the last seven days.")
            return
        await _deliver(bot, interaction, message, "mood")

    @tree.command(name="talk", description="Two weeks of #mood as text to paste into a chat")
    async def talk_cmd(interaction: discord.Interaction) -> None:
        # Answered where it is asked, and only to its author outside #mood:
        # it is something to copy, not a post for the channel's record.
        private = interaction.channel_id != bot.secrets.discord_mood_channel_id
        if bot.mood is None:
            await interaction.response.send_message(
                "⚠️ DISCORD_MOOD_CHANNEL_ID is not set.", ephemeral=True
            )
            return
        end = mood.checkin_day(datetime.now(bot.config.tz))
        entries = bot.mood.between(end - timedelta(days=mood.TALK_DAYS - 1), end)
        if not entries:
            await interaction.response.send_message(
                "No check-ins in the last two weeks.", ephemeral=private
            )
            return
        await interaction.response.send_message(
            mood.talk_summary(end, entries), ephemeral=private
        )
        bot.mood.mark_answered("talk_offer")

    @tree.command(name="forget", description="Delete #mood check-ins: one day, or all")
    @app_commands.describe(when="A date (2026-10-18, 10-18, today, yesterday) or 'all'")
    async def forget_cmd(interaction: discord.Interaction, when: str) -> None:
        if bot.mood is None:
            await interaction.response.send_message(
                "⚠️ DISCORD_MOOD_CHANNEL_ID is not set.", ephemeral=True
            )
            return
        # Always private: what was deleted is nobody else's business either.
        if when.strip().casefold() == "all":
            day = None
        else:
            try:
                text = when.strip().casefold()
                today = mood.checkin_day(datetime.now(bot.config.tz))
                if text in {"yesterday", "어제"}:
                    day = today - timedelta(days=1)
                else:
                    day = parse_day(text, today)
            except ValueError as exc:
                await interaction.response.send_message(f"⚠️ {exc}", ephemeral=True)
                return
        count = bot.mood.forget(day)
        what = "everything" if day is None else reports.fmt_date(day)
        backups = (
            " Copies in backups made before now remain until they rotate out."
            if bot.config.mood.backup_dir and count
            else ""
        )
        await interaction.response.send_message(
            f"🗑️ Deleted {what} ({count} check-in{'s' * (count != 1)}).{backups}",
            ephemeral=True,
        )
