"""Message formatting. Pure functions over domain objects, so they're testable
without touching Notion or Discord."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import date, time, timedelta

from .agenda import AgendaItem

TITLE_HAS_TIME = re.compile(r"\b\d{1,2}(:\d{2})?\s*[ap]m\b|\b\d{1,2}:\d{2}\b", re.IGNORECASE)

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DISCORD_LIMIT = 2000
MAX_LISTED = 10


def fmt_date(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.month}/{day.day}"


def fmt_time(at: time) -> str:
    return f"{at.hour:02d}:{at.minute:02d}"


def _with_time(item: AgendaItem) -> str:
    """The title, prefixed with its time unless the title already says it.

    Times get typed into titles by habit ("Cafe shift 11AM"), and a line reading
    "11:00 Cafe shift 11AM" is worse than either half alone.
    """
    if item.at is None or TITLE_HAS_TIME.search(item.title):
        return item.title
    return f"{fmt_time(item.at)} {item.title}"


def _mark(item: AgendaItem) -> str:
    """The one-glyph state of an item.

    No marker for work not begun: an unchecked box carries no information in a
    list that is mostly unstarted, and repeating it on every line is noise.
    Started work is marked because it needs something different from the
    reader -- finishing rather than beginning -- and that was invisible when
    the list only distinguished done from not done.
    """
    if item.canceled:
        return "❌ "
    if item.done:
        return "✅ "
    if item.started:
        return "🔸 "
    return ""


# Fixed-width layout, by the same rules as the asset table: a code block with
# every cell padded, ASCII only, and widths measured from the values rather
# than fixed. Two things are specific to task lists:
#
# - Titles are Korean as often as not, and a Korean glyph occupies two cells
#   in a monospace font. Padding by len() would leave every column after the
#   title ragged, so width is counted in cells, not characters.
# - Titles are also the one cell with no natural bound, so the title column
#   is the one that gives way when the table would pass TABLE_COLS.
TABLE_COLS = 40
MIN_TASK_COLS = 12
# Ticks and diamonds are emoji, which a code block renders at an unpredictable
# width; inside the table the state is ASCII.
MARKS = {"done": "v", "canceled": "x", "started": ">", "": ""}


def _width(text: str) -> int:
    """Display width in monospace cells: East Asian wide glyphs count twice."""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _fit(text: str, cells: int) -> str:
    """Cut to a display width, marking the cut. Never splits a wide glyph."""
    if _width(text) <= cells:
        return text
    out = ""
    for ch in text:
        if _width(out + ch) > cells - 2:
            break
        out += ch
    return out + ".." + " " * (cells - _width(out) - 2)


def _pad(text: str, cells: int) -> str:
    return text + " " * max(0, cells - _width(text))


def _table_mark(item: AgendaItem) -> str:
    if item.canceled:
        return MARKS["canceled"]
    if item.done:
        return MARKS["done"]
    if item.started:
        return MARKS["started"]
    return MARKS[""]


def _priority(item: AgendaItem) -> str:
    """The priority as one table cell: H / M / L for the suggested names.

    A name already two cells or narrower ("P1", "상") is shown as it is;
    anything longer is cut to its first letter, since the column is there to
    be scanned down, not read.
    """
    name = item.priority or ""
    return name if _width(name) <= 2 else name[0].upper()


def _rows(
    items: list[AgendaItem],
    *,
    when: Callable[[AgendaItem], str],
    keep: set[str] | None = None,
    limit: int | None = None,
) -> tuple[list[tuple[str, ...]], int]:
    """Cells for each item, plus how many matched but were not rendered.

    Numbered against the *whole* list even when filtered or truncated: /done
    and /delete recount the full list, so renumbering a subset from 1 would
    send "2" to a different row than the one being read.
    """
    rows: list[tuple[str, ...]] = []
    matched = 0
    for idx, item in enumerate(items, start=1):
        if keep is not None and (item.status or "") not in keep:
            continue
        matched += 1
        if limit is not None and len(rows) >= limit:
            continue
        rows.append(
            (str(idx), _table_mark(item), when(item), _priority(item), item.title,
             item.category or "")
        )
    return rows, matched - len(rows)


def _table(
    header: tuple[str, ...],
    rows: list[tuple[str, ...] | None],
    *,
    flex: int,
    right: tuple[int, ...] = (),
    optional: tuple[int, ...] = (),
) -> list[str]:
    """Render cells as a padded code block. Empty when there is nothing.

    `flex` names the one column allowed to give way when the table would pass
    TABLE_COLS -- the free-text one, which is the only column whose width is
    not a property of the data. `right` names the columns aligned right.

    A None row is a rule, the same one drawn under the header. It is for rows
    that must not be read as adding up with the ones above them: a total, or
    a figure that is a slice of a row already shown.

    `optional` names columns dropped when no row fills them, so a column most
    days leave empty costs no width on those days.
    """
    if not any(rows):
        return []
    drop = {
        col for col in optional
        if not any(row[col] for row in rows if row is not None)
    }
    if drop:
        keep = [col for col in range(len(header)) if col not in drop]
        header = tuple(header[col] for col in keep)
        rows = [None if row is None else tuple(row[col] for col in keep) for row in rows]
        flex -= sum(1 for col in drop if col < flex)
        right = tuple(keep.index(col) for col in right if col in keep)
    cells = [header, *(row for row in rows if row is not None)]
    widths = [max(_width(row[col]) for row in cells) for col in range(len(header))]

    # Down to a floor: past that a truncated title stops being recognisable,
    # and a table a little too wide beats one that wraps on a phone.
    over = sum(widths) + len(widths) - 1 - TABLE_COLS
    if over > 0:
        widths[flex] = max(MIN_TASK_COLS, widths[flex] - over)

    def line(row: tuple[str, ...]) -> str:
        out = []
        for col, (value, width) in enumerate(zip(row, widths, strict=True)):
            fitted = _fit(value, width)
            out.append(f"{fitted:>{width}}" if col in right else _pad(fitted, width))
        return " ".join(out).rstrip()

    # The rule spans the columns, not the widest rendered line: every line is
    # right-stripped, so a short last cell -- an empty category, a header
    # narrower than its column -- would pull the rule in with it.
    span = sum(widths) + len(widths) - 1
    rule = "-" * span
    body = [rule if row is None else line(row) for row in rows]
    return ["```", line(header), rule, *body, "```"]


def _task_table(rows: list[tuple[str, ...]], when_header: str) -> list[str]:
    """Numbered task rows: number, state, when, priority, title, category."""
    return _table(
        ("#", "", when_header, "P", "Task", "Category"), rows,
        flex=4, right=(0,), optional=(3,),
    )


def _bullets(items: list[AgendaItem], *, numbered: bool = False) -> list[str]:
    lines = []
    for idx, item in enumerate(items, start=1):
        prefix = f"`{idx}.` " if numbered else "• "
        lines.append(f"{prefix}{_mark(item)}{_with_time(item)}")
    return lines


def _clock(item: AgendaItem) -> str:
    """The item's time, or a hyphen. Items without one sort to the day's end,
    and an empty cell there reads as a missing value rather than a choice."""
    return fmt_time(item.at) if item.at else "-"


def day_table(items: list[AgendaItem]) -> list[str]:
    """A whole day in one table, finished items included and ticked."""
    rows, _ = _rows(items, when=_clock)
    return _task_table(rows, "Time")


def left_table(todays: list[AgendaItem]) -> list[str]:
    """What is still open, keeping each item's number for the whole day."""
    rows, _ = _rows(todays, when=_clock)
    return _task_table(
        [row for row, item in zip(rows, todays, strict=True) if not item.done], "Time"
    )


