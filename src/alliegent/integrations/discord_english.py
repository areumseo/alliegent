"""The English review channel: lesson material in, quiz answers graded."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord

from .. import reports

if TYPE_CHECKING:
    from .discord_bot import AlliegentBot

log = logging.getLogger(__name__)


async def handle_message(bot: AlliegentBot, message: discord.Message) -> None:
    """A reply to a quiz is answers; anything else is lesson material."""
    from .. import english as eng

    api_key = bot.secrets.anthropic_api_key
    if not api_key:
        await message.reply("⚠️ ANTHROPIC_API_KEY is not set.", mention_author=False)
        return

    reference = message.reference.message_id if message.reference else None
    if reference:
        pending = await bot.english.pending_for(str(reference))
        if pending:
            await _grade_quiz(bot, message, pending)
            return

    async with message.channel.typing():
        try:
            await _ingest_lesson(bot, message, api_key)
        except eng.EnglishUnavailable as exc:
            log.error("english ingest failed: %s", exc)
            await message.reply(
                f"⚠️ Could not read that lesson: {exc}", mention_author=False
            )


async def _ingest_lesson(bot: AlliegentBot, message: discord.Message, api_key: str) -> None:
    from .. import english as eng

    material = eng.Material()
    sources: list[str] = []
    links = eng.urls_in(message.content)
    material.text = eng.URL_PATTERN.sub(" ", message.content).strip()
    if material.text:
        sources.append("text")

    for attachment in message.attachments:
        kind = (attachment.content_type or "").split(";")[0]
        data = await attachment.read()
        if kind == "application/pdf" or attachment.filename.lower().endswith(".pdf"):
            text = eng.pdf_text(data)
            if text:
                material.pdf_texts.append(text)
            else:
                material.scanned_pdfs.append(data)
            sources.append(attachment.filename)
        elif kind.startswith("image/"):
            material.images.append((kind, data))
            sources.append(attachment.filename)

    if not material.has_lesson:
        # Only a link. A reference page is background, not a lesson, so it
        # is attached to today's lesson rather than becoming a second one --
        # the PDF and its link usually arrive as two messages.
        if links:
            todays = await bot.english.lessons_on(bot.today())
            if todays:
                await bot.english.attach_reference(todays[-1].id, links[0])
                await message.reply(
                    f"🔗 Linked to today's lesson — {todays[-1].topic}",
                    mention_author=False,
                )
                return
        await message.reply(
            "⚠️ Nothing to review there yet — the lesson itself is in the PDF. "
            "Post the PDF, a screenshot or your notes; a reference link can come "
            "with it or after.",
            mention_author=False,
        )
        return

    for link in links:
        material.reference_urls.append(link)
        material.reference_texts.append(await eng.fetch_reference(link))
        sources.append(link)

    notes = await eng.extract(api_key, material)
    raw_text = "\n\n".join(
        part for part in [material.text, *material.pdf_texts] if part
    )
    _, expressions, mistakes = await bot.english.save_lesson(
        bot.today(), notes, raw_text, links[0] if links else None
    )
    await message.reply(
        eng.saved_message(notes["topic"], expressions, mistakes, sources),
        mention_author=False,
    )


async def _grade_quiz(bot: AlliegentBot, message: discord.Message, pending: list) -> None:
    from .. import english as eng

    answers = eng.split_answers(message.content, len(pending))
    expressions = [
        await bot.english.expression(review.expression_id) if review.expression_id else None
        for review in pending
    ]
    items = [
        (review.prompt, (expr.tutor_version or expr.phrase) if expr else "", answer)
        for review, expr, answer in zip(pending, expressions, answers, strict=True)
    ]
    async with message.channel.typing():
        try:
            grades = await eng.grade(bot.secrets.anthropic_api_key, items)
        except eng.EnglishUnavailable as exc:
            log.error("english grading failed: %s", exc)
            await message.reply(f"⚠️ Could not grade that: {exc}", mention_author=False)
            return

    rows = []
    for review, expr, answer, (result, feedback) in zip(
        pending, expressions, answers, grades, strict=True
    ):
        await bot.english.save_grade(review.id, answer, result, feedback)
        rows.append((review, expr, answer, result, feedback))
    for part in reports.chunk(eng.graded_message(rows)):
        await message.reply(part, mention_author=False)
