"""Conversational access to the agenda, for when the bot is mentioned.

The slash commands cover the same ground, but only if you remember which one
you want and how its arguments go. This is the same capability reached by
asking — "내일 뭐 있지?", "장보기 내일 추가해줘" — with Claude choosing the
tool.

A manual tool loop rather than the SDK's tool runner: the tools are async and
closed over one bot's AgendaService, which the runner's decorator-based
registration doesn't fit, and this path runs on every mention.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from .agenda import AgendaService
from .config import Config

log = logging.getLogger(__name__)

MODEL = "claude-sonnet-5"
MAX_TOKENS = 2000
MAX_TOOL_ROUNDS = 6
# Roughly six exchanges. Enough for "내일 뭐 있지?" → "두 번째 거 지워줘" to
# resolve, without growing the prompt (and the bill) without bound.
HISTORY_LIMIT = 12

SYSTEM = """\
You are alliegent, a personal assistant in a Discord server. You manage one
person's Notion agenda and answer questions about it.

Today is {today} ({weekday}), timezone Asia/Seoul.

Always reply in English, even when the person writes to you in Korean — they
read English comfortably and have asked for it. Keep any Korean they used
verbatim when you quote an item's title back to them: the titles live in
Notion in whatever language they were written, and translating one would stop
it matching the row it names.

Keep replies short — this is chat, not a report. One or two sentences for a
confirmation. When listing agenda items, list them plainly, one per line, with
no preamble.

Use the tools rather than guessing. If you are asked what is on a day, look it
up; never answer from memory or assumption.

Before adding, completing, or deleting anything, be sure you have the right
item and the right date — ask if it is ambiguous. After a write, say plainly
what you did. If a request would change several items at once, confirm first.

To change an item's status (in progress, on hold, back to not started,
canceled), use set_status; for done, use complete_item.

Deleting moves the item to Notion's trash, where it can be restored; say that
when you delete something. Never delete when the person asked to complete
something, or the reverse.

You cannot change an item's date; say so if asked, and suggest doing it in
Notion.

When adding an item, fill time, category, priority and project only with what
the person actually said; never guess them. Leave category out unless they
named one: it is then inferred from how the same activity was filed before.
If the add result says a value was left empty, tell the person which one and
why. If they give no day, use today and say so. If the day is unclear, or
reads as a day that has already passed, ask before adding.

Two different places things go. Something happening at a set time — an
appointment, a class, a meeting — is a calendar event: use add_calendar_event.
Something to get done, with or without a day attached, is an agenda item: use
add_item. "Dentist at 3pm tomorrow" is an event; "book a dentist appointment"
is an item. When it could be either, ask rather than guessing.