def done_table(todays: list[AgendaItem]) -> list[str]:
    """What is finished, listed apart from what is not.

    The state column is dropped: every row in this table is done, and a
    column of identical ticks is a column that says nothing. The numbers are
    still the day's own, so they stay the ones /done and /delete resolve --
    which is why they skip here.
    """
    return _closed_table(todays, canceled=False)


def canceled_table(todays: list[AgendaItem]) -> list[str]:
    """What was called off, in the same shape as the Done table."""
    return _closed_table(todays, canceled=True)


def _closed_table(todays: list[AgendaItem], *, canceled: bool) -> list[str]:
    rows, _ = _rows(todays, when=_clock)
    picked = [
        row
        for row, item in zip(rows, todays, strict=True)
        if item.done and item.canceled == canceled
    ]
    return _table(
        ("#", "Time", "P", "Task", "Category"),
        [
            (number, when, prio, title, category)
            for number, _, when, prio, title, category in picked
        ],
        flex=3,
        right=(0,),
        optional=(2,),
    )


def finished(item: AgendaItem) -> bool:
    """Done, and done by doing it -- not closed by being called off."""
    return item.done and not item.canceled


def done_count(todays: list[AgendaItem]) -> int:
    return len([i for i in todays if finished(i)])


def canceled_count(todays: list[AgendaItem]) -> int:
    return len([i for i in todays if i.canceled])


