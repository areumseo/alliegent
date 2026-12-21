"""Natural-language input on Discord: read a line, preview it, wait for Add.

Which messages are read: every message in the agenda channel (and its
threads), and elsewhere only those that mention the bot. #mood and the
English channel are routed away in `on_message` before this is reached, and
so are replies to /ask answers.

What happens to one:
- add_task: a preview with Add / Cancel and a category menu. Nothing is
  written until Add, which calls the same code as /add. Cancel, or no tap
  within `preview_minutes`, does nothing.
- query_tasks: answered at once, with the same lists the slash commands show.
- anything else: handed to the chat agent when the bot was mentioned, and
  answered with a pointer to the commands otherwise.

Each message is read once (by id, kept across restarts), and each preview
is acted on once. The buttons carry the message id in their custom id and
are answered from `on_interaction`, so a preview made before a restart still
answers -- with "expired" if its time is up -- instead of failing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time as clock
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import discord

from .. import nl_input, reports
from ..nl_input import Clarify, Draft, ParseError, Vocabulary

if TYPE_CHECKING:
    from .discord_bot import AlliegentBot

log = logging.getLogger(__name__)

PREFIX = "nl"
NO_CATEGORY = "__none__"
# Message ids are kept this long: far past any redelivery or edit-replay.
SEEN_SECONDS = 2 * 86400

FALLBACK = (
    "I didn't catch that. Here I can add a task (\u201cbuy milk tomorrow\u201d) "
    "or show what's on (\u201cwhat's left this week?\u201d). For the rest: "
    "`/add`, `/done`, `/delete`, `/change`, or mention me."
)
FAILED = (
    "⚠️ I couldn't read that just now. `/add task:… when:…` works in the meantime."
)


class _JsonFile:
    """A small dict kept in a JSON file. Rewritten whole on every change:
    these hold a handful of entries, and a torn write loses only those."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.data: dict[str, Any] = json.loads(path.read_text())
        except FileNotFoundError:
            self.data = {}
        except Exception:
            log.exception("unreadable %s; starting empty", path)
            self.data = {}

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False))
            tmp.replace(self.path)
        except Exception:
            log.exception("could not write %s", self.path)


class Seen(_JsonFile):
    def first_time(self, message_id: int, now: float | None = None) -> bool:
        """True once per message id; every later call says False."""
        now = clock.time() if now is None else now
        self.data = {k: t for k, t in self.data.items() if now - t < SEEN_SECONDS}
        key = str(message_id)
        if key in self.data:
            return False
        self.data[key] = now
        self.save()
        return True


class Pending(_JsonFile):
    """Previews waiting for a tap, by the id of the message they answer."""

    def put(self, key: int, draft: Draft, author_id: int, expires: float) -> None:
        self.data[str(key)] = {
            "draft": draft.to_json(),
            "author": author_id,
            "expires": expires,
        }
        self.save()

    def get(self, key: int) -> dict[str, Any] | None:
        return self.data.get(str(key))

    def take(self, key: int) -> dict[str, Any] | None:
        """Remove and return an entry. Whoever takes it acts on it; a second
        tap finds nothing, so a preview never adds twice."""
        entry = self.data.pop(str(key), None)
        if entry is not None:
            self.save()
        return entry

    def expired(self, now: float) -> list[int]:
        return [int(k) for k, v in self.data.items() if v["expires"] <= now]


def custom_id(action: str, key: int) -> str:
    return f"{PREFIX}:{action}:{key}"


def read_custom_id(value: str) -> tuple[str, int] | None:
    parts = value.split(":")
    if len(parts) != 3 or parts[0] != PREFIX:
        return None
    try:
        return parts[1], int(parts[2])
    except ValueError:
        return None


class PreviewView(discord.ui.View):
    """Add / Cancel and the category menu. The items carry no callbacks:
    `NLInput.on_component` answers them, so they work across a restart.
    The view is kept only to clear the buttons when its time runs out."""

    def __init__(self, nl: NLInput, key: int, draft: Draft, categories: tuple[str, ...]):
        super().__init__(timeout=nl.preview_seconds)
        self.nl = nl
        self.key = key
        self.message: discord.Message | None = None
        self.add_item(
            discord.ui.Button(
                label="Add", style=discord.ButtonStyle.success, custom_id=custom_id("add", key)
            )
        )
        self.add_item(
            discord.ui.Button(
                label="Cancel",
                style=discord.ButtonStyle.secondary,
                custom_id=custom_id("cancel", key),
            )
        )
        if categories:
            options = [
                discord.SelectOption(
                    label=name, value=name, default=name == draft.category
                )
                for name in categories[:24]
            ]
            options.append(
                discord.SelectOption(
                    label="No category", value=NO_CATEGORY, default=draft.category is None
                )
            )
            self.add_item(
                discord.ui.Select(
                    custom_id=custom_id("cat", key),
                    placeholder="Category",
                    options=options,
                )
            )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # Answered in on_interaction; the view itself does nothing with a tap.
        return False

    async def on_timeout(self) -> None:
        await self.nl.expire(self.key, self.message)