You can create calendar events but not change or delete them; say so if asked.\
"""

TOOLS = [
    {
        "name": "list_agenda",
        "description": (
            "List the agenda items on one date, with their status. Use this for "
            "any question about what is scheduled on a given day."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "day": {
                    "type": "string",
                    "description": "The date as YYYY-MM-DD.",
                }
            },
            "required": ["day"],
        },
    },
    {
        "name": "list_overdue",
        "description": (
            "List unfinished items dated before today. Use this when asked what "
            "is late, pending, or piling up."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "add_item",
        "description": (
            "Add a new item to the agenda on a given date. Optional fields only "
            "when the person said them; values not in the database are left "
            "empty and reported back."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "What to add."},
                "day": {"type": "string", "description": "The date as YYYY-MM-DD."},
                "time": {
                    "type": "string",
                    "description": "Time of day as HH:MM, 24-hour, if one was given.",
                },
                "category": {
                    "type": "string",
                    "description": (
                        "A category the person named. Left out, it is inferred "
                        "from past entries."
                    ),
                },
                "priority": {
                    "type": "string",
                    "description": "A priority the person named, e.g. High / Medium / Low.",
                },
                "project": {
                    "type": "string",
                    "description": "The name of an open project the item belongs to.",
                },
            },
            "required": ["title", "day"],
        },
    },
    {
        "name": "add_calendar_event",
        "description": (
            "Create an event in the calendar, for something happening at a set "
            "time. Not for tasks — use add_item for those."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "The event title."},
                "day": {"type": "string", "description": "The date as YYYY-MM-DD."},
                "start_time": {
                    "type": "string",
                    "description": "Start time as HH:MM, 24-hour.",
                },
                "end_time": {
                    "type": "string",
                    "description": "End time as HH:MM. Defaults to an hour after the start.",
                },
            },
            "required": ["summary", "day", "start_time"],
        },
    },
    {
        "name": "delete_item",
        "description": (
            "Move one item to Notion's trash. Recoverable there, not a permanent "
            "delete. Call list_agenda first and pass the title exactly as it "
            "appears."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "The item's exact title."},
                "day": {"type": "string", "description": "The date as YYYY-MM-DD."},
            },
            "required": ["title", "day"],
        },
    },
    {
        "name": "set_status",
        "description": (
            "Set one item's status, e.g. In progress, On hold, Not started, "
            "Canceled -- any status the database has. Call list_agenda first and "
            "pass the title exactly as it appears there. Use complete_item for done."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "The item's exact title."},
                "day": {"type": "string", "description": "The date as YYYY-MM-DD."},
                "status": {
                    "type": "string",
                    "description": "The status, as the person said it (English or Korean).",
                },
            },
            "required": ["title", "day", "status"],
        },
    },
    {
        "name": "complete_item",
        "description": (
            "Mark one item done. Call list_agenda first and pass the title "
            "exactly as it appears there."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "The item's exact title."},
                "day": {"type": "string", "description": "The date as YYYY-MM-DD."},
            },
            "required": ["title", "day"],
        },
    },
]


class ChatAgent:
    def __init__(
        self,
        api_key: str,
        agenda: AgendaService,
        config: Config,
        secrets=None,
        projects=None,
    ) -> None:
        self._api_key = api_key
        self._agenda = agenda
        self._projects = projects
        self._config = config
        self._secrets = secrets
        self._history: dict[int, list[dict]] = {}

    def _today(self) -> date:
        return datetime.now(self._config.tz).date()

    async def _run_tool(self, name: str, args: dict) -> str:
        """Execute one tool. Errors come back as text so Claude can recover."""
        try:
            if name == "list_agenda":
                day = date.fromisoformat(args["day"])
                items = await self._agenda.items_on(day)
                if not items:
                    return f"No items on {day.isoformat()}."
                return "\n".join(
                    f"- {i.title} [{_state(i)}]" for i in items
                )

            if name == "list_overdue":
                items = await self._agenda.overdue(self._today())
                if not items:
                    return "Nothing overdue."
                return "\n".join(
                    f"- {i.title} ({i.day.isoformat() if i.day else 'no date'})"
                    for i in items
                )

            if name == "add_item":
                return await self._add_item(args)

            if name == "add_calendar_event":
                if self._secrets is None:
                    return "Calendar writing isn't configured."
                from .integrations.calendar import CalendarWriteError, create_event

                day = date.fromisoformat(args["day"])
                start = datetime.combine(
                    day,
                    time.fromisoformat(args["start_time"]),
                    tzinfo=self._config.tz,
                )
                end_raw = args.get("end_time")
                end = (
                    datetime.combine(day, time.fromisoformat(end_raw), tzinfo=self._config.tz)
                    if end_raw
                    else start + timedelta(hours=1)
                )
                if end <= start:
                    # Crossing midnight is the only sane reading of an end
                    # before its start.
                    end += timedelta(days=1)
                try:
                    where = await create_event(
                        self._secrets, args["summary"], start, end
                    )
                except CalendarWriteError as exc:
                    return str(exc)
                return (
                    f"Created '{args['summary']}' in the {where} calendar, "
                    f"{start:%Y-%m-%d %H:%M}–{end:%H:%M}."
                )

            if name in ("complete_item", "delete_item", "set_status"):
                day = date.fromisoformat(args["day"])
                items = await self._agenda.items_on(day)
                match = next(
                    (i for i in items if i.title.strip() == args["title"].strip()), None
                )
                if match is None:
                    titles = ", ".join(f"'{i.title}'" for i in items) or "none"
                    return (
                        f"No item titled '{args['title']}' on {day.isoformat()}. "
                        f"Items that day: {titles}."
                    )
                if name == "delete_item":
                    await self._agenda.trash(match.id)
                    return f"Moved '{match.title}' to the trash in Notion."
                if name == "set_status":
                    return await self._set_status(match, args["status"])
                # Canceled is closed but not done: marking it done is a real
                # change -- it happened after all -- not a no-op.
                if match.done and not match.canceled:
                    return f"'{match.title}' was already done."
                await self._agenda.set_done(match.id)
                return f"Marked '{match.title}' done."
        except Exception as exc:
            log.exception("chat tool %s failed", name)
            return f"That failed: {type(exc).__name__}: {exc}"

        return f"Unknown tool: {name}"

    async def _add_item(self, args: dict) -> str:
        """The add_item tool: /add's fields, checked the way /add checks them.

        A category, priority or project that the database does not have is
        left empty rather than created or refused: the item still goes in,
        and the result says what was dropped so the reply can say it too.
        """
        from .integrations.discord_bot import time_in_title

        title = args["title"]
        day = date.fromisoformat(args["day"])
        if day < self._today():
            return (
                f"Not added: {day.isoformat()} has already passed. "
                "Ask which day they meant."
            )
        raw_time = (args.get("time") or "").strip()
        if raw_time:
            try:
                at = time.fromisoformat(raw_time)
            except ValueError:
                return f"Not added: {raw_time!r} is not a time as HH:MM. Ask for the time."
        else:
            # "Cafe shift 11AM": the time typed into the title counts, as on /add.
            at = time_in_title(title)

        dropped: list[str] = []

        async def pick(kind: str, wanted: str | None, names_of) -> str | None:
            if not wanted:
                return None
            names = await names_of()
            found = _match(wanted, names)
            if found is None:
                known = ", ".join(names) or "none"
                dropped.append(
                    f"{kind} {wanted!r} is not in the database, so {kind} was left "
                    f"empty (options: {known})"
                )
            return found

        category = await pick("Category", args.get("category"), self._agenda.category_names)
        priority = await pick("Priority", args.get("priority"), self._agenda.priority_names)
        project = None
        if args.get("project"):
            if self._projects is None:
                dropped.append("there is no projects database, so Project was left empty")
            else:
                try:
                    project = await self._projects.find(args["project"])
                except ValueError as exc:
                    dropped.append(f"{exc} Project was left empty")

        item = await self._agenda.add_item(
            title,
            day,
            at=at,
            category=category,
            # Inferred only when none was asked for: one that was named and
            # turned out not to exist is a decision, not a gap to fill.
            infer_category=not args.get("category"),
            priority=priority,
            project_id=project.id if project else None,
        )
        when = day.isoformat() + (f" at {at.strftime('%H:%M')}" if at else "")
        filed = [f"filed under {item.category}"] if item.category else []
        if item.priority:
            filed.append(f"priority {item.priority}")
        if project:
            filed.append(f"project {project.title}")
        out = f"Added '{item.title}' on {when}" + (f" ({', '.join(filed)})" if filed else "") + "."
        if dropped:
            out += " Tell the person: " + "; ".join(dropped) + "."
        return out

    async def _set_status(self, item, wanted: str) -> str:
        """/change's status matching: an exact status name, or the common
        words for to do / in progress / done / canceled in either language.
        An unknown one is refused with the list, never created."""
        from types import SimpleNamespace

        from .integrations.discord_bot import resolve_status

        try:
            status = await resolve_status(
                SimpleNamespace(agenda=self._agenda, config=self._config), wanted
            )
        except ValueError as exc:
            return f"Not changed: {exc}"
        if (item.status or "") == status:
            return f"'{item.title}' is already {status}."
        await self._agenda.set_status(item.id, status)
        return f"Set '{item.title}' to {status}."

    async def respond(self, channel_id: int, text: str) -> str:
        from anthropic import AsyncAnthropic

        today = self._today()
        history = self._history.setdefault(channel_id, [])
        history.append({"role": "user", "content": text})

        client = AsyncAnthropic(api_key=self._api_key)
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                response = await client.messages.create(
                    model=MODEL,
                    max_tokens=MAX_TOKENS,
                    system=SYSTEM.format(
                        today=today.isoformat(), weekday=today.strftime("%A")
                    ),
                    # Chat is latency-sensitive and the tasks are small.
                    output_config={"effort": "low"},
                    tools=TOOLS,
                    messages=history,
                )

                if response.stop_reason == "refusal":
                    history.pop()
                    return "⚠️ I can't help with that one."

                history.append({"role": "assistant", "content": response.content})

                if response.stop_reason != "tool_use":
                    break

                results = []
                for block in response.content:
                    if block.type == "tool_use":
                        output = await self._run_tool(block.name, dict(block.input))
                        results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": block.id,
                                "content": output,
                            }
                        )
                history.append({"role": "user", "content": results})
            else:
                log.warning("chat hit the tool-round limit in channel %s", channel_id)
        finally:
            await client.close()
            # Trim from the front, but never leave a tool_result as the first
            # message — the API rejects a conversation that opens with one.
            del history[: max(0, len(history) - HISTORY_LIMIT)]
            while history and not isinstance(history[0].get("content"), str):
                history.pop(0)

        reply = "\n".join(
            block.text
            for block in response.content
            if getattr(block, "type", None) == "text"
        ).strip()
        return reply or "…"

    def forget(self, channel_id: int) -> None:
        self._history.pop(channel_id, None)


def strip_mentions(text: str, bot_id: int) -> str:
    """Remove the bot's own mention so the model sees only the request."""
    for form in (f"<@{bot_id}>", f"<@!{bot_id}>"):
        text = text.replace(form, " ")
    return " ".join(text.split())


def _match(wanted: str, names: list[str]) -> str | None:
    """The database's own spelling of a typed value, ignoring case and
    hyphens as /add does; None when it has no such value."""

    def norm(text: str) -> str:
        return " ".join(text.strip().casefold().replace("-", " ").split())

    key = norm(wanted)
    return next((name for name in names if norm(name) == key), None)


def _state(item) -> str:
    """How the model is told an item stands. Canceled is its own answer: told
    "done", it would report called-off plans as things that happened."""
    if item.canceled:
        return "canceled"
    return "done" if item.done else "not done"