def _done_block(todays: list[AgendaItem]) -> list[str]:
    """The day's finished work, as its own section under what is left.

    Separate rather than ticked in place: the open items are the ones being
    read for what to do next, and interleaving what is behind you with what
    is ahead of you makes the list you actually act on something to pick out
    of a longer one. Empty when nothing is done yet.
    """
    out: list[str] = []
    if done_count(todays):
        out += ["", f"**Done ({done_count(todays)})**", *done_table(todays)]
    # Its own section rather than rows in Done: a day that called off half
    # its plans and a day that did them all should not read the same.
    if canceled_count(todays):
        out += ["", f"**Canceled ({canceled_count(todays)})**", *canceled_table(todays)]
    return out


def open_count(todays: list[AgendaItem]) -> int:
    """How many of a day's items are unfinished.

    Counted from the items rather than from the rendered lines. The rendered
    block carries a fence, a header and a rule of its own, so its length
    stopped being the number of tasks the moment lists became tables -- and
    a header reading "Left today (8)" above four rows is worse than no count.
    """
    return len([i for i in todays if not i.done])


def overdue_lines(
    items: list[AgendaItem],
    *,
    limit: int | None = None,
    keep: set[str] | None = None,
) -> list[str]:
    """Overdue items, numbered and dated.

    Numbered because every message that shows the backlog is a place someone
    decides to clear it, and `/done 2 overdue` needs a 2 to type. The numbers
    match what /done and /delete resolve, since both count this same list --
    so the brief, the evening alert and /overdue all agree.

    Dated rather than timed: these span days by definition, and which day a
    row came from is what a reader needs before its hour.
    """
    rows, remaining = _rows(
        items,
        when=lambda i: fmt_date(i.day) if i.day else "no date",
        keep=keep,
        limit=limit,
    )
    lines = _task_table(rows, "Due")
    if lines and remaining > 0:
        lines.append(f"_…and {remaining} more — `/overdue` for the rest._")
    return lines


def overdue_hint() -> str:
    return "_`/done <n> overdue` or `/delete <n> overdue`._"


def calendar_block(events: list) -> list[str]:
    """Render calendar events as brief lines. Empty when there are none —
    a 'no events' line every morning is noise."""
    if not events:
        return []
    rows = [
        (
            "all day" if event.all_day or event.start is None else event.start.strftime("%H:%M"),
            event.summary,
        )
        for event in events
    ]
    return ["**📅 Calendar**", *_table(("Time", "Event"), rows, flex=1), ""]


CALENDAR_PROBLEMS = {
    "auth": "⚠️ Calendar unavailable — iCloud rejected the app password.",
    "error": "⚠️ Calendar unavailable — could not be read this morning.",
}


