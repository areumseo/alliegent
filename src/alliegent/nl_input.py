"""Natural-language requests read into a structured intent.

The model is only a parser here. It turns one line ("내일 오후 3시 치과 예약
추가해줘") into an intent and a few fields, constrained by a JSON schema; every
decision after that -- whether the date makes sense, whether the category
exists, what is written to Notion -- is ordinary code below and in /add.

Nothing here touches Discord, so the reading and the checking are tested
without it. The Discord side (previews, buttons, routing) is
`integrations/discord_nl.py`.

#mood never reaches this module: its messages are routed away before it, and
nothing from other channels goes into the prompt -- only the one line and
today's date.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, time
from typing import Any

from .reports import fmt_date

log = logging.getLogger(__name__)

# Bumped whenever the prompt or the schema changes, and recorded with every
# parse, so a shift in how often things go wrong can be traced to a version.
PROMPT_VERSION = "nl-1"

INTENTS = ("add_task", "query_tasks", "other")
RANGES = ("today", "tomorrow", "this_week", "next_week", "overdue", "undated")

SYSTEM = """\
You read one short message sent to a personal to-do assistant and turn it into
fields. You never answer the message; you only classify it and pull out values.

intent:
- add_task: the person wants something put on their to-do list. "우유 사야 해"
  and "내일 치과 예약 추가해줘" are both add_task.
- query_tasks: the person asks what is on their list ("이번 주 뭐 남았어?",
  "내일 일정 어때?", "what's overdue?").
- other: anything else, including finishing, deleting or moving a task.

For add_task:
- title: the task itself, in the person's own words and language, without the
  date or time words and without request words like 추가해줘 / add / 해야 해.
- date_text: the exact words in the message that say the day ("내일",
  "다음 주 금요일", "주말쯤"), or null if none.
- date: that day as YYYY-MM-DD, worked out from today's date given below.
  null when there is no day, or when the words are vague ("주말쯤", "언젠가",
  "soon") rather than naming one day.
- time: HH:MM in 24-hour time if a clock time is given ("오후 3시" = 15:00),
  else null.
- category, priority, project: only when the message clearly points at one of
  the allowed values; otherwise null. Never guess.

For query_tasks, range is which part of the list: today, tomorrow, this_week,
next_week, overdue (late, piling up), or undated (no date set). "뭐 남았어"
with no day means this_week.

Fields that do not apply to the intent are null.\
"""


class ParseError(Exception):
    """The model could not be asked, or answered outside the schema."""


class Clarify(Exception):
    """Read, but not safe to act on without asking. The message is the
    question to send back, in English like every other reply."""


@dataclass(frozen=True)
class Vocabulary:
    """The values the database already has. The model may pick only from
    these: a category it made up would become a new select option."""

    categories: tuple[str, ...] = ()
    priorities: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()


@dataclass(frozen=True)
class Parsed:
    intent: str
    title: str | None = None
    date: str | None = None
    date_text: str | None = None
    time: str | None = None
    category: str | None = None
    priority: str | None = None
    project: str | None = None
    range: str | None = None


@dataclass
class Draft:
    """An add_task that passed every check, waiting for a tap on Add."""

    title: str
    day: date | None
    at: time | None
    category: str | None = None
    category_guessed: bool = False
    priority: str | None = None
    project_id: str | None = None
    project_title: str | None = None
    # The day as written when it could not be pinned down ("주말쯤"), shown in
    # the preview so a blank date reads as a choice, not a lost word.
    date_note: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "day": self.day.isoformat() if self.day else None,
            "at": self.at.strftime("%H:%M") if self.at else None,
            "category": self.category,
            "category_guessed": self.category_guessed,
            "priority": self.priority,
            "project_id": self.project_id,
            "project_title": self.project_title,
            "date_note": self.date_note,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Draft:
        return cls(
            title=data["title"],
            day=date.fromisoformat(data["day"]) if data.get("day") else None,
            at=time.fromisoformat(data["at"]) if data.get("at") else None,
            category=data.get("category"),
            category_guessed=bool(data.get("category_guessed")),
            priority=data.get("priority"),
            project_id=data.get("project_id"),
            project_title=data.get("project_title"),
            date_note=data.get("date_note") or "",
        )


# -- schema --------------------------------------------------------------------


def _nullable(values: tuple[str, ...] | None = None) -> dict[str, Any]:
    if values:
        return {"anyOf": [{"type": "string", "enum": list(values)}, {"type": "null"}]}
    return {"anyOf": [{"type": "string"}, {"type": "null"}]}


def build_schema(vocab: Vocabulary) -> dict[str, Any]:
    """The output schema, with today's allowed values as enums.

    Built per call from the database rather than fixed here, so a category
    renamed in Notion is the only list there is. An empty list (no Category
    column, no projects) leaves only null.
    """

    def choice(values: tuple[str, ...]) -> dict[str, Any]:
        return _nullable(values) if values else {"type": "null"}

    properties = {
        "intent": {"type": "string", "enum": list(INTENTS)},
        "title": _nullable(),
        "date_text": _nullable(),
        "date": _nullable(),
        "time": _nullable(),
        "category": choice(vocab.categories),
        "priority": choice(vocab.priorities),
        "project": choice(vocab.projects),
        "range": _nullable(RANGES),
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def from_json(text: str, vocab: Vocabulary) -> Parsed:
    """Check the model's answer against the schema ourselves.

    Structured output should make this a formality, but "should" is not what
    a write is gated on: anything off-schema is refused, never repaired.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"not JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ParseError("not an object")
    intent = data.get("intent")
    if intent not in INTENTS:
        raise ParseError(f"unknown intent {intent!r}")

    def text_or_none(key: str) -> str | None:
        value = data.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise ParseError(f"{key} is not text")
        return value.strip() or None

    def one_of(key: str, allowed: tuple[str, ...]) -> str | None:
        value = text_or_none(key)
        if value is not None and value not in allowed:
            raise ParseError(f"{key} {value!r} is not one of the allowed values")
        return value

    return Parsed(
        intent=intent,
        title=text_or_none("title"),
        date=text_or_none("date"),
        date_text=text_or_none("date_text"),
        time=text_or_none("time"),
        category=one_of("category", vocab.categories),
        priority=one_of("priority", vocab.priorities),
        project=one_of("project", vocab.projects),
        range=one_of("range", RANGES),
    )


