"""Domain operations over the Weekly Agenda and Projects databases.

Everything Notion-shaped stays in `integrations.notion`; this module speaks in
agenda items and projects so the jobs and Discord commands stay readable.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta

from .config import Config
from .integrations import notion as n
from .integrations.notion import NotionClient

log = logging.getLogger(__name__)


def normalise_title(title: str) -> str:
    """Reduce a title to what identifies the activity, dropping the specifics.

    Titles carry their time: "Cafe shift 6PM", "Cafe shift 11AM", "Dance class 7:10PM".
    Matching on the raw string would treat every one of those as a new kind of
    task, so the clock time and any bare numbers come off before comparing.
    """
    text = re.sub(r"\b\d{1,2}(:\d{2})?\s*(am|pm)\b", " ", title, flags=re.IGNORECASE)
    text = re.sub(r"\b\d{1,2}:\d{2}\b", " ", text)
    text = re.sub(r"[^\w가-힣]+", " ", text)
    return " ".join(text.split()).casefold()


@dataclass(frozen=True)
class AgendaItem:
    id: str
    title: str
    day: date | None
    status: str | None
    done: bool
    url: str
    project_ids: tuple[str, ...] = ()
    recurring: bool = False
    category: str | None = None
    at: time | None = None
    created: datetime | None = None
    started: bool = False
    # Closed without being done. `done` stays true for it -- it is finished
    # with -- so this is what tells the two apart wherever that matters.
    canceled: bool = False
    # Optional, and never part of the sort: the numbers /done and /delete take
    # are positions in the day, and a priority edit must not renumber them.
    priority: str | None = None
    # Set on rows copied from the calendar: the event's UID and its day.
    calendar_id: str = ""

    def sort_key(self) -> tuple:
        """Where this item sits in its day.

        The clock time decides, because that is the order the day actually
        happens in, and it is the same value whether the item was added from
        Notion or from Discord. Items with no time follow the timed ones in
        the order they were added -- `created` never changes, so adding a task
        cannot renumber the ones already there.

        Notion cannot do this sort itself: its date sort compares full
        timestamps, so a row with a time and a row without are never tied and
        no second sort key is ever consulted.
        """
        return (
            self.day or date.max,
            self.at is None,
            self.at or time.min,
            self.created or datetime.min,
        )


@dataclass(frozen=True)
class Project:
    id: str
    title: str
    status: str | None
    next_action: str
    url: str
    last_activity: date | None = None
    repos: tuple[str, ...] = ()
    thread_id: int | None = None
    # What the Projects row holds now, as read, so a sync writes only what
    # has changed instead of every row every night.
    recorded_activity: date | None = None
    recorded_next: tuple[str, ...] = ()
    recorded_done_week: int | None = None
    recorded_open: int | None = None
    recorded_progress: float | None = None
    # Derived from the linked agenda rows.
    next_item_id: str | None = None
    done_week: int = 0
    open_count: int = 0
    progress: float | None = None  # finished over not canceled; None with none


_REPO = re.compile(r"(?:github\.com/)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")


def parse_repos(text: str) -> tuple[str, ...]:
    """owner/repo for each repository named, however it was pasted.

    A URL copied from the browser carries a tab after the name -- /pulls,
    /issues -- and that is how these get pasted, so only the two segments
    after github.com are kept. Order is kept, duplicates are not.
    """
    found: list[str] = []
    for piece in re.split(r"[,\s]+", text.strip()):
        match = _REPO.search(piece.removesuffix(".git"))
        if match:
            owner, repo = match.group(1).split("/")[:2]
            name = f"{owner}/{repo.removesuffix('.git')}"
            if name not in found:
                found.append(name)
    return tuple(found)


class AgendaService:
    def __init__(self, client: NotionClient, config: Config, agenda_db_id: str) -> None:
        self._client = client
        self._cfg = config
        self._db_id = agenda_db_id
        self._ds_id: str | None = None
        self._status_type: str | None = None
        self._closed: set[str] | None = None
        self._started: set[str] | None = None

    @property
    def props(self):
        return self._cfg.agenda.props

    async def data_source_id(self) -> str:
        if self._ds_id is None:
            self._ds_id = await self._client.resolve_data_source(self._db_id)
        return self._ds_id

    async def status_type(self) -> str:
        """Detect whether Status is a checkbox, select, or status property.

        People model 'done' all three ways, so we read it from the schema once
        instead of assuming.
        """
        if self._status_type is None:
            schema = await self._client.get_schema(await self.data_source_id())
            definition = schema.get(self.props.status)
            if definition is None:
                raise RuntimeError(
                    f"Agenda database has no property named {self.props.status!r}. "
                    "Run scripts/inspect_notion.py and fix [agenda.props] in alliegent.toml."
                )
            self._status_type = definition["type"]
            self._closed = n.closed_statuses(
                definition, self._cfg.agenda.status_values["done"]
            )
            # The In progress group, read the same way. Work already started is
            # worth telling apart from work not begun: they need different
            # things from the person reading the list.
            self._started = n.group_statuses(
                definition, self._cfg.agenda.status_values["doing"]
            ) - self._closed
        return self._status_type

    async def closed(self) -> set[str]:
        """Statuses that mean the item is finished with, Canceled included."""
        if self._closed is None:
            await self.status_type()
        return self._closed or {self._cfg.agenda.status_values["done"]}

    async def status_names(self) -> list[str]:
        """Every status the database offers, in the order Notion lists them."""
        schema = await self._client.get_schema(await self.data_source_id())
        definition = schema.get(self.props.status) or {}
        if definition.get("type") != "status":
            return sorted(self._cfg.agenda.status_values.values())
        return [
            option["name"]
            for option in (definition.get("status") or {}).get("options", [])
            if option.get("name")
        ]

    async def category_names(self) -> list[str]:
        """Every category the database offers, in the order Notion lists them.

        Read from the schema rather than configured here, for the same reason
        the statuses are: renaming a select option is the user's business, and
        a copy kept in the code would go stale without anything saying so.
        """
        return await self._select_options(self.props.category)

    async def priority_names(self) -> list[str]:
        """Every priority the database offers, in the order Notion lists them.

        Schema-read like the categories, so High/Medium/Low is only the
        suggested set: whatever options the column has are the ones offered.
        """
        return await self._select_options(self.props.priority)

    async def _select_options(self, prop: str) -> list[str]:
        if not prop:
            return []
        schema = await self._client.get_schema(await self.data_source_id())
        definition = schema.get(prop) or {}
        if definition.get("type") != "select":
            return []
        return [
            option["name"]
            for option in (definition.get("select") or {}).get("options", [])
            if option.get("name")
        ]

    async def started(self) -> set[str]:
        """Statuses that mean the item is underway."""
        if self._started is None:
            await self.status_type()
        return self._started or {self._cfg.agenda.status_values["doing"]}

    # -- reads -------------------------------------------------------------

    def _sorts(self) -> list[dict]:
        """Ask Notion for date order; the exact order is decided here.

        Every listing sorts through `AgendaItem.sort_key`, because the numbers
        read off one message and typed into another only line up if every
        message orders the day identically -- and Notion's own sort cannot
        express "time, then insertion order".
        """
        return [{"property": self.props.date, "direction": "ascending"}]

    def _to_item(self, page: dict) -> AgendaItem:
        p = self.props
        return AgendaItem(
            id=page["id"],
            title=n.read_title(page, p.title) or "(untitled)",
            day=n.read_date(page, p.date),
            status=n.read_status(page, p.status),
            done=n.is_done(
                page, p.status, self._cfg.agenda.status_values["done"], self._closed
            ),
            url=n.page_url(page),
            project_ids=tuple(n.read_relation_ids(page, p.project)) if p.project else (),
            recurring=n.read_checkbox(page, p.recurring) if p.recurring else False,
            category=n.read_select(page, p.category) if p.category else None,
            at=n.read_time(page, p.date),
            created=n.read_created(page),
            started=bool(
                self._started
                and (n.read_status(page, p.status) or "") in self._started
            ),
            canceled=n.is_canceled(
                page, p.status, self._cfg.agenda.status_values["done"], self._closed
            ),
            priority=n.read_select(page, p.priority) if p.priority else None,
            calendar_id=n.read_text(page, p.calendar_id) if p.calendar_id else "",
        )

    async def items_between(self, start: date, end: date) -> list[AgendaItem]:
        """All agenda items dated in [start, end], inclusive, by local date.

        The query asks for a day either side of the range and the range is
        applied here, because Notion compares date filters as timestamps in
        UTC. An item at 06:30 on the 24th is 21:30 UTC on the 23rd, so a
        filter for the 23rd returns it -- and a 06:00 item on the 23rd, being
        the 22nd in UTC, is missed entirely. Both go unnoticed until items
        start carrying times, which is exactly what orders a day now.
        """
        ds = await self.data_source_id()
        # Resolves the Complete group before any page is mapped; without it the
        # first read of a session would count Cancelled items as outstanding.
        await self.status_type()
        query_filter = {
            "and": [
                {
                    "property": self.props.date,
                    "date": {"on_or_after": (start - timedelta(days=1)).isoformat()},
                },
                {
                    "property": self.props.date,
                    "date": {"on_or_before": (end + timedelta(days=1)).isoformat()},
                },
            ]
        }
        items = [self._to_item(page) async for page in self._client.query(
            ds, filter=query_filter, sorts=self._sorts()
        )]
        inside = [i for i in items if i.day is not None and start <= i.day <= end]
        return sorted(inside, key=AgendaItem.sort_key)

    async def items_on(self, day: date) -> list[AgendaItem]:
        return await self.items_between(day, day)

    async def items_for_project(self, project_id: str) -> list[AgendaItem]:
        """Every agenda item linked to a project, through the relation.

        Asked of the relation rather than scanned out of a date window, which
        is what the stale-project job used to do: a project's last activity
        can be any distance in the past, and a window wide enough to find it
        reliably is a window too wide to keep reading every morning.

        Empty when no relation is configured — no link means no evidence, not
        an empty project.
        """
        if not self.props.project:
            return []
        ds = await self.data_source_id()
        await self.status_type()
        query_filter = {
            "property": self.props.project,
            "relation": {"contains": project_id},
        }
        items = [self._to_item(page) async for page in self._client.query(
            ds, filter=query_filter, sorts=self._sorts()
        )]
        return sorted(items, key=AgendaItem.sort_key)

    async def overdue(self, today: date) -> list[AgendaItem]:
        """Unfinished items dated before today — the ones that quietly pile up."""
        ds = await self.data_source_id()
        await self.status_type()
        query_filter = {
            "property": self.props.date,
            # One day wide, then narrowed below: see items_between for why a
            # timestamp filter cannot be trusted to mean a local date.
            "date": {"before": (today + timedelta(days=1)).isoformat()},
        }
        items = [self._to_item(page) async for page in self._client.query(
            ds, filter=query_filter, sorts=self._sorts()
        )]
        past = (i for i in items if not i.done and i.day is not None and i.day < today)
        return sorted(past, key=AgendaItem.sort_key)

    async def undated_open(self) -> list[AgendaItem]:
        """Unfinished items with no date at all.

        Every other listing is by day, so these are otherwise invisible to the
        bot: added on purpose without a day, and easy to forget for it.
        """
        ds = await self.data_source_id()
        await self.status_type()
        query_filter = {"property": self.props.date, "date": {"is_empty": True}}
        items = [self._to_item(page) async for page in self._client.query(
            ds, filter=query_filter, sorts=self._sorts()
        )]
        return sorted(
            (i for i in items if not i.done and i.day is None), key=AgendaItem.sort_key
        )

    # -- writes ------------------------------------------------------------

    async def guess_category(self, title: str, today: date) -> str | None:
        """Infer a category from how the same activity was filed before.

        Deliberately history-based rather than a model call: the categories
        that matter are this person's own, and "Cafe shift" meaning Work is a fact
        about their past entries, not something to reason about. It also costs
        one query instead of an API round trip on every add.

        Returns None when nothing matches — better an empty Category than a
        confidently wrong one, which is invisible until it skews a filter.
        """
        if not self.props.category:
            return None

        key = normalise_title(title)
        if not key:
            return None

        lookback = self._cfg.agenda.category_lookback_days
        past = await self.items_between(today - timedelta(days=lookback), today)
        seen = [
            i.category
            for i in past
            if i.category and normalise_title(i.title) == key
        ]
        if not seen:
            return None
        # Most common wins, and ties go to whichever appeared most recently,
        # since Counter keeps insertion order and the query is date-ascending.
        return Counter(reversed(seen)).most_common(1)[0][0]

    async def add_item(
        self,
        title: str,
        day: date | None,
        *,
        at: time | None = None,
        project_id: str | None = None,
        recurring: bool = False,
        category: str | None = None,
        infer_category: bool = False,
        priority: str | None = None,
        calendar_id: str | None = None,
    ) -> AgendaItem:
        p = self.props
        if category is None and infer_category:
            category = await self.guess_category(
                title, day or datetime.now(self._cfg.tz).date()
            )
        properties = {p.title: n.title(title)}
        # No day is a real answer ("buy milk"), not a missing one: the row
        # goes in undated and turns up under `undated_open`.
        if day is not None:
            properties[p.date] = n.date_prop(day, at=at, tz=self._cfg.tz)
        if project_id and p.project:
            properties[p.project] = n.relation([project_id])
        if recurring and p.recurring:
            properties[p.recurring] = n.checkbox(True)
        if category and p.category:
            properties[p.category] = n.select(category)
        if priority and p.priority:
            properties[p.priority] = n.select(priority)
        if calendar_id and p.calendar_id:
            properties[p.calendar_id] = n.rich_text(calendar_id)
        page = await self._client.create_page(await self.data_source_id(), properties)
        return self._to_item(page)

    async def set_done(self, page_id: str, done: bool = True) -> None:
        values = self._cfg.agenda.status_values
        payload = n.status_value(
            await self.status_type(),
            values["done"] if done else values["todo"],
            done=done,
        )
        await self._client.update_page(page_id, {self.props.status: payload})

    async def canceled_status(self) -> str | None:
        """The status that closes an item without it being done: a closed
        status other than Done, preferring one named like "Canceled". None
        when there is none -- a checkbox has no third state."""
        if await self.status_type() == "checkbox":
            return None
        done = self._cfg.agenda.status_values["done"].casefold()
        others = sorted(s for s in await self.closed() if s.casefold() != done)
        if not others:
            return None
        return next((s for s in others if s.casefold().startswith("cancel")), others[0])

    async def set_canceled(self, page_id: str) -> None:
        name = await self.canceled_status()
        if name is None:
            raise ValueError("The agenda's Status has no Canceled option.")
        payload = n.status_value(await self.status_type(), name, done=True)
        await self._client.update_page(page_id, {self.props.status: payload})

    async def set_status(self, page_id: str, status: str) -> None:
        """Set an exact status name, as offered by `status_names`.

        Whether it counts as finished comes from the schema's Complete group,
        so a checkbox agenda still ticks for Done and unticks for the rest.
        """
        payload = n.status_value(
            await self.status_type(), status, done=status in await self.closed()
        )
        await self._client.update_page(page_id, {self.props.status: payload})

    async def set_time(self, page_id: str, day: date, at: time | None) -> None:
        """Move an item to a clock time, which is what moves it in the day.

        `at=None` clears the time, sending the item to the end of the day
        rather than to midnight.
        """
        await self._client.update_page(
            page_id, {self.props.date: n.date_prop(day, at=at, tz=self._cfg.tz)}
        )

    async def set_calendar_id(self, page_id: str, key: str) -> None:
        """Point a row at the calendar occurrence it now stands for."""
        if not self.props.calendar_id:
            raise ValueError("This agenda has no Calendar ID column.")
        await self._client.update_page(
            page_id, {self.props.calendar_id: n.rich_text(key)}
        )

    async def trash(self, page_id: str) -> None:
        """Move an item to Notion's trash — recoverable, not a hard delete."""
        await self._client.trash_page(page_id)

    async def rename(self, page_id: str, title: str) -> None:
        await self._client.update_page(page_id, {self.props.title: n.title(title)})

    async def set_project(self, page_id: str, project_id: str | None) -> None:
        """Link an item to a project, or clear the link with None.

        Everything a project knows about itself is derived from these links,
        so this is the one write that makes the projects side work at all.
        """
        if not self.props.project:
            raise ValueError("This agenda has no project relation configured.")
        await self._client.update_page(
            page_id,
            {self.props.project: n.relation([project_id] if project_id else [])},
        )

    async def set_category(self, page_id: str, category: str) -> None:
        if not self.props.category:
            raise ValueError("This agenda has no Category column.")
        await self._client.update_page(
            page_id, {self.props.category: n.select(category)}
        )

    async def set_priority(self, page_id: str, priority: str | None) -> None:
        """Set an item's priority, or clear it with None."""
        if not self.props.priority:
            raise ValueError("This agenda has no Priority column.")
        await self._client.update_page(
            page_id, {self.props.priority: {"select": {"name": priority} if priority else None}}
        )

    async def plan_week(self, week_start: date) -> list[tuple[str, date, str | None]]:
        """Work out which recurring items are missing from the given week.

        The template is the previous week's recurring rows, copied onto the same
        weekday. That mirrors how the agenda is actually maintained — the same
        lessons and classes reappear each week — instead of inventing empty
        placeholder rows nobody asked for.

        Returns (title, target_day, category) for each item that would be
        created, so callers can preview without writing.
        """
        return [
            (item.title, day, item.category) for item, day in await self._plan(week_start)
        ]

    async def _plan(self, week_start: date) -> list[tuple[AgendaItem, date]]:
        """Last week's recurring rows still missing, each with its new day."""
        days = self._cfg.agenda.scaffold_days
        week_end = week_start + timedelta(days=days - 1)
        prev_start = week_start - timedelta(days=7)

        template = [
            item
            for item in await self.items_between(prev_start, prev_start + timedelta(days=6))
            if item.recurring and item.day is not None
        ]
        # Match on (title, day) so re-running the job never duplicates a row.
        existing = {
            (item.title, item.day) for item in await self.items_between(week_start, week_end)
        }

        planned: list[tuple[AgendaItem, date]] = []
        for item in template:
            assert item.day is not None
            target = item.day + timedelta(days=7)
            if not (week_start <= target <= week_end):
                continue
            if (item.title, target) in existing:
                continue
            planned.append((item, target))
        return planned

    async def scaffold_week(self, week_start: date) -> list[tuple[str, date, str | None]]:
        """Create the missing recurring rows returned by `plan_week`."""
        planned = await self._plan(week_start)
        # Priority rides along with the category: a class that mattered last
        # week matters this week, and resetting it would be a chore every Monday.
        for item, day in planned:
            await self.add_item(
                item.title, day, recurring=True, category=item.category,
                priority=item.priority,
            )
        return [(item.title, day, item.category) for item, day in planned]