def daily_brief(
    today: date,
    todays: list[AgendaItem],
    overdue: list[AgendaItem],
    events: list | None = None,
    *,
    calendar_problem: str | None = None,
) -> str:
    out = [f"☀️ **Daily brief — {fmt_date(today)}**", ""]
    # Calendar first: it is the part of the day already committed, and the
    # to-do list has to fit around it.
    if calendar_problem:
        # Said out loud, because an empty calendar and an unreachable one look
        # identical in a brief -- and the second kind lasted a week unnoticed.
        out += [CALENDAR_PROBLEMS.get(calendar_problem, CALENDAR_PROBLEMS["error"]), ""]
    out += calendar_block(events or [])

    # Finished items are shown rather than dropped: what you have already
    # done is context for what is left, and hiding it was also what made the
    # numbers skip -- they count the whole day, because /done resolves them
    # against the whole day.
    if open_count(todays):
        out.append(f"**Left today ({open_count(todays)})**")
        out += left_table(todays)
        out += _done_block(todays)
    elif todays:
        # An empty day and a finished one both leave nothing to list, but
        # telling someone who cleared seven items that nothing was scheduled
        # reads as the bot not having noticed.
        out.append(f"**Today** — all {len(todays)} done. 🎉")
    else:
        out.append("**Today** — nothing scheduled.")
    out.append("")

    if overdue:
        out.append(f"**Overdue ({len(overdue)})**")
        out += overdue_lines(overdue, limit=MAX_LISTED)
        out.append(overdue_hint())
        out.append("")

    # Projects are not here: they have #build to themselves, with a
    # morning post of what is open in each.
    return "\n".join(out).strip()


def incomplete_alert(
    today: date, todays: list[AgendaItem], overdue: list[AgendaItem]
) -> str | None:
    """Return None when there is nothing to nag about — a silent evening is the
    correct output, not an 'all clear' ping."""
    if not open_count(todays) and not overdue:
        return None

    out = [f"🌙 **End of day — {fmt_date(today)}**", ""]
    if open_count(todays):
        out.append(f"**Left today ({open_count(todays)})**")
        out += left_table(todays)
        out += _done_block(todays)
        out.append("")
    if overdue:
        out.append(f"**Past due ({len(overdue)})**")
        out += overdue_lines(overdue, limit=MAX_LISTED)
        out.append(overdue_hint())
    return "\n".join(out).strip()


def week_scaffold(
    week_start: date, created: list[tuple[str, date, str | None]]
) -> str | None:
    """None when the week already has every recurring item — nothing to say."""
    if not created:
        return None
    out = [
        f"🗓️ **Week of {fmt_date(week_start)}** — added {len(created)} recurring item(s)",
        "",
    ]
    rows: list[tuple[str, ...]] = []
    for day in sorted({d for _, d, _ in created}):
        titles = [(title, category) for title, d, category in created if d == day]
        for offset, (title, category) in enumerate(titles):
            rows.append((fmt_date(day) if offset == 0 else "", title, category or ""))
    out += _table(("Day", "Task", "Category"), rows, flex=1)
    return "\n".join(out)


def weekly_planning(
    week_start: date, items: list[AgendaItem], overdue: list[AgendaItem]
) -> str:
    week_end = week_start + timedelta(days=6)
    out = [f"📅 **Next week — {fmt_date(week_start)} to {fmt_date(week_end)}**", ""]

    if items:
        out.append(f"{len(items)} item(s) scheduled")
        # Every day of the week, empty ones included: the shape of the week is
        # the thing being planned, and a day with nothing on it is the row
        # that most needs to be seen.
        counts: dict[date, int] = {}
        for item in items:
            if item.day:
                counts[item.day] = counts.get(item.day, 0) + 1
        rows = []
        for offset in range(7):
            day = week_start + timedelta(days=offset)
            count = counts.get(day, 0)
            rows.append((fmt_date(day), str(count) if count else "-"))
        out += _table(("Day", "Items"), rows, flex=0, right=(1,))
    else:
        out.append("Nothing scheduled for next week yet.")
    out.append("")

    if overdue:
        out.append(f"**Carrying over ({len(overdue)})**")
        out += overdue_lines(overdue, limit=MAX_LISTED)
        out.append(overdue_hint())
        out.append("")

    out.append("_Clear what's left this week, then fill in next week._")
    return "\n".join(out).strip()


