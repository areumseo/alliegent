"""Suggest cleaning up agenda rows whose calendar event is gone.

The import adds and never follows (see `calendar_import`): an event moved to
another day, or cancelled, leaves its old row behind. Deleting rows on the
calendar's say-so is still not done -- a misread calendar would cost real
rows -- so once a week the bot only *finds* them and lists them, numbered, and
the person decides: `/cleanup 2,3` marks those Canceled, `/cleanup 2 delete`
moves them to Notion's trash.

**A candidate** is a row copied from the calendar (it has a Calendar ID) whose
occurrence the calendar no longer has, in the last week or the import's window
ahead. Rows already closed -- done, or marked Canceled by hand, as a rebooked
class's old row is -- are left out: they need nothing more. When the calendar
returns no events at all, nothing is suggested, since that is far likelier to
be a failed read than an emptied calendar.

**The numbers are the list's.** The list is saved when it is shown, and
`/cleanup N` acts on that saved list, so cancelling item 1 does not shift
item 2 under the next command. Showing the list again replaces it.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import date, time, timedelta
from pathlib import Path

from . import reports
from .agenda import AgendaItem, AgendaService
from .calendar_import import event_key
from .integrations.calendar import Event

log = logging.getLogger(__name__)

# How far back the weekly list looks: the week just gone, whose rows would
# otherwise sit in the overdue list.
LOOK_BACK_DAYS = 7


@dataclass(frozen=True)
class Candidate:
    id: str
    title: str
    day: date
    at: time | None
    key: str


def find_stale(rows: list[AgendaItem], events: list[Event]) -> list[Candidate]:
    """The open calendar-copied rows whose occurrence is not among `events`,
    in the order of the day. Empty when `events` is: see the module note."""
    if not events:
        return []
    current = {event_key(e) for e in events if e.day}
    stale = [
        r for r in rows
        if r.calendar_id and r.day and not r.done and not r.canceled
        and r.calendar_id not in current
    ]
    stale.sort(key=lambda r: (r.day, r.sort_key()))
    return [Candidate(r.id, r.title, r.day, r.at, r.calendar_id) for r in stale]


async def stale_rows(
    agenda: AgendaService, events: list[Event], first: date, last: date
) -> list[Candidate]:
    return find_stale(await agenda.items_between(first, last), events)


# -- the saved list --------------------------------------------------------------


def save_candidates(path: Path, candidates: list[Candidate], today: date) -> None:
    data = {
        "made": today.isoformat(),
        "rows": [
            {**asdict(c), "day": c.day.isoformat(), "at": c.at.isoformat() if c.at else None}
            for c in candidates
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, path)


def load_candidates(path: Path) -> list[Candidate] | None:
    """The list last shown, or None when there is none to act on."""
    try:
        data = json.loads(path.read_text())
        return [
            Candidate(
                r["id"], r["title"], date.fromisoformat(r["day"]),
                time.fromisoformat(r["at"]) if r.get("at") else None, r["key"],
            )
            for r in data["rows"]
        ]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        log.exception("calendar cleanup: could not read %s", path)
        return None


# -- what is said ---------------------------------------------------------------


def _when(c: Candidate) -> str:
    return reports.fmt_date(c.day) + (f" {reports.fmt_time(c.at)}" if c.at else "")


def cleanup_message(candidates: list[Candidate]) -> str | None:
    """The numbered list, for the agenda channel. Nothing when it is empty."""
    if not candidates:
        return None
    lines = [
        "🧹 **No longer in the calendar** — moved to another day or cancelled. "
        "Nothing is changed until you say so."
    ]
    for number, c in enumerate(candidates, 1):
        lines.append(f"{number}. {c.title} ({_when(c)})")
    lines.append(
        "`/cleanup 1,3` marks those Canceled; `/cleanup 1,3 delete` moves them "
        "to Notion's trash. Leave the rest as they are."
    )
    return "\n".join(lines)


async def apply(
    agenda: AgendaService, path: Path, numbers: list[int], action: str
) -> str:
    """Cancel or trash the chosen rows of the saved list. Each row is tried on
    its own, so one Notion refuses does not stop the others."""
    candidates = load_candidates(path)
    if not candidates:
        return "⚠️ No cleanup list to pick from. Run `/cleanup` to make one."
    bad = [n for n in numbers if not 1 <= n <= len(candidates)]
    if bad:
        listed = ", ".join(str(n) for n in bad)
        return f"⚠️ Out of range: {listed}. The list has {len(candidates)} item(s)."
    delete = action == "delete"
    if not delete and await agenda.canceled_status() is None:
        return "⚠️ The agenda's Status has no Canceled option. Use `delete` instead."
    done: list[str] = []
    failed: list[str] = []
    for n in numbers:
        c = candidates[n - 1]
        label = f"**{c.title}** ({_when(c)})"
        try:
            if delete:
                await agenda.trash(c.id)
            else:
                await agenda.set_canceled(c.id)
        except Exception:
            log.exception("calendar cleanup: could not %s %r", action, c.title)
            failed.append(label)
            continue
        done.append(label)
    lines = []
    if done:
        head = "🗑️ Moved to trash (recoverable in Notion)" if delete else "🚫 Canceled"
        lines.append(f"{head} — " + ", ".join(done))
    if failed:
        lines.append("⚠️ Could not change — " + ", ".join(failed))
    return "\n".join(lines)


def window(today: date, days: int) -> tuple[date, int]:
    """The first day read and how many: the last week and the import's days."""
    return today - timedelta(days=LOOK_BACK_DAYS), LOOK_BACK_DAYS + days