# -- the call ------------------------------------------------------------------


async def parse(client: Any, model: str, text: str, today: date, vocab: Vocabulary) -> Parsed:
    """Ask the model to read `text`. `client` is an AsyncAnthropic (or a
    stand-in with the same `messages.create`)."""
    # Today goes in the message, not the system prompt, so the system prompt
    # stays byte-identical from call to call.
    prompt = (
        f"Today is {today.isoformat()} ({today.strftime('%A')}), timezone Asia/Seoul.\n\n"
        f"Message:\n{text}"
    )
    try:
        response = await client.messages.create(
            model=model,
            max_tokens=2000,
            system=SYSTEM,
            # A few fields from one line: the least thinking that does it.
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": build_schema(vocab)},
            },
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as exc:
        raise ParseError(f"{type(exc).__name__}: {exc}") from exc

    if response.stop_reason == "refusal":
        raise ParseError("refused")
    if response.stop_reason == "max_tokens":
        raise ParseError("cut off")
    body = next(
        (b.text for b in response.content if getattr(b, "type", None) == "text"), ""
    )
    return from_json(body, vocab)


# -- checks --------------------------------------------------------------------

_CLOCK = re.compile(r"^(\d{1,2}):(\d{2})$")


def read_time(value: str | None) -> time | None:
    if not value:
        return None
    match = _CLOCK.match(value.strip())
    if not match:
        raise ParseError(f"time {value!r} is not HH:MM")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ParseError(f"time {value!r} is not a time of day")
    return time(hour, minute)


def resolve_day(parsed: Parsed, today: date) -> tuple[date | None, str]:
    """The day to file under, and a note when the words named none.

    The words /add already understands (오늘, 내일, 08-15, ...) are worked out
    here, by the same code as /add, whatever the model said. Anything else
    ("다음 주 금요일") takes the model's date, which the preview shows with
    its weekday so a wrong one is plain to see before Add.
    """
    from .integrations.discord_common import parse_day

    words = parsed.date_text
    if words:
        try:
            day: date | None = parse_day(words, today)
        except ValueError:
            day = None
        if day is not None:
            return _not_past(day, today), ""
    if parsed.date:
        try:
            day = date.fromisoformat(parsed.date)
        except ValueError:
            raise ParseError(f"date {parsed.date!r} is not YYYY-MM-DD") from None
        return _not_past(day, today), ""
    return None, words or ""


def _not_past(day: date, today: date) -> date:
    if day < today:
        raise Clarify(
            f"That reads as {fmt_date(day)}, which has passed. "
            "Which day did you mean? Say it again with the date."
        )
    return day


def check_add(
    parsed: Parsed,
    today: date,
    vocab: Vocabulary,
    projects: dict[str, str],
    *,
    time_in_title=None,
) -> Draft:
    """Turn an add_task into a Draft, or say what needs asking.

    `projects` maps open project titles to their ids. `time_in_title` is
    /add's reading of a clock time typed into the title itself, so the two
    paths agree on "Cafe shift 11AM".
    """
    title = (parsed.title or "").strip()
    if not title:
        raise Clarify("What should I add? Say the task itself, e.g. \"buy milk tomorrow\".")
    day, note = resolve_day(parsed, today)
    at = read_time(parsed.time)
    if at is None and time_in_title is not None:
        at = time_in_title(title)
    if at is not None and day is None:
        raise Clarify(f"Which day is {at.strftime('%H:%M')} on?")

    # Already enum-checked against the schema; checked again here because
    # the vocabulary is what this run read from Notion, and that is the
    # list a write must match.
    if parsed.category is not None and parsed.category not in vocab.categories:
        raise ParseError(f"category {parsed.category!r} is not in the database")
    if parsed.priority is not None and parsed.priority not in vocab.priorities:
        raise ParseError(f"priority {parsed.priority!r} is not in the database")
    project_id = None
    if parsed.project is not None:
        project_id = projects.get(parsed.project)
        if project_id is None:
            raise ParseError(f"project {parsed.project!r} is not open")

    return Draft(
        title=title,
        day=day,
        at=at,
        category=parsed.category,
        priority=parsed.priority,
        project_id=project_id,
        project_title=parsed.project if project_id else None,
        date_note=note,
    )


def preview(draft: Draft) -> str:
    """The one line shown above Add / Cancel."""
    when = fmt_date(draft.day) if draft.day else "no date"
    if draft.day and draft.at:
        when += f" {draft.at.strftime('%H:%M')}"
    if not draft.day and draft.date_note:
        when += f" (you said \u201c{draft.date_note}\u201d)"
    category = draft.category or "none"
    if draft.category and draft.category_guessed:
        category += " (guessed)"
    parts = [f"📌 **{draft.title}** — {when}", f"Category: {category}"]
    if draft.priority:
        parts.append(f"Priority: {draft.priority}")
    parts.append(f"Project: {draft.project_title or 'none'}")
    return " · ".join(parts)