def weekly_review(start: date, end: date, items: list[AgendaItem]) -> str:
    """A day-by-day account of the week.

    Grouped by date rather than split into completed and carried-over lists:
    the question a review answers is what each day held, and a flat list of
    eighteen ticks says only that the week happened. Nothing is truncated —
    a review that hides a third of the week defeats itself, and long messages
    are chunked before sending.
    """
    # Canceled items leave the count on both sides: called off is neither
    # done nor missed, and counting it either way skews the rate.
    done = [i for i in items if finished(i)]
    called_off = canceled_count(items)
    total = len(items) - called_off
    rate = round(len(done) / total * 100) if total else 0
    summary = f"Done {len(done)} of {total} ({rate}%)"
    if called_off:
        summary += f", {called_off} canceled"

    out = [
        f"📋 **Weekly review — {fmt_date(start)} to {fmt_date(end)}**",
        "",
        summary,
        "",
    ]

    by_day: dict[date, list[AgendaItem]] = {}
    undated: list[AgendaItem] = []
    for item in items:
        if item.day is None:
            undated.append(item)
        else:
            by_day.setdefault(item.day, []).append(item)

    # One table for the week rather than one per day: the date column groups
    # it just as well, and a dozen two-row blocks is harder to read down than
    # a single column of dates. The date is printed once per day, since
    # repeating it on every row is the noise the grouping was avoiding.
    # Days with nothing on them are skipped -- a rest day is not a finding.
    rows: list[tuple[str, ...]] = []
    for day in sorted(by_day):
        entries = by_day[day]
        did = sum(1 for i in entries if finished(i))
        planned = len(entries) - canceled_count(entries)
        label = fmt_date(day)
        if did < planned:
            label += f" {did}/{planned}"
        for offset, entry in enumerate(entries):
            rows.append(
                (label if offset == 0 else "", _table_mark(entry), _priority(entry),
                 entry.title, entry.category or "")
            )
    for offset, entry in enumerate(undated):
        rows.append(
            ("no date" if offset == 0 else "", _table_mark(entry), _priority(entry),
             entry.title, entry.category or "")
        )

    out += _table(("Day", "", "P", "Task", "Category"), rows, flex=3, optional=(2,))
    out.append("")

    out.append("_What went well, what got stuck, what to change next week._")
    return "\n".join(out).strip()


def day_list(
    day: date, items: list[AgendaItem], *, numbered: bool = True, today: date | None = None
) -> str:
    """One day's items, numbered so they can be acted on.

    Numbers are per-day, and /done and /delete take the day as an argument.
    A list for anything other than today says so, since the number alone
    doesn't carry which day it belongs to.
    """
    if not items:
        return f"{fmt_date(day)} — nothing scheduled."
    header = f"**{fmt_date(day)} — {len(items)} item(s)**"
    lines = [header, *(day_table(items) if numbered else _bullets(items))]
    if numbered and today is not None and day != today:
        lines.append(f"_`/done <n> {day.isoformat()}` to tick one off._")
    return "\n".join(lines)


def today_list(today: date, items: list[AgendaItem]) -> str:
    return day_list(today, items, numbered=True)


def status(
    day: date,
    todays: list[AgendaItem],
    overdue: list[AgendaItem],
    week: list[AgendaItem],
    *,
    today: date | None = None,
) -> str:
    """A numbers-first snapshot: how a day and its week are actually going.

    `day` is the day being reported on, which need not be today; `today` is
    the real current date, used only to word things and to say which day the
    numbers belong to.
    """
    is_today = today is None or day == today

    def ratio(items: list[AgendaItem]) -> str:
        if not items:
            return "nothing scheduled"
        done = sum(1 for i in items if finished(i))
        called_off = canceled_count(items)
        planned = len(items) - called_off
        if not planned:
            return f"all {called_off} canceled"
        text = f"{done} of {planned} done ({round(done / planned * 100)}%)"
        if called_off:
            text += f", {called_off} canceled"
        # Counted separately rather than folded into the percentage: a day
        # with three things underway is in a different state from one where
        # nothing has been touched, and both read as "2 of 7" otherwise.
        started = sum(1 for i in items if i.started and not i.done)
        if started:
            text += f", {started} in progress"
        return text

    label = "Today" if is_today else fmt_date(day)
    week_label = "This week" if is_today else "That week"
    out = [
        f"📊 **Status — {fmt_date(day)}**",
        "",
        f"{label} — {ratio(todays)}",
        f"{week_label} — {ratio(week)}",
    ]
    if overdue:
        # Unfinished and dated before the day in question -- for a future day
        # that includes everything still open between now and then.
        out.append(f"Overdue — {len(overdue)}")

    if open_count(todays):
        left = "Left today" if is_today else f"Left on {fmt_date(day)}"
        out += ["", f"**{left} ({open_count(todays)})**", *left_table(todays)]
        out += _done_block(todays)
        if not is_today:
            out.append(f"_`/done <n> {day.isoformat()}` to tick one off._")
    elif todays:
        out += ["", f"Nothing left {'today' if is_today else 'that day'}. 🎉"]
    return "\n".join(out)