class ProjectService:
    def __init__(self, client: NotionClient, config: Config, projects_db_id: str) -> None:
        self._client = client
        self._cfg = config
        self._db_id = projects_db_id
        self._ds_id: str | None = None

    @property
    def props(self):
        return self._cfg.projects.props

    async def data_source_id(self) -> str:
        if self._ds_id is None:
            self._ds_id = await self._client.resolve_data_source(self._db_id)
        return self._ds_id

    def _to_project(self, page: dict) -> Project:
        p = self.props
        return Project(
            id=page["id"],
            title=n.read_title(page, p.title) or "(untitled)",
            status=n.read_status(page, p.status) if p.status else None,
            next_action=n.read_text(page, p.next_action) if p.next_action else "",
            url=n.page_url(page),
            last_activity=n.read_date(page, p.last_activity) if p.last_activity else None,
            repos=parse_repos(n.read_text(page, p.repos)) if p.repos else (),
            thread_id=_thread_id(n.read_text(page, p.thread)) if p.thread else None,
            recorded_activity=(
                n.read_date(page, p.last_activity) if p.last_activity else None
            ),
            recorded_next=tuple(n.read_relation_ids(page, p.next_item)) if p.next_item else (),
            recorded_done_week=(
                _whole(n.read_number(page, p.done_week)) if p.done_week else None
            ),
            recorded_open=_whole(n.read_number(page, p.open_count)) if p.open_count else None,
            recorded_progress=n.read_number(page, p.progress) if p.progress else None,
        )

    async def sync(
        self, today: date, agenda: AgendaService, code_days: dict[str, date] | None = None
    ) -> int:
        """Write each open project's derived columns back to its row.

        Last Active is the later of the linked agenda's last day and the day
        GitHub last saw work (`code_days`, by project id); Next Action points
        at the soonest unfinished linked item; the seven-day count is the
        linked items finished in the last week. Only what differs from the
        row is written, so a quiet night writes nothing. Returns how many rows
        changed.
        """
        p = self.props
        changed = 0
        for project in await self.active(today, agenda):
            days = [
                d for d in (project.last_activity, (code_days or {}).get(project.id)) if d
            ]
            active = max(days) if days else None
            wanted_next = (project.next_item_id,) if project.next_item_id else ()

            updates: dict = {}
            if p.last_activity and active and active != project.recorded_activity:
                updates[p.last_activity] = n.date_prop(active)
            if p.next_item and wanted_next != project.recorded_next:
                updates[p.next_item] = n.relation(list(wanted_next))
            if p.done_week and project.done_week != project.recorded_done_week:
                updates[p.done_week] = n.number(project.done_week)
            if p.open_count and project.open_count != project.recorded_open:
                updates[p.open_count] = n.number(project.open_count)
            if p.progress and project.progress != project.recorded_progress:
                updates[p.progress] = n.number(project.progress)
            if updates:
                await self._client.update_page(project.id, updates)
                changed += 1
        return changed

    async def set_thread(self, project_id: str, thread_id: int) -> None:
        """Remember the forum post made for a project."""
        await self._client.update_page(
            project_id, {self.props.thread: n.rich_text(str(thread_id))}
        )

    async def _with_activity(
        self, project: Project, today: date, agenda: AgendaService
    ) -> Project:
        """Fill in what a project is waiting on, when it last moved, and how
        much it finished in the last seven days.

        All three are read off the linked agenda rows rather than typed into
        the Projects database. A "Next Action" typed by hand is right until
        the work moves on and says nothing when it does; a "Last Active" date
        is only correct on the days someone remembers to touch it, which are
        precisely the days the project was not being neglected. `sync` then
        writes them back, so the database is current without anyone keeping
        it so.

        The recorded Last Active is kept as a floor rather than replaced: the
        sync writes the days GitHub saw work too, which the agenda rows do not
        know about, and a project busy only in code is not a stalled one.
        """
        items = await agenda.items_for_project(project.id)
        if not items:
            return project

        # Sorted by `AgendaItem.sort_key`, so the first unfinished item is the
        # soonest — an overdue one included, since the thing already late is
        # the thing to do next.
        waiting = next((item for item in items if not item.done), None)
        # Only days that have happened: work scheduled for next week is not
        # evidence that the project moved this week.
        worked = [item.day for item in items if item.day is not None and item.day <= today]
        known = [d for d in (*worked, project.last_activity) if d is not None]
        week = today - timedelta(days=6)
        done_week = sum(
            1
            for item in items
            if item.done and not item.canceled and item.day and week <= item.day <= today
        )
        # Canceled leaves both sides, as it does in every rate the bot shows.
        live = [item for item in items if not item.canceled]
        finished = sum(1 for item in live if item.done)
        return replace(
            project,
            next_action=waiting.title if waiting else project.next_action,
            next_item_id=waiting.id if waiting else None,
            last_activity=max(known) if known else None,
            done_week=done_week,
            open_count=sum(1 for item in items if not item.done),
            progress=round(finished / len(live), 2) if live else None,
        )

    async def open_projects(self) -> list[Project]:
        """Projects not marked done, as the Project database itself has them.

        One query and no agenda reads, which is what makes it safe to call
        from an autocomplete. `active` is this list with the activity filled
        in. Filtering happens client-side because the status property may be a
        checkbox, select, or status.
        """
        ds = await self.data_source_id()
        done_value = self._cfg.projects.status_values["done"].casefold()
        projects = [self._to_project(page) async for page in self._client.query(ds)]
        return [
            p
            for p in projects
            if p.status is None or p.status.casefold() != done_value
        ]

    async def active(self, today: date, agenda: AgendaService) -> list[Project]:
        """Open projects, each with its next action and last activity derived.

        Costs one agenda query per open project, run together, so it is for the
        places that actually show those two columns: /build summary, the weekly
        summary and the nightly sync.
        """
        projects = await self.open_projects()
        if not agenda.props.project:
            return projects
        # Together: each is its own query against the agenda, and one after
        # another a few projects is a few round trips of waiting for nothing.
        return list(
            await asyncio.gather(*(self._with_activity(p, today, agenda) for p in projects))
        )

    async def all_projects(self) -> list[Project]:
        """Every project, done ones included -- for reopening one by name."""
        ds = await self.data_source_id()
        return [self._to_project(page) async for page in self._client.query(ds)]

    async def status_names(self) -> list[str]:
        """The statuses the Projects database offers, in its own order."""
        schema = await self._client.get_schema(await self.data_source_id())
        definition = schema.get(self.props.status) or {}
        kind = definition.get("type")
        options = (definition.get(kind) or {}).get("options", []) if kind else []
        return [option["name"] for option in options if option.get("name")]

    async def set_status(self, project_id: str, status: str) -> str:
        """Set a project's status, by any capitalisation of an offered name.

        Returns the name as the database spells it. An unknown one is refused
        rather than created: a typo would otherwise become a status of its
        own, and every filter on the column would quietly miss the project.
        """
        names = await self.status_names()
        match = next((n_ for n_ in names if n_.casefold() == status.strip().casefold()), None)
        if match is None:
            raise ValueError(f"No status called {status!r}. Try: " + ", ".join(names))
        schema = await self._client.get_schema(await self.data_source_id())
        kind = (schema.get(self.props.status) or {}).get("type", "status")
        await self._client.update_page(
            project_id, {self.props.status: {kind: {"name": match}}}
        )
        return match

    async def find(self, name: str, *, include_done: bool = False) -> Project:
        """The open project a typed name refers to.

        Matched the way the category argument is: exactly if possible, then on
        a unique substring, so the autocomplete's spelling is not something to
        reproduce by hand. An ambiguous name is refused rather than guessed —
        linking an item to the wrong project is invisible afterwards.
        """
        projects = await (self.all_projects() if include_done else self.open_projects())
        typed = name.strip().casefold()
        exact = [p for p in projects if p.title.casefold() == typed]
        if exact:
            return exact[0]
        partial = [p for p in projects if typed and typed in p.title.casefold()]
        if len(partial) == 1:
            return partial[0]
        known = ", ".join(p.title for p in projects) or "none"
        if len(partial) > 1:
            raise ValueError(
                f"{name!r} matches more than one project: "
                + ", ".join(p.title for p in partial)
            )
        raise ValueError(f"No open project called {name!r}. Open projects: {known}.")

    async def stale(
        self, today: date, agenda: AgendaService, *, days: int | None = None
    ) -> list[tuple[Project, date | None]]:
        """Active projects with no agenda activity in the last `days`.

        Activity means an agenda item linked to the project via the relation
        property, which `active` has already resolved. If the agenda has no
        project relation configured, this falls back to the project's own
        last-activity date, and returns nothing when neither is available —
        rather than nagging about every project.

        The date reported is the real one however far back it is: the window
        decides whether a project is stale, not how far back this can see.
        """
        window = days if days is not None else self._cfg.projects.stale_after_days
        cutoff = today - timedelta(days=window)

        result: list[tuple[Project, date | None]] = []
        for project in await self.active(today, agenda):
            latest = project.last_activity
            if latest is None:
                # No signal at all — only report when the relation is wired up,
                # where "nothing linked to it, ever" is genuine evidence.
                if agenda.props.project:
                    result.append((project, None))
                continue
            if latest < cutoff:
                result.append((project, latest))
        return result


def _thread_id(text: str) -> int | None:
    text = text.strip()
    return int(text) if text.isdigit() else None


def _whole(value: float | None) -> int | None:
    return None if value is None else int(value)
