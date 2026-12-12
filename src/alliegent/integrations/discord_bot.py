"""Discord bot: slash commands plus the notifier the scheduled jobs push to."""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
from collections.abc import Coroutine
from datetime import date, datetime, time, timedelta
from pathlib import Path
from time import monotonic
from typing import Any

import discord
from discord import app_commands

from .. import ask as ask_module
from .. import assets as assets_module
from .. import channel_history, karrot, mood, reports
from ..agenda import AgendaService, Project, ProjectService
from ..chat import ChatAgent, strip_mentions
from ..config import Config, Secrets
from ..jobs import Jobs
from .calendar import make_range_source, make_source

log = logging.getLogger(__name__)


class AlliegentBot(discord.Client):
    def __init__(
        self,
        *,
        config: Config,
        agenda: AgendaService,
        projects: ProjectService | None,
        secrets: Secrets,
        karrot=None,
        expenses=None,
        assets=None,
        plans=None,
        retirement=None,
        costs=None,
        english=None,
        mood=None,
        guild_id: int = 0,
        enable_chat: bool = True,
    ) -> None:
        # message_content is a privileged intent, needed to read what someone
        # says when they mention the bot. It has to be enabled in the Discord
        # developer portal too; without it messages arrive with empty content
        # and the bot looks like it is ignoring you.
        chat_on = enable_chat and bool(secrets.anthropic_api_key)
        intents = discord.Intents.default()
        # #mood is read without a mention too, and needs no API key.
        intents.message_content = chat_on or (enable_chat and mood is not None)
        super().__init__(intents=intents)
        self.config = config
        self.agenda = agenda
        self.projects = projects
        self.karrot = karrot
        self.expenses = expenses
        self.assets = assets
        self.plans = plans
        self.retirement = retirement
        self.costs = costs
        self.english = english
        self.mood = mood
        self.secrets = secrets
        self.guild_id = guild_id
        self.tree = app_commands.CommandTree(self)
        # Which messages are /ask answers, so a reply to one carries it on.
        self.ask_threads = ask_module.Threads()
        self._tasks: set[asyncio.Task[None]] = set()
        self.chat = (
            ChatAgent(secrets.anthropic_api_key, agenda, config, secrets)
            if chat_on
            else None
        )
        self.jobs = Jobs(
            agenda,
            projects,
            config,
            self.notify,
            karrot=karrot,
            expenses=expenses,
            assets=assets,
            plans=plans,
            costs=costs,
            english=english,
            mood=mood,
            anthropic_api_key=secrets.anthropic_api_key,
            calendar_source=make_source(secrets),
            calendar_range=make_range_source(secrets),
            secrets=secrets,
            post_project=self.post_project,
        )
        _register(self)

    async def setup_hook(self) -> None:
        # Guild-scoped commands appear instantly; global ones take up to an hour.
        if self.guild_id:
            guild = discord.Object(id=self.guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("Slash commands synced to guild %s", self.guild_id)
        else:
            await self.tree.sync()
            log.info("Slash commands synced globally (may take up to 1 hour)")

    async def on_ready(self) -> None:
        log.info("Logged in as %s", self.user)

    async def on_message(self, message: discord.Message) -> None:
        """Answer when mentioned. Only when mentioned: reacting to everything
        would talk over conversations and bill for the privilege.

        One exception: the English review channel exists to receive lesson
        material, so everything posted there is read without a mention.
        """
        if message.author.bot:
            return
        # Before the chat agent, so a mention in #mood is still a check-in and
        # what is written there never goes to the model.
        mood_channel = self.secrets.discord_mood_channel_id
        if self.mood is not None and mood_channel and message.channel.id == mood_channel:
            await self._mood_message(message)
            return
        english_channel = self.secrets.discord_english_channel_id
        if self.english is not None and english_channel and message.channel.id == english_channel:
            await self._english_message(message)
            return

        # A reply to an /ask answer carries that conversation on, mention or
        # not. Before the chat agent: a reply pings the bot by default, and a
        # follow-up question must never reach the tools that change the agenda.
        ref = getattr(message, "reference", None)
        if ref is not None and ref.message_id and self.user is not None:
            turns = self.ask_threads.get(ref.message_id)
            if turns is not None:
                await self._ask_followup(message, turns)
                return

        if self.chat is None or self.user is None:
            return
        if message.author.bot or not self.user.mentioned_in(message):
            return
        # @everyone / @here mention the bot too, and are not addressed to it.
        if message.mention_everyone:
            return

        text = strip_mentions(message.content, self.user.id)
        if not text:
            return

        async with message.channel.typing():
            try:
                reply = await self.chat.respond(message.channel.id, text)
            except Exception as exc:
                log.exception("chat failed")
                reply = f"⚠️ Something went wrong: {type(exc).__name__}"
        for part in reports.chunk(reply):
            await message.reply(part, mention_author=False)

    async def ask(self, channel, question: str, turns=None) -> str:
        """An /ask answer for `channel`: its reports and the channels' recent
        messages (never #mood), read together, then the model's view."""
        started = monotonic()
        parent = getattr(channel, "parent_id", None)
        kind = ask_module.channel_kind(self.secrets, getattr(channel, "id", None), parent)
        context, history = await asyncio.gather(
            ask_module.gather_context(self.jobs, kind),
            channel_history.gather(self, self.secrets, now=datetime.now(self.config.tz)),
        )
        reports_took = monotonic() - started
        reply = await asyncio.wait_for(
            ask_module.answer(
                question, context, api_key=self.secrets.anthropic_api_key,
                today=self.today(), kind=kind, history=history, turns=turns,
            ),
            timeout=ask_module.ANSWER_TIMEOUT + 5,
        )
        # Where the time went, so a slow one can be told from a slow model.
        log.info(
            "ask in %s: reports %.1fs, answer %.1fs%s",
            kind or "an unrecognised channel", reports_took,
            monotonic() - started - reports_took,
            f", following {len(turns)} earlier" if turns else "",
        )
        return reply

    async def _ask_followup(self, message: discord.Message, turns) -> None:
        """A reply to an /ask answer: answered as part of that conversation."""
        text = strip_mentions(message.content, self.user.id) if self.user else message.content
        if not text:
            return
        if not self.secrets.anthropic_api_key:
            await message.reply("⚠️ ANTHROPIC_API_KEY is not set.", mention_author=False)
            return
        async with message.channel.typing():
            try:
                reply = await self.ask(message.channel, text, turns)
            except TimeoutError:
                log.warning("ask follow-up timed out")
                reply = "⚠️ That took too long, so I gave up. Try again in a minute."
                await message.reply(reply, mention_author=False)
                return
            except Exception:
                log.exception("ask follow-up failed")
                await message.reply("⚠️ I couldn't answer that just now.", mention_author=False)
                return
        sent = [
            await message.reply(part, mention_author=False, suppress_embeds=True)
            for part in reports.chunk(reply)
        ]
        self.ask_threads.remember([m.id for m in sent], [*turns, (text, reply)])

    async def notify(self, message: str, kind: str = "agenda") -> list[discord.Message]:
        """Push a scheduled message to the channel configured for `kind`.

        Returns what was sent, so a job can refer back to its own message --
        the English quiz reads answers as replies to it.
        """
        channel = await self._channel(kind)
        if channel is None:
            return []
        if isinstance(channel, discord.ForumChannel):
            # A forum takes posts, not messages. What would have been a message
            # in the channel goes to its Overview post instead.
            channel = await self._overview(channel)
        if not isinstance(channel, discord.abc.Messageable):
            log.error("Channel for %s is not messageable", kind)
            return []
        sent = []
        for part in reports.chunk(message):
            # Link previews would undo the point of a compact digest: five
            # articles means five cards, each taller than the entry itself.
            sent.append(await channel.send(part, suppress_embeds=True))
        return sent

    async def _channel(self, kind: str):
        try:
            channel_id = self.secrets.channel_for(kind)
        except RuntimeError as exc:
            log.error("%s", exc)
            return None
        channel = self.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(channel_id)
            except discord.HTTPException as exc:
                log.error("Cannot reach channel %s (%s): %s", channel_id, kind, exc)
                return None
        return channel

    async def _overview(self, forum: discord.ForumChannel) -> discord.Thread:
        """The forum post that stands in for the channel itself.

        Found by name, so it survives a restart without being stored
        anywhere, and made once if it is not there.
        """
        for thread in forum.threads:
            if thread.name == OVERVIEW:
                return thread
        async for thread in forum.archived_threads(limit=None):
            if thread.name == OVERVIEW:
                return thread
        made = await forum.create_thread(
            name=OVERVIEW,
            content="Where every project stands: /projects and the weekly stall "
            "check land here. Each project keeps its own post alongside.",
        )
        return made.thread

    async def post_project(self, thread_id: int | None, title: str, message: str) -> int | None:
        """Add a project's day to its forum post, making the post if need be.

        Returns the post's id, which the job keeps in Notion. A post that has
        gone -- deleted by hand -- is replaced rather than failing every night.
        """
        parts = reports.chunk(message)
        thread = None
        if thread_id:
            thread = self.get_channel(thread_id)
            if thread is None:
                try:
                    thread = await self.fetch_channel(thread_id)
                except (discord.NotFound, discord.Forbidden):
                    thread = None
        if thread is not None:
            for part in parts:
                await thread.send(part, suppress_embeds=True)
            return thread.id

        forum = await self._channel("build")
        if isinstance(forum, discord.ForumChannel):
            made = await forum.create_thread(
                name=title, content=parts[0], suppress_embeds=True
            )
            for part in parts[1:]:
                await made.thread.send(part, suppress_embeds=True)
            return made.thread.id
        # An ordinary channel: the day goes in it, named, with no post to keep.
        await self.notify(f"**{title}**\n{message}", "build")
        return None

    def today(self) -> date:
        return datetime.now(self.config.tz).date()

    async def _mood_message(self, message: discord.Message) -> None:
        """A #mood message is the day's check-in: a score, a note, a long entry
        or a voice memo. Nothing it says is logged or echoed back."""
        day = mood.checkin_day(datetime.now(self.config.tz))
        # "@alliegent 3" is a score too: a mention here is not a question.
        # Not strip_mentions, which joins lines -- and the line breaks are
        # what keep a multi-line entry from being read as a one-line note.
        content = message.content
        if self.user is not None:
            for form in (f"<@{self.user.id}>", f"<@!{self.user.id}>"):
                content = content.replace(form, "")
        reply = mood.parse_reply(content)
        voice = next(
            (a for a in message.attachments if (a.content_type or "").startswith("audio/")),
            None,
        )
        if voice is not None:
            try:
                async with message.channel.typing():
                    spoken = await self._transcribe(voice)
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
        entry = self.mood.record(
            day, score=reply.score, note=reply.note, raw_text=reply.raw_text
        )
        await message.reply(
            mood.confirmation(entry, wrote=reply.raw_text is not None),
            mention_author=False,
        )
        await self._mood_notice(day, " ".join(t for t in (content, reply.raw_text) if t))

    async def _mood_notice(self, day: date, written: str) -> None:
        """After a check-in: point to people if what was written says danger,
        otherwise send whichever offer the rules call for, if any."""
        if mood.mentions_crisis(written):
            # Every time, never on a cooldown: this is the one message that
            # must not be skipped for having been sent before.
            await self.notify(mood.SAFETY_NOW, "mood")
            self.mood.log_prompt(day, "safety")
            return
        notice = mood.due_notice(self.mood, day)
        if notice is not None:
            kind, text = notice
            await self.notify(text, "mood")
            self.mood.log_prompt(day, kind)

    async def _transcribe(self, attachment: discord.Attachment) -> str:
        """Transcribe on this machine; the audio is deleted straight after."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / (Path(attachment.filename).name or "memo.ogg")
            await attachment.save(path)
            return await asyncio.to_thread(
                mood.transcribe, path, self.config.mood.whisper_model
            )

    async def _english_message(self, message: discord.Message) -> None:
        """A reply to a quiz is answers; anything else is lesson material."""
        from .. import english as eng

        api_key = self.secrets.anthropic_api_key
        if not api_key:
            await message.reply("⚠️ ANTHROPIC_API_KEY is not set.", mention_author=False)
            return

        reference = message.reference.message_id if message.reference else None
        if reference:
            pending = await self.english.pending_for(str(reference))
            if pending:
                await self._grade_quiz(message, pending)
                return

        async with message.channel.typing():
            try:
                await self._ingest_lesson(message, api_key)
            except eng.EnglishUnavailable as exc:
                log.error("english ingest failed: %s", exc)
                await message.reply(
                    f"⚠️ Could not read that lesson: {exc}", mention_author=False
                )

    async def _ingest_lesson(self, message: discord.Message, api_key: str) -> None:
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
                todays = await self.english.lessons_on(self.today())
                if todays:
                    await self.english.attach_reference(todays[-1].id, links[0])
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
        _, expressions, mistakes = await self.english.save_lesson(
            self.today(), notes, raw_text, links[0] if links else None
        )
        await message.reply(
            eng.saved_message(notes["topic"], expressions, mistakes, sources),
            mention_author=False,
        )

    async def _grade_quiz(self, message: discord.Message, pending: list) -> None:
        from .. import english as eng

        answers = eng.split_answers(message.content, len(pending))
        expressions = [
            await self.english.expression(review.expression_id) if review.expression_id else None
            for review in pending
        ]
        items = [
            (review.prompt, (expr.tutor_version or expr.phrase) if expr else "", answer)
            for review, expr, answer in zip(pending, expressions, answers, strict=True)
        ]
        async with message.channel.typing():
            try:
                grades = await eng.grade(self.secrets.anthropic_api_key, items)
            except eng.EnglishUnavailable as exc:
                log.error("english grading failed: %s", exc)
                await message.reply(f"⚠️ Could not grade that: {exc}", mention_author=False)
                return

        rows = []
        for review, expr, answer, (result, feedback) in zip(
            pending, expressions, answers, grades, strict=True
        ):
            await self.english.save_grade(review.id, answer, result, feedback)
            rows.append((review, expr, answer, result, feedback))
        for part in reports.chunk(eng.graded_message(rows)):
            await message.reply(part, mention_author=False)

    def spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        """Run a slow command in the background.

        The task is held in a set until it finishes: asyncio only keeps a weak
        reference, so a task nothing holds can be garbage-collected mid-flight
        and simply never complete.
        """
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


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


# The #build forum's own post: what the channel said before it was a forum.
OVERVIEW = "Overview"


# Words that mean "take the value off" rather than "set it to this". Shared by
# every argument that can be cleared, so the habit carries from one to the next.
CLEAR_WORDS = {"none", "clear", "off", "없음", "-"}


def means_clear(text: str) -> bool:
    return text.strip().strip(".!,").casefold().replace(" ", "") in CLEAR_WORDS


def parse_time(text: str | None) -> time | None:
    """Accept '14:00', '2pm', '2:30 PM', '11AM', or a word meaning no time.

    Returns None both for "nothing given" and for "clear it": in a day ordered
    by time those are the same thing -- the item goes to the end -- so the
    caller does not have to tell them apart.
    """
    if not text:
        return None
    value = text.strip().strip(".!,").strip().casefold().replace(" ", "")
    if value in CLEAR_WORDS:
        return None
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", value)
    if not match:
        raise ValueError(
            f"Could not read a time from {text!r}. Try 14:00, 2pm, or 9:30am."
        )
    hour, minute, meridiem = int(match.group(1)), int(match.group(2) or 0), match.group(3)
    if meridiem:
        if not 1 <= hour <= 12:
            raise ValueError(f"{text!r} is not a valid 12-hour time.")
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{text!r} is not a valid time.")
    return time(hour, minute)


# Times people write into the task itself: "Cafe shift 11AM", "Dance class 7:10PM".
TITLE_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap]m)\b", re.IGNORECASE)


def time_in_title(title: str) -> time | None:
    """The clock time written into a title, if there is one.

    Items get typed as "Cafe shift 11AM" out of habit, and that reading is already
    the time the item happens at -- taking it means the day sorts correctly
    without anyone learning a new argument.
    """
    match = TITLE_TIME.search(title)
    if not match:
        return None
    try:
        return parse_time(
            f"{match.group(1)}:{match.group(2) or '00'}{match.group(3).lower()}"
        )
    except ValueError:
        return None


async def _add_to_calendar(
    bot: AlliegentBot, summary: str, day: date, clock: time | None
) -> str:
    """Mirror an agenda item into the calendar, reporting either way.

    The Notion row is already written by the time this runs, so a calendar
    failure must not read as the task having failed -- it is one line saying
    the calendar half did not happen, not an error for the whole command.
    """
    from .calendar import DEFAULT_EVENT_MINUTES, CalendarWriteError, create_event

    if clock is None:
        # No hour to put it at, so it becomes an all-day entry rather than an
        # arbitrary one; an all-day event in iCal ends the following midnight.
        start: date | datetime = day
        end: date | datetime = day + timedelta(days=1)
        shown = "all day"
    else:
        start = datetime.combine(day, clock, tzinfo=bot.config.tz)
        end = start + timedelta(minutes=DEFAULT_EVENT_MINUTES)
        shown = f"{reports.fmt_time(clock)}–{reports.fmt_time(end.time())}"

    try:
        where = await create_event(bot.secrets, summary, start, end)
    except CalendarWriteError as exc:
        return f"⚠️ Not added to the calendar: {exc}"
    except Exception as exc:
        log.exception("calendar write failed")
        return f"⚠️ Not added to the calendar: {type(exc).__name__}"
    return f"📅 Calendar — {where}, {shown}"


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


def split_numbers_and_when(text: str) -> tuple[str, str]:
    """Separate "1 overdue" into the numbers and the day that followed them.

    Discord fills one option at a time and only moves to the next when you
    press Tab, so typing the whole command in one go puts "1 overdue" into the
    numbers field -- and the reply was "Not a number: 'overdue'", which reads
    like the command is broken rather than like a typing rule was missed.

    Numbers come first, so everything from the first non-numeric word on is
    the day. Nothing is guessed here: the remainder goes through the same
    parser as the option would have.
    """
    words = text.replace(",", " ").split()
    cut = len(words)
    for index, word in enumerate(words):
        if not word.lstrip("+-").isdigit():
            cut = index
            break
    return " ".join(words[:cut]), " ".join(words[cut:])


def parse_numbers(text: str) -> list[int]:
    """Parse "3", "3,5", "3 5", or "3, 5" into [3, 5].

    Duplicates are dropped and the order the user typed is kept, so the reply
    reads back in the order they asked for.
    """
    seen: list[int] = []
    for chunk in text.replace(",", " ").split():
        try:
            value = int(chunk)
        except ValueError as exc:
            raise ValueError(f"Not a number: {chunk!r}") from exc
        if value not in seen:
            seen.append(value)
    if not seen:
        raise ValueError("Give at least one number.")
    return seen


OVERDUE_WORDS = {"overdue", "od", "late", "밀린", "지난"}


GROUP_WORDS = {
    "in progress": "started",
    "inprogress": "started",
    "in-progress": "started",
    "started": "started",
    "진행": "started",
    "진행중": "started",
    "to do": "todo",
    "todo": "todo",
    "to-do": "todo",
    "not started": "todo",
    "안함": "todo",
}


def _normalise(text: str) -> str:
    return " ".join(text.strip().casefold().replace("-", " ").split())


async def status_filter(bot: AlliegentBot, text: str) -> tuple[set[str], str]:
    """Turn a typed status into the set of statuses it names.

    Accepts a group ("in progress") or one exact status ("On hold"), because
    the two are equally natural to type and Notion's own grouping is what
    makes the first meaningful. Raises ValueError naming what is available --
    a filter that silently matches nothing looks like an empty backlog.
    """
    names = await bot.agenda.status_names()
    closed = await bot.agenda.closed()
    started = await bot.agenda.started()
    open_names = [n for n in names if n not in closed]

    wanted = _normalise(text)
    group = GROUP_WORDS.get(wanted)
    if group == "started":
        return started, "in progress"
    if group == "todo":
        return {n for n in open_names if n not in started}, "to do"

    for name in names:
        if _normalise(name) == wanted:
            return {name}, name

    raise ValueError(
        f"No status called {text!r}. Try: "
        + ", ".join([*open_names, "in progress", "to do"])
    )


async def resolve_category(bot: AlliegentBot, text: str) -> str:
    """Match a typed category to one the database already has.

    Case-insensitively, so the autocomplete's spelling is not something to
    reproduce by hand. Unknown names are refused rather than created: Notion
    would happily add a new select option, and a typo would become a category
    that quietly splits a filter in two.
    """
    names = await bot.agenda.category_names()
    if not names:
        raise ValueError("This agenda has no Category column.")
    wanted = _normalise(text)
    for name in names:
        if _normalise(name) == wanted:
            return name
    raise ValueError(f"No category called {text!r}. Try: " + ", ".join(names))


async def resolve_priority(bot: AlliegentBot, text: str) -> str:
    """Match a typed priority to one the database offers, as categories are.

    Refused rather than created when unknown, for the same reason: "Hgih"
    would become a fourth priority that no filter on High ever finds.
    """
    names = await bot.agenda.priority_names()
    if not names:
        raise ValueError("This agenda has no Priority column.")
    wanted = _normalise(text)
    for name in names:
        if _normalise(name) == wanted:
            return name
    raise ValueError(f"No priority called {text!r}. Try: " + ", ".join(names))


async def resolve_project(bot: AlliegentBot, text: str) -> Project:
    """Match a typed project name to an open project.

    The matching itself lives in `ProjectService.find`; this only turns "no
    projects database configured" into the same refusal the user gets from
    /projects, rather than an AttributeError in the log.
    """
    if bot.projects is None:
        raise ValueError("No projects database configured (NOTION_PROJECTS_DB_ID).")
    return await bot.projects.find(text)


def wants_overdue(when: str | None) -> bool:
    """Whether `when` names the backlog rather than a day.

    Kept separate from parse_day: the overdue list is not a date, and making
    it resolve to one would put every item on the same wrong day.
    """
    if not when:
        return False
    return when.strip().strip(".!,").casefold() in OVERDUE_WORDS


async def _resolve(
    bot: AlliegentBot, interaction: discord.Interaction, numbers: str, when: str | None
) -> tuple[list, date | None] | None:
    """Map typed numbers onto items, against a single snapshot.

    One fetch for the whole command: resolving each number separately would
    let an earlier completion or deletion shift the list under the later ones,
    so `/delete 3,5` would remove item 3 and then whatever slid into 5.

    `when` is a day, or "overdue" for the backlog. Overdue items span days, so
    the day comes back as None and callers that need one read it off each
    item -- which is the item's real date either way.
    """
    numbers, trailing = split_numbers_and_when(numbers)
    if trailing:
        if when and when.strip().casefold() != trailing.strip().casefold():
            await interaction.followup.send(
                f"⚠️ Two days given: {trailing!r} and {when!r}. Use one."
            )
            return None
        when = trailing

    try:
        wanted = parse_numbers(numbers)
    except ValueError as exc:
        await interaction.followup.send(f"⚠️ {exc}")
        return None

    if wants_overdue(when):
        day = None
        items = await bot.agenda.overdue(bot.today())
        empty = "⚠️ Nothing overdue."
        where = "The overdue list"
    else:
        try:
            day = parse_day(when, bot.today())
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return None
        items = await bot.agenda.items_on(day)
        empty = f"⚠️ Nothing scheduled on {reports.fmt_date(day)}."
        where = reports.fmt_date(day)

    if not items:
        await interaction.followup.send(empty)
        return None

    bad = [n for n in wanted if not 1 <= n <= len(items)]
    if bad:
        listed = ", ".join(str(n) for n in bad)
        await interaction.followup.send(
            f"⚠️ Out of range: {listed}. {where} has {len(items)} item(s)."
        )
        return None
    return [items[n - 1] for n in wanted], day


def _register(bot: AlliegentBot) -> None:
    tree = bot.tree

    @tree.command(name="today", description="Show today's agenda")
    async def today_cmd(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        day = bot.today()
        items = await bot.agenda.items_on(day)
        await _deliver(bot, interaction, reports.today_list(day, items), "agenda")

    @tree.command(name="tomorrow", description="Show tomorrow's agenda")
    async def tomorrow_cmd(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        day = bot.today() + timedelta(days=1)
        items = await bot.agenda.items_on(day)
        await _deliver(
            bot,
            interaction,
            reports.day_list(day, items, today=bot.today()),
            "agenda",
        )

    @tree.command(name="status", description="Progress for a day and its week")
    @app_commands.describe(when="Which day (defaults to today)")
    async def status_cmd(interaction: discord.Interaction, when: str | None = None) -> None:
        await interaction.response.defer()
        today = bot.today()
        try:
            day = parse_day(when, today)
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        monday = day - timedelta(days=day.weekday())
        todays = await bot.agenda.items_on(day)
        overdue = await bot.agenda.overdue(day)
        week = await bot.agenda.items_between(monday, monday + timedelta(days=6))
        await _deliver(
            bot,
            interaction,
            reports.status(day, todays, overdue, week, today=today),
            "agenda",
        )

    @tree.command(name="add", description="Add an item to the agenda")
    @app_commands.describe(
        task="What to add",
        # This is the only place a user finds out Korean words work, so they
        # belong here and not just in the README.
        when="오늘 / 내일 / 모레 / today / tomorrow / 2026-08-15 / 08-15 (default: today)",
        at="Time of day, e.g. 14:00 or 2pm. Without one it goes to the end of the day",
        category="Which category. Left out, it is guessed from how you filed this before",
        priority="How much it matters, e.g. High / Medium / Low. Optional",
        project="Which project this belongs to",
        cal="Also put it in the calendar. Off unless you say so",
    )
    async def add_cmd(
        interaction: discord.Interaction,
        task: str,
        when: str | None = None,
        at: str | None = None,
        category: str | None = None,
        priority: str | None = None,
        project: str | None = None,
        cal: bool = False,
    ) -> None:
        await interaction.response.defer()
        try:
            day = parse_day(when, bot.today())
            # A time typed into the task itself ("Cafe shift 11AM") is the same
            # information, so it counts -- otherwise the habit of writing it
            # there would quietly leave the day unordered.
            clock = parse_time(at) or time_in_title(task)
            filed_as = await resolve_category(bot, category) if category else None
            ranked = await resolve_priority(bot, priority) if priority else None
            belongs_to = await resolve_project(bot, project) if project else None
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return

        # Guessing only fills a gap: a category typed out is a decision, and
        # history should not get a vote against it.
        item = await bot.agenda.add_item(
            task,
            day,
            at=clock,
            category=filed_as,
            infer_category=filed_as is None,
            priority=ranked,
            project_id=belongs_to.id if belongs_to else None,
        )

        filed = f" · {item.category}" if item.category else ""
        if item.priority:
            filed += f" · {item.priority}"
        if belongs_to:
            filed += f" · {belongs_to.title}"
        when_text = reports.fmt_date(day)
        if clock:
            when_text += f" {reports.fmt_time(clock)}"
        lines = [f"✅ Added — **{item.title}** ({when_text}{filed})"]

        # Only when asked. Inferring it from the time looked right -- an item
        # at an hour is what a calendar is for -- but most timed rows turn out
        # to be shifts and classes already in the calendar, or chores that
        # merely happen at a time, and every one of them had to be deleted
        # twice. Saying `cal: True` is less work than that.
        if cal:
            lines.append(await _add_to_calendar(bot, item.title, day, clock))
        await interaction.followup.send("\n".join(lines))

    async def _category_options(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        try:
            names = await bot.agenda.category_names()
        except Exception:
            log.exception("category autocomplete failed")
            names = []
        typed = current.casefold()
        return [
            app_commands.Choice(name=name, value=name)
            for name in names
            if typed in name.casefold()
        ][:25]

    async def _priority_options(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        try:
            names = await bot.agenda.priority_names()
        except Exception:
            log.exception("priority autocomplete failed")
            names = []
        typed = current.casefold()
        return [
            app_commands.Choice(name=name, value=name)
            for name in names
            if typed in name.casefold()
        ][:25]

    async def _project_options(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Open projects, so the name never has to be typed from memory."""
        try:
            projects = await bot.projects.open_projects() if bot.projects else []
        except Exception:
            log.exception("project autocomplete failed")
            projects = []
        typed = current.casefold()
        return [
            app_commands.Choice(name=p.title, value=p.title)
            for p in projects
            if typed in p.title.casefold()
        ][:25]

    add_cmd.autocomplete("category")(_category_options)
    add_cmd.autocomplete("priority")(_priority_options)
    add_cmd.autocomplete("project")(_project_options)

    @tree.command(name="done", description="Mark items done by their listed number")
    @app_commands.describe(
        numbers="Number(s) from the list, e.g. 3 or 3,5",
        when="Which list: a day like tomorrow or 08-15, or `overdue` (defaults to today)",
    )
    async def done_cmd(
        interaction: discord.Interaction, numbers: str, when: str | None = None
    ) -> None:
        await interaction.response.defer()
        resolved = await _resolve(bot, interaction, numbers, when)
        if resolved is None:
            return
        chosen, day = resolved

        # Canceled counts as closed, not as done: /done on it means it happened
        # after all, so it is marked rather than reported as already done.
        already = [i.title for i in chosen if i.done and not i.canceled]
        marked = []
        for item in chosen:
            if item.done and not item.canceled:
                continue
            await bot.agenda.set_done(item.id)
            marked.append(item.title)

        # The date goes in the confirmation: numbers are per-day, so naming the
        # day is what makes a wrong one obvious straight away.
        lines = []
        if marked:
            titles = ", ".join(f"**{t}**" for t in marked)
            lines.append(f"✅ Done — {titles} ({reports.fmt_date(day)})")
        if already:
            lines.append("Already done — " + ", ".join(already))
        await interaction.followup.send("\n".join(lines))

    @tree.command(
        name="delete", description="Move items to Notion's trash by their listed number"
    )
    @app_commands.describe(
        numbers="Number(s) from the list, e.g. 3 or 3,5",
        when="Which list: a day like tomorrow or 08-15, or `overdue` (defaults to today)",
    )
    async def delete_cmd(
        interaction: discord.Interaction, numbers: str, when: str | None = None
    ) -> None:
        await interaction.response.defer()
        resolved = await _resolve(bot, interaction, numbers, when)
        if resolved is None:
            return
        chosen, day = resolved

        for item in chosen:
            await bot.agenda.trash(item.id)
        titles = ", ".join(f"**{i.title}**" for i in chosen)
        await interaction.followup.send(
            f"🗑️ Moved to trash — {titles} ({reports.fmt_date(day)}, "
            "recoverable in Notion)"
        )

    @tree.command(
        name="cleanup",
        description="Calendar rows whose event is gone: list them, or cancel/delete by number",
    )
    @app_commands.describe(
        numbers="Number(s) from the cleanup list, e.g. 1 or 1,3. Leave out to show the list",
        action="cancel (default) marks them Canceled; delete moves them to Notion's trash",
    )
    @app_commands.choices(action=[
        app_commands.Choice(name="cancel", value="cancel"),
        app_commands.Choice(name="delete", value="delete"),
    ])
    async def cleanup_cmd(
        interaction: discord.Interaction, numbers: str | None = None,
        action: str = "cancel",
    ) -> None:
        from ..calendar_cleanup import apply

        await interaction.response.defer()
        if not numbers or not numbers.strip():
            message = await bot.jobs.calendar_cleanup()
            await interaction.followup.send(
                message or "✨ Nothing to clean up: every calendar row still has its event."
            )
            return
        # "1,3 delete" typed into one field, as with /done's day.
        numbers, trailing = split_numbers_and_when(numbers)
        if trailing.strip().casefold() in {"delete", "cancel"}:
            action = trailing.strip().casefold()
        elif trailing:
            await interaction.followup.send(f"⚠️ Not a number: {trailing!r}")
            return
        try:
            wanted = parse_numbers(numbers)
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        path = bot.config.calendar_import.resolved_cleanup_path
        await interaction.followup.send(await apply(bot.agenda, path, wanted, action))

    @tree.command(
        name="change",
        description="Change an item's day, time, category, priority, project or name",
    )
    @app_commands.describe(
        numbers="Which items, by their listed number (3 or 3,5)",
        day="New day, e.g. 내일 / tomorrow / 08-20",
        at="New time: 14:00, 2pm, or 'none' to clear it and send it to the end",
        category="New category",
        priority="New priority, or 'none' to clear it",
        project="Which project it belongs to, or 'none' to unlink it",
        name="New title. One item at a time, since it replaces the title outright",
        frm="Which list they're on now: a day, or `overdue` (defaults to today)",
    )
    @app_commands.rename(frm="from")
    async def change_cmd(
        interaction: discord.Interaction,
        numbers: str,
        day: str | None = None,
        at: str | None = None,
        category: str | None = None,
        priority: str | None = None,
        project: str | None = None,
        name: str | None = None,
        frm: str | None = None,
    ) -> None:
        await interaction.response.defer()
        if not any((day, at, category, priority, project, name)):
            await interaction.followup.send(
                "⚠️ Say what to change: `day`, `at`, `category`, `priority`, `project` "
                "or `name`."
            )
            return

        resolved = await _resolve(bot, interaction, numbers, frm)
        if resolved is None:
            return
        items, source = resolved

        try:
            target = parse_day(day, bot.today()) if day else None
            # Parsed even when unchanged, so a bad time is refused before any
            # of the other edits have been written.
            clock = parse_time(at) if at else None
            filed_as = await resolve_category(bot, category) if category else None
            unrank = bool(priority) and means_clear(priority)
            ranked = (
                await resolve_priority(bot, priority) if priority and not unrank else None
            )
            # "none" unlinks; any other word has to name a project that exists.
            unlink = bool(project) and means_clear(project)
            belongs_to = (
                await resolve_project(bot, project) if project and not unlink else None
            )
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return

        if name and len(items) > 1:
            await interaction.followup.send(
                "⚠️ `name` replaces a title outright, so it takes one item at a time."
            )
            return

        changes: list[str] = []
        for item in items:
            # The item's own day, not the argument: an overdue item keeps the
            # day it was scheduled for, and for a day list the two are equal.
            on = target or item.day or source or bot.today()
            if target or at:
                # One write for both, since they are one Notion date property:
                # setting them separately would clear whichever went second.
                await bot.agenda.set_time(item.id, on, clock if at else item.at)
            if filed_as:
                await bot.agenda.set_category(item.id, filed_as)
            if priority:
                await bot.agenda.set_priority(item.id, ranked)
            if project:
                await bot.agenda.set_project(
                    item.id, belongs_to.id if belongs_to else None
                )
            if name:
                await bot.agenda.rename(item.id, name)

        if name:
            changes.append(f"name → **{name}**")
        if target:
            changes.append(f"{reports.fmt_date(source) if source else 'its day'} → "
                           f"**{reports.fmt_date(target)}**")
        if at:
            changes.append(f"time → **{reports.fmt_time(clock) if clock else 'end of day'}**")
        if filed_as:
            changes.append(f"category → **{filed_as}**")
        if priority:
            changes.append(f"priority → **{ranked}**" if ranked else "priority cleared")
        if project:
            changes.append(
                f"project → **{belongs_to.title}**" if belongs_to else "project cleared"
            )

        titles = ", ".join(f"**{item.title}**" for item in items)
        await interaction.followup.send(f"✏️ {titles} — " + ", ".join(changes))

    change_cmd.autocomplete("category")(_category_options)
    change_cmd.autocomplete("priority")(_priority_options)
    change_cmd.autocomplete("project")(_project_options)

    @tree.command(name="overdue", description="Show overdue, unfinished items")
    @app_commands.describe(
        status="Only items with this status, e.g. In progress (default: all)"
    )
    async def overdue_cmd(
        interaction: discord.Interaction, status: str | None = None
    ) -> None:
        await interaction.response.defer()
        items = await bot.agenda.overdue(bot.today())

        keep: set[str] | None = None
        label = ""
        if status:
            try:
                keep, label = await status_filter(bot, status)
            except ValueError as exc:
                await interaction.followup.send(f"⚠️ {exc}")
                return

        await _deliver(
            bot, interaction, reports.overdue_list(items, keep=keep, label=label), "agenda"
        )

    @overdue_cmd.autocomplete("status")
    async def _overdue_status_options(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Offer the database's own statuses, so none has to be remembered.

        Read from Notion rather than listed here: the statuses are the user's
        to rename, and a hardcoded list would go stale silently.
        """
        try:
            closed = await bot.agenda.closed()
            names = [n for n in await bot.agenda.status_names() if n not in closed]
        except Exception:
            log.exception("status autocomplete failed")
            names = []
        options = ["In progress", "To do", *names]
        seen = list(dict.fromkeys(options))
        typed = current.casefold()
        return [
            app_commands.Choice(name=option, value=option)
            for option in seen
            if typed in option.casefold()
        ][:25]

    karrot_group = app_commands.Group(
        name="karrot", description="Second-hand listings"
    )
    tree.add_command(karrot_group)

    async def _karrot_items(interaction: discord.Interaction):
        """The numbered working set, or None when the feature is off.

        One number space for everything that still needs a hand -- listed,
        reserved, and sold-but-unpaid. A sold and settled item is readable but
        not actionable, so numbering it would only compete with these.
        """
        if bot.karrot is None:
            await interaction.followup.send(
                "⚠️ NOTION_KARROT_DB_ID is not set."
            )
            return None
        return await bot.karrot.open_items(bot.today())

    async def _karrot_pick(interaction: discord.Interaction, number: int):
        items = await _karrot_items(interaction)
        if items is None:
            return None
        if not 1 <= number <= len(items):
            await interaction.followup.send(
                f"⚠️ Out of range: 1–{len(items)}. Run `/karrot list` to see the numbers."
            )
            return None
        return items[number - 1]

    @karrot_group.command(name="list", description="Show listings")
    @app_commands.describe(
        status="Listed / Reserved / Sold (default: everything still to handle)"
    )
    async def karrot_list(
        interaction: discord.Interaction, status: str | None = None
    ) -> None:
        await interaction.response.defer()
        if bot.karrot is None:
            await interaction.followup.send("⚠️ NOTION_KARROT_DB_ID is not set.")
            return
        today = bot.today()
        if status:
            try:
                items = await bot.karrot.by_status(status.strip().title())
            except ValueError as exc:
                await interaction.followup.send(f"⚠️ {exc}")
                return
            # 번호는 처리 대상 목록에만 붙는다. 상태별 조회는 읽기용이라
            # 번호를 붙이면 다른 목록의 번호와 충돌한다.
            message = karrot.read_only_list(items, today, title=status.strip().title())
        else:
            items = await bot.karrot.open_items(today)
            message = karrot.item_list(items, today)
        await _deliver(bot, interaction, message, "karrot")

    @karrot_group.command(name="add", description="List a new item")
    @app_commands.describe(
        name="Item name",
        price="Price in won",
        category=(
            "Games / Clothing / Electronics / Ballet / Beauty / Stationery"
            " / Accessories / Other"
        ),
    )
    async def karrot_add(
        interaction: discord.Interaction,
        name: str,
        price: int,
        category: str | None = None,
    ) -> None:
        await interaction.response.defer()
        if bot.karrot is None:
            await interaction.followup.send("⚠️ NOTION_KARROT_DB_ID is not set.")
            return
        try:
            item = await bot.karrot.add(name, price, bot.today(), category)
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        filed = f" · {item.category}" if item.category else ""
        await interaction.followup.send(f"🥕 Listed — **{item.name}** ({item.won}{filed})")

    @karrot_group.command(name="sold", description="Mark an item sold")
    @app_commands.describe(
        number="Number from /karrot list", paid="True if the money has arrived"
    )
    async def karrot_sold(
        interaction: discord.Interaction, number: int, paid: bool = False
    ) -> None:
        await interaction.response.defer()
        item = await _karrot_pick(interaction, number)
        if item is None:
            return
        await bot.karrot.mark_sold(item, bot.today(), paid=paid)
        tail = "" if paid else " · awaiting payment"
        await interaction.followup.send(f"💰 Sold — **{item.name}** ({item.won}{tail})")

    @karrot_group.command(name="sent", description="Mark an item posted to the buyer")
    @app_commands.describe(number="Number from /karrot list")
    async def karrot_sent(interaction: discord.Interaction, number: int) -> None:
        await interaction.response.defer()
        item = await _karrot_pick(interaction, number)
        if item is None:
            return
        await bot.karrot.mark_sent(item)
        await interaction.followup.send(f"📦 Sent — **{item.name}** ({item.won})")

    @karrot_group.command(name="paid", description="Confirm payment received")
    @app_commands.describe(number="Number from /karrot list")
    async def karrot_paid(interaction: discord.Interaction, number: int) -> None:
        await interaction.response.defer()
        item = await _karrot_pick(interaction, number)
        if item is None:
            return
        await bot.karrot.mark_paid(item)
        await interaction.followup.send(f"✅ Paid — **{item.name}** ({item.won})")

    @karrot_group.command(name="sales", description="Revenue by week, month and year")
    async def karrot_sales(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if bot.karrot is None:
            await interaction.followup.send("⚠️ NOTION_KARROT_DB_ID is not set.")
            return
        today = bot.today()
        data = await bot.karrot.sales(today)
        spending = await bot.expenses.spending(today) if bot.expenses else None
        await _deliver(
            bot, interaction, karrot.sales_message(data, today, spending), "karrot"
        )

    @karrot_group.command(name="spent", description="Record a selling cost: an ad or packaging")
    @app_commands.describe(
        amount="How much, in won",
        kind="What it was for",
        note="Optional note",
        when="When it was spent (defaults to today)",
    )
    @app_commands.choices(
        kind=[
            app_commands.Choice(name=karrot.ADS, value=karrot.ADS),
            app_commands.Choice(name=karrot.PACKAGING, value=karrot.PACKAGING),
        ]
    )
    async def karrot_spent(
        interaction: discord.Interaction,
        amount: int,
        kind: str,
        note: str | None = None,
        when: str | None = None,
    ) -> None:
        await interaction.response.defer()
        if bot.expenses is None:
            await interaction.followup.send("⚠️ NOTION_KARROT_EXPENSES_DB_ID is not set.")
            return
        try:
            day = parse_day(when, bot.today())
            expense = await bot.expenses.add(amount, kind, day, note=note or "")
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return

        spending = await bot.expenses.spending(bot.today())
        await interaction.followup.send(
            f"🧾 Recorded — {expense.kind} ₩{expense.amount:,} "
            f"({reports.fmt_date(day)})\n"
            f"_This week: ₩{spending['periods']['this_week']:,} · "
            f"all time: ₩{spending['total']:,}_"
        )

    @karrot_group.command(name="bought", description="Record something you bought on Karrot")
    @app_commands.describe(
        item="What you bought",
        amount="How much, in won",
        when="When you bought it (defaults to today)",
        note="Optional note",
    )
    async def karrot_bought(
        interaction: discord.Interaction,
        item: str,
        amount: int,
        when: str | None = None,
        note: str | None = None,
    ) -> None:
        # Its own command rather than a third choice on /karrot spent: that one
        # records what selling cost, and a purchase filed there by mistake
        # would come off Net and read as a bad week of selling.
        await interaction.response.defer()
        if bot.expenses is None:
            await interaction.followup.send("⚠️ NOTION_KARROT_EXPENSES_DB_ID is not set.")
            return
        try:
            day = parse_day(when, bot.today())
            expense = await bot.expenses.add(
                amount, karrot.PURCHASE, day, name=item, note=note or ""
            )
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return

        bought = (await bot.expenses.spending(bot.today()))["purchases"]
        await interaction.followup.send(
            f"🛒 Recorded — **{expense.name}** ₩{expense.amount:,} "
            f"({reports.fmt_date(day)})\n"
            f"_Bought this week: ₩{bought['periods']['this_week']:,} · "
            f"all time: ₩{bought['total']:,}_"
        )

    @karrot_group.command(name="summary", description="Totals for the whole database")
    async def karrot_summary(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if bot.karrot is None:
            await interaction.followup.send("⚠️ NOTION_KARROT_DB_ID is not set.")
            return
        today = bot.today()
        data = await bot.karrot.summary(today)
        await _deliver(bot, interaction, karrot.summary_message(data, today), "karrot")

    assets_group = app_commands.Group(
        name="assets", description="Weekly asset snapshots"
    )
    tree.add_command(assets_group)

    @assets_group.command(name="show", description="The latest snapshot and what changed")
    async def assets_show(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if bot.assets is None:
            await interaction.followup.send("⚠️ NOTION_ASSETS_DB_ID is not set.")
            return
        history = await bot.assets.history()
        if not history:
            await interaction.followup.send(
                "No records yet. Add a row to the Assets database in Notion."
            )
            return
        current = history[-1]
        previous = history[-2] if len(history) > 1 else None
        await _deliver(
            bot,
            interaction,
            assets_module.snapshot_message(current, previous),
            "assets",
        )

    @assets_group.command(name="trend", description="Recent snapshots, oldest first")
    @app_commands.describe(weeks="How many to show (default 8)")
    async def assets_trend(interaction: discord.Interaction, weeks: int = 8) -> None:
        await interaction.response.defer()
        if bot.assets is None:
            await interaction.followup.send("⚠️ NOTION_ASSETS_DB_ID is not set.")
            return
        history = await bot.assets.history()
        await _deliver(
            bot, interaction, assets_module.trend_message(history, weeks), "assets"
        )

    @assets_group.command(
        name="plan", description="The latest snapshot against the month it is heading for"
    )
    async def assets_plan(interaction: discord.Interaction) -> None:
        # Read-only: no link, no Revised. The monthly check owns those, and a
        # look taken mid-month must not change what it finds on the 1st.
        await interaction.response.defer()
        if bot.plans is None or bot.assets is None:
            await interaction.followup.send(
                "⚠️ Needs NOTION_ASSETS_DB_ID and NOTION_PLANS_DB_ID."
            )
            return
        from ..plans import current_standing

        message = await current_standing(bot.plans, bot.assets, bot.config)
        await _deliver(bot, interaction, message, "assets")

    @assets_group.command(
        name="gain", description="Record a realised gain on foreign shares, e.g. an ESPP sale"
    )
    @app_commands.describe(
        amount="Gain in won. A loss as a negative number",
        month="YYYY-MM the sale was in (defaults to this month)",
    )
    async def assets_gain(
        interaction: discord.Interaction, amount: int, month: str | None = None
    ) -> None:
        await interaction.response.defer()
        if bot.plans is None:
            await interaction.followup.send("⚠️ NOTION_PLANS_DB_ID is not set.")
            return
        from ..plans import month_of, record_gain

        try:
            text = await record_gain(
                bot.plans, (month or month_of(bot.today())).strip(), amount, bot.config
            )
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        # A write confirmation, answered in place like /add: routing one line
        # to another channel would make every entry two messages.
        await interaction.followup.send(text)

    @assets_group.command(
        name="retirement", description="Pensions and other income after work, in won a month"
    )
    async def assets_retirement(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if bot.retirement is None:
            await interaction.followup.send(
                "⚠️ Needs NOTION_ASSETS_DB_ID and NOTION_RETIREMENT_DB_ID."
            )
            return
        from ..retirement import retirement_message
        from .fx import FxError, Rates

        sources = await bot.retirement.sources()
        rates, day, problem = None, None, None
        try:
            rates, day = await Rates().to_won({s.currency for s in sources if s.known})
        except FxError as exc:
            problem = str(exc)
        message = retirement_message(sources, rates, day, rate_problem=problem)
        await _deliver(bot, interaction, message, "assets")

    @tree.command(name="ask", description="Ask alliegent; it reads the reports and the channels")
    @app_commands.describe(question="What you want to know or an opinion on")
    async def ask_cmd(interaction: discord.Interaction, question: str) -> None:
        # Answered where it is asked, in whichever channel: an opinion belongs to
        # the conversation it was asked in, so it is never routed elsewhere.
        await interaction.response.defer()
        if not bot.secrets.anthropic_api_key:
            await interaction.followup.send("⚠️ ANTHROPIC_API_KEY is not set.")
            return
        # Everything that can fail is inside: after defer(), an error that
        # escapes leaves "thinking…" showing until Discord gives up on it.
        try:
            reply = await bot.ask(interaction.channel, question)
        except TimeoutError:
            log.warning("ask timed out")
            await interaction.followup.send(
                "⚠️ That took too long, so I gave up. Try again in a minute."
            )
            return
        except Exception:
            log.exception("ask failed")
            await interaction.followup.send("⚠️ I couldn't answer that just now.")
            return
        # Kept, so replying to the answer carries the conversation on.
        sent = [
            await interaction.followup.send(part, suppress_embeds=True, wait=True)
            for part in reports.chunk(reply)
        ]
        bot.ask_threads.remember([m.id for m in sent if m is not None], [(question, reply)])

    projects_group = app_commands.Group(
        name="build", description="Build: projects' weeks, days and status, and tool costs"
    )
    tree.add_command(projects_group)

    async def _no_projects(interaction: discord.Interaction) -> bool:
        if bot.projects is None:
            await interaction.followup.send(
                "⚠️ No projects database configured (NOTION_PROJECTS_DB_ID)."
            )
            return True
        return False

    @projects_group.command(
        name="costs",
        description="Last month's cost, the year so far and the year expected",
    )
    @app_commands.describe(month="YYYY-MM to report (defaults to last month)")
    async def build_costs_command(
        interaction: discord.Interaction, month: str | None = None
    ) -> None:
        await interaction.response.defer()
        if bot.costs is None:
            await interaction.followup.send("⚠️ NOTION_BUILD_TOOLS_DB_ID is not set.")
            return
        from ..build_costs import parse_month

        try:
            when = parse_month(month) if month else None
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        await _deliver(bot, interaction, await bot.jobs.build_costs(when), "build")

    @projects_group.command(
        name="tools", description="The tools as they stand, a month each in won"
    )
    async def build_tools_command(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if bot.costs is None:
            await interaction.followup.send("⚠️ NOTION_BUILD_TOOLS_DB_ID is not set.")
            return
        await _deliver(bot, interaction, await bot.jobs.build_tools(), "build")

    @projects_group.command(
        name="spend", description="Record what a usage-billed tool charged for a month"
    )
    @app_commands.describe(
        tool="A tool billed by usage",
        amount="The charge, in the tool's own currency",
        month="YYYY-MM it was for (defaults to this month)",
        note="Optional note, e.g. Monthly Invoice",
    )
    async def build_spend_command(
        interaction: discord.Interaction,
        tool: str,
        amount: float,
        month: str | None = None,
        note: str | None = None,
    ) -> None:
        await interaction.response.defer()
        if bot.costs is None:
            await interaction.followup.send("⚠️ NOTION_BUILD_TOOLS_DB_ID is not set.")
            return
        from decimal import Decimal

        from ..build_costs import month_bounds, parse_month

        try:
            if amount <= 0:
                raise ValueError("Give the charge as a positive amount.")
            when = parse_month(month) if month else month_bounds(bot.today())[0]
            found = await bot.costs.find(tool)
            total = await bot.costs.record_spend(
                found, when, Decimal(str(amount)), note or ""
            )
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        # A write confirmation, answered in place like /assets gain.
        await interaction.followup.send(
            f"🧾 Recorded — **{found.name}** {found.currency} {amount:,.2f} "
            f"({when.strftime('%Y-%m')})\n"
            f"_That month so far: {found.currency} {total:,.2f}_"
        )

    async def _metered_tool_options(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """The tools that are billed by usage, since only those take a charge."""
        try:
            tools = await bot.costs.tools() if bot.costs else []
        except Exception:
            log.exception("tool autocomplete failed")
            tools = []
        typed = current.casefold()
        return [
            app_commands.Choice(name=t.name, value=t.name)
            for t in tools
            if t.metered and typed in t.name.casefold()
        ][:25]

    build_spend_command.autocomplete("tool")(_metered_tool_options)

    @projects_group.command(
        name="summary", description="Every open project's last seven days"
    )
    async def projects_summary(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if await _no_projects(interaction):
            return
        message = await bot.jobs.build_project_week()
        await _deliver(bot, interaction, message or "No open projects.", "build")

    @projects_group.command(
        name="open", description="What is in review and to do, in every project"
    )
    async def projects_open(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if await _no_projects(interaction):
            return
        message = await bot.jobs.build_project_open()
        await _deliver(bot, interaction, message or "Nothing open in any project.", "build")

    @projects_group.command(
        name="log", description="What a project got done today, as tonight's post will say"
    )
    @app_commands.describe(project="Which project")
    async def projects_log(interaction: discord.Interaction, project: str) -> None:
        await interaction.response.defer()
        if await _no_projects(interaction):
            return
        try:
            found = await bot.projects.find(project)
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        if not found.repos:
            await interaction.followup.send(
                f"⚠️ {found.title} has no GitHub repository in the Projects database."
            )
            return
        logs, _ = await bot.jobs.build_project_logs(only=found.id)
        message = logs[0][1] if logs else f"Nothing done on {found.title} today, yet."
        await _deliver(bot, interaction, f"**{found.title}**\n{message}", "build")

    @projects_group.command(name="status", description="Set a project's status in Notion")
    @app_commands.describe(project="Which project", status="The new status")
    async def projects_status(
        interaction: discord.Interaction, project: str, status: str
    ) -> None:
        await interaction.response.defer()
        if await _no_projects(interaction):
            return
        try:
            # Done ones included, so a finished project can be reopened.
            found = await bot.projects.find(project, include_done=True)
            name = await bot.projects.set_status(found.id, status)
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        # A write confirmation, answered in place like /add.
        await interaction.followup.send(f"📂 **{found.title}** → {name}")

    projects_log.autocomplete("project")(_project_options)
    projects_status.autocomplete("project")(_project_options)

    @projects_status.autocomplete("status")
    async def _project_status_options(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        try:
            names = await bot.projects.status_names() if bot.projects else []
        except Exception:
            log.exception("project status autocomplete failed")
            names = []
        typed = current.casefold()
        return [
            app_commands.Choice(name=name, value=name)
            for name in names
            if typed in name.casefold()
        ][:25]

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
        await bot._mood_notice(day, note or "")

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

    @tree.command(name="brief", description="Run the daily brief now")
    async def brief_cmd(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await _deliver(bot, interaction, await bot.jobs.build_daily_brief(), "agenda")

    @tree.command(name="news", description="Fetch today's AI news digest now")
    async def news_cmd(interaction: discord.Interaction) -> None:
        # Searching the web and writing ten summaries takes minutes, not
        # seconds. Waiting on it would leave the invoker watching a spinner
        # with no idea whether anything is happening, so acknowledge now and
        # let the digest arrive in its channel when it's ready.
        await interaction.response.send_message(
            "🔎 Searching — the digest will land in the news channel shortly.",
            ephemeral=True,
        )

        async def run() -> None:
            digest = await bot.jobs.build_ai_news()
            if digest is None:
                await interaction.followup.send(
                    "⚠️ Couldn't fetch the news digest — check the logs.",
                    ephemeral=True,
                )
                return
            await bot.notify(digest, "news")

        bot.spawn(run())

    @tree.error
    async def on_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        log.exception("Command failed", exc_info=error)
        message = f"⚠️ Something went wrong.\n```{error}```"
        if interaction.response.is_done():
            await interaction.followup.send(message)
        else:
            await interaction.response.send_message(message, ephemeral=True)