class NLInput:
    def __init__(self, bot: AlliegentBot, api_key: str, ledger=None) -> None:
        self.bot = bot
        self.cfg = bot.config.nl
        self.api_key = api_key
        self.ledger = ledger
        self.seen = Seen(self.cfg.resolved_seen_path)
        self.pending = Pending(self.cfg.resolved_pending_path)
        self._client = None
        # Previews left over from before a restart, timed out while it was
        # down: nothing is done with them, which is the point, but the
        # ledger hears about it.
        for key in self.pending.expired(clock.time()):
            self.pending.take(key)
            self._outcome(key, "expired")

    @property
    def preview_seconds(self) -> float:
        return self.cfg.preview_minutes * 60

    def _client_or_new(self):
        if self._client is None:
            from anthropic import AsyncAnthropic

            # One retry, as the design asks, and a short timeout: a person is
            # waiting on the other end of this.
            self._client = AsyncAnthropic(api_key=self.api_key, max_retries=1, timeout=20.0)
        return self._client

    # -- ledger --------------------------------------------------------------

    def _record(self, message_id: int, intent: str, outcome: str, started: float, error: str = ""):
        if self.ledger is not None:
            self.ledger.nl_record(
                message_id,
                intent,
                outcome,
                latency=clock.monotonic() - started,
                version=nl_input.PROMPT_VERSION,
                error=error,
            )

    def _outcome(self, message_id: int, outcome: str, error: str = "") -> None:
        if self.ledger is not None:
            self.ledger.nl_outcome(message_id, outcome, error)

    # -- routing -------------------------------------------------------------

    def addressed(self, message: discord.Message) -> tuple[bool, bool]:
        """(read it, was the bot mentioned). Read: in the agenda channel or
        one of its threads, or anywhere when the bot is mentioned."""
        me = self.bot.user
        if me is None or message.author.bot or message.mention_everyone:
            return False, False
        mentioned = me.mentioned_in(message)
        agenda = self.bot.secrets.discord_agenda_channel_id
        channel = message.channel
        in_agenda = bool(agenda) and (
            channel.id == agenda or getattr(channel, "parent_id", None) == agenda
        )
        return in_agenda or mentioned, mentioned

    async def handle(self, message: discord.Message, text: str) -> bool:
        """Deal with `message` if it is for this layer. False hands it on
        (to the chat agent when mentioned); True means it is dealt with."""
        read, mentioned = self.addressed(message)
        if not read or not text:
            return False
        if len(text) > self.cfg.max_chars:
            if mentioned:
                return False
            await message.reply(
                "That's long for a quick add. Try one line, or `/add`.",
                mention_author=False,
            )
            return True
        if not self.seen.first_time(message.id):
            return True

        started = clock.monotonic()
        today = self.bot.today()
        try:
            vocab, projects = await self._vocabulary()
            async with message.channel.typing():
                parsed = await nl_input.parse(
                    self._client_or_new(), self.cfg.model, text, today, vocab
                )
        except ParseError as exc:
            log.warning("natural-language parse failed: %s", exc)
            self._record(message.id, "unknown", "failed", started, str(exc)[:200])
            await message.reply(FAILED, mention_author=False)
            return True
        except Exception as exc:
            log.exception("natural-language input failed")
            self._record(message.id, "unknown", "failed", started, type(exc).__name__)
            await message.reply(FAILED, mention_author=False)
            return True

        if parsed.intent == "other":
            if mentioned and self.bot.chat is not None:
                self._record(message.id, "other", "chat", started)
                return False
            self._record(message.id, "other", "unclear", started)
            await message.reply(FALLBACK, mention_author=False)
            return True

        if parsed.intent == "query_tasks":
            try:
                answer = await self.answer(parsed.range or "this_week")
            except Exception as exc:
                log.exception("natural-language query failed")
                self._record(message.id, "query_tasks", "failed", started, type(exc).__name__)
                await message.reply(FAILED, mention_author=False)
                return True
            self._record(message.id, "query_tasks", "answered", started)
            for part in reports.chunk(answer):
                await message.reply(part, mention_author=False, suppress_embeds=True)
            return True

        from .discord_bot import time_in_title

        try:
            draft = nl_input.check_add(
                parsed, today, vocab, projects, time_in_title=time_in_title
            )
        except Clarify as exc:
            self._record(message.id, "add_task", "unclear", started)
            await message.reply(f"🤔 {exc}", mention_author=False)
            return True
        except ParseError as exc:
            log.warning("natural-language add refused: %s", exc)
            self._record(message.id, "add_task", "failed", started, str(exc)[:200])
            await message.reply(
                f"{FALLBACK}\n_Or exactly:_ `/add task:{parsed.title or '…'}`",
                mention_author=False,
            )
            return True

        if draft.category is None and vocab.categories:
            # The same history-based guess /add makes, shown as a guess, so
            # the menu under the preview is where it gets corrected.
            guess = await self.bot.agenda.guess_category(draft.title, draft.day or today)
            if guess in vocab.categories:
                draft.category, draft.category_guessed = guess, True

        view = PreviewView(self, message.id, draft, vocab.categories)
        sent = await message.reply(nl_input.preview(draft), view=view, mention_author=False)
        view.message = sent
        self.pending.put(
            message.id, draft, message.author.id, clock.time() + self.preview_seconds
        )
        self._record(message.id, "add_task", "pending", started)
        return True

    async def _vocabulary(self) -> tuple[Vocabulary, dict[str, str]]:
        agenda = self.bot.agenda
        categories, priorities = await asyncio.gather(
            agenda.category_names(), agenda.priority_names()
        )
        open_projects = await self.bot.projects.open_projects() if self.bot.projects else []
        projects = {p.title: p.id for p in open_projects}
        return (
            Vocabulary(tuple(categories), tuple(priorities), tuple(projects)),
            projects,
        )

    # -- reading -------------------------------------------------------------

    async def answer(self, span: str) -> str:
        """The list a query asked for, as the slash commands show it."""
        agenda = self.bot.agenda
        today = self.bot.today()
        if span == "today":
            return reports.today_list(today, await agenda.items_on(today))
        if span == "tomorrow":
            day = today + timedelta(days=1)
            return reports.day_list(day, await agenda.items_on(day), today=today)
        if span == "overdue":
            return reports.overdue_list(await agenda.overdue(today))
        if span == "undated":
            return reports.undated_list(await agenda.undated_open())
        monday = today - timedelta(days=today.weekday())
        if span == "next_week":
            start = monday + timedelta(days=7)
            end, label = start + timedelta(days=6), "Next week"
        else:
            # What is left of this week: today on, since earlier days are
            # the overdue list's business.
            start, end, label = today, monday + timedelta(days=6), "Left this week"
        items = await agenda.items_between(start, end)
        return reports.open_by_day(label, [i for i in items if not i.done])

    # -- the buttons -----------------------------------------------------------

    async def on_component(self, interaction: discord.Interaction) -> bool:
        """Answer a tap on a preview. False if the component is not ours."""
        data = interaction.data or {}
        parsed = read_custom_id(str(data.get("custom_id", "")))
        if parsed is None:
            return False
        action, key = parsed

        entry = self.pending.get(key)
        if entry is None or entry["expires"] <= clock.time():
            if entry is not None:
                self.pending.take(key)
                self._outcome(key, "expired")
            await interaction.response.edit_message(
                content=_closed(interaction, "Expired — nothing was added."), view=None
            )
            return True
        if interaction.user.id != entry["author"]:
            await interaction.response.send_message(
                "Only the person who asked can answer this one.", ephemeral=True
            )
            return True

        if action == "cancel":
            if self.pending.take(key) is not None:
                self._outcome(key, "canceled")
            await interaction.response.edit_message(
                content=_closed(interaction, "Canceled — nothing was added."), view=None
            )
            return True

        if action == "cat":
            values = data.get("values") or []
            draft = Draft.from_json(entry["draft"])
            chosen = values[0] if values else NO_CATEGORY
            draft.category = None if chosen == NO_CATEGORY else chosen
            draft.category_guessed = False
            entry["draft"] = draft.to_json()
            self.pending.save()
            categories = tuple(await self.bot.agenda.category_names())
            view = PreviewView(self, key, draft, categories)
            await interaction.response.edit_message(content=nl_input.preview(draft), view=view)
            view.message = interaction.message
            return True

        if action != "add":
            return False
        taken = self.pending.take(key)
        if taken is None:
            # The other tap got there first.
            await interaction.response.defer()
            return True
        draft = Draft.from_json(taken["draft"])
        await interaction.response.edit_message(view=None)
        try:
            project = None
            if draft.project_id:
                from ..agenda import Project

                project = Project(
                    id=draft.project_id,
                    title=draft.project_title or "",
                    status=None,
                    next_action="",
                    url="",
                )
            from .discord_bot import add_and_describe

            text = await add_and_describe(
                self.bot,
                draft.title,
                draft.day,
                at=draft.at,
                category=draft.category,
                priority=draft.priority,
                project=project,
            )
        except Exception as exc:
            log.exception("natural-language add failed")
            self._outcome(key, "failed", type(exc).__name__)
            await interaction.edit_original_response(
                content=f"⚠️ Couldn't add it ({type(exc).__name__}). "
                "Check Notion, then try `/add` if it isn't there."
            )
            return True
        self._outcome(key, "added")
        await interaction.edit_original_response(content=text)
        return True

    async def expire(self, key: int, message: discord.Message | None) -> None:
        """Time's up with no tap: do nothing, and say so on the preview."""
        if self.pending.take(key) is None:
            return
        self._outcome(key, "expired")
        if message is not None:
            try:
                await message.edit(
                    content=f"{message.content}\n_Expired — nothing was added._", view=None
                )
            except discord.HTTPException:
                log.warning("could not mark preview %s expired", key)


def _closed(interaction: discord.Interaction, note: str) -> str:
    before = getattr(interaction.message, "content", "") or ""
    return f"{before}\n_{note}_" if before else f"_{note}_"