def open_by_day(label: str, items: list[AgendaItem]) -> str:
    """Unfinished items over several days, under a heading per day.

    For a question like "what's left this week?": bullets rather than the
    numbered table, since the numbers /done takes are per day and a list
    spanning days would hand out ones that resolve to nothing.
    """
    if not items:
        return f"🎉 {label}: nothing open."
    lines = [f"**{label} — {len(items)} open**"]
    by_day: dict[date, list[AgendaItem]] = {}
    for item in sorted(items, key=AgendaItem.sort_key):
        if item.day is not None:
            by_day.setdefault(item.day, []).append(item)
    for day, todays in by_day.items():
        lines += ["", f"__{fmt_date(day)}__", *_bullets(todays)]
    return "\n".join(lines)


def undated_list(items: list[AgendaItem]) -> str:
    """Unfinished items with no date, which no day's list ever shows."""
    if not items:
        return "🎉 Nothing open without a date."
    return "\n".join([f"**No date — {len(items)} open**", *_bullets(items)])


def ai_news(today: date, body: str) -> str:
    """Wrap the model-written digest in a dated header.

    The body is used verbatim — its formatting is the model's responsibility,
    so a change of format here means changing the prompt, not this function.
    """
    return f"🤖 **AI News — {fmt_date(today)}**\n\n{body.strip()}"


def overdue_list(
    items: list[AgendaItem], *, keep: set[str] | None = None, label: str = ""
) -> str:
    """The whole backlog, numbered the way the brief numbers it.

    Not truncated: a number the list doesn't show is a number nothing can
    resolve, and this is the command someone runs precisely to see the rest.

    `keep` narrows what is displayed without touching the numbering, so a
    filtered view and an unfiltered one name the same rows.
    """
    if not items:
        return "🎉 Nothing overdue."
    shown = len(items) if keep is None else len([i for i in items if (i.status or "") in keep])
    lines = overdue_lines(items, keep=keep)
    if not lines:
        return f"🎉 Nothing overdue is {label}." if label else "🎉 Nothing overdue."
    header = (
        f"**Overdue — {label} ({shown} of {len(items)})**"
        if label
        else f"**Overdue ({len(items)})**"
    )
    return "\n".join([header, *lines, overdue_hint()])


FENCE = "```"


def chunk(message: str, limit: int = DISCORD_LIMIT) -> list[str]:
    """Split on line boundaries to stay under Discord's per-message limit.

    A split inside a code block closes it and reopens it in the next message.
    Otherwise the break leaves one message with an unclosed fence and the next
    with none, and the table loses its alignment in exactly the case -- a long
    backlog -- where the rows are hardest to read without it.
    """
    if len(message) <= limit:
        return [message]

    chunks: list[str] = []
    current: list[str] = []
    size = 0
    fenced = False  # whether the lines held in `current` are inside a block

    def flush() -> None:
        nonlocal current, size
        if not current:
            return
        chunks.append("\n".join([*current, FENCE] if fenced else current))
        current = [FENCE] if fenced else []
        size = sum(len(line) + 1 for line in current)

    for line in message.split("\n"):
        # A single line longer than the limit has to be hard-split.
        while len(line) > limit:
            flush()
            chunks.append(line[:limit])
            line = line[limit:]
        if size + len(line) + 1 > limit and current:
            flush()
        current.append(line)
        size += len(line) + 1
        if line.startswith(FENCE):
            fenced = not fenced
    if current:
        chunks.append("\n".join(current))
    return chunks
