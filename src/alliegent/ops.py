"""Which scheduled jobs ran, how they ended, and which process ran them.

The bot is built to stay quiet when there is nothing to say, so from the
outside a quiet day and a dead process look the same. Each job failure is
announced in its channel (scheduler._announcing), but that only works while
the process is alive and connected. The ledger is the other half: every
scheduled run leaves a row (started, then sent / quiet / failed, with its
duration), so `/ops` -- or `cli ops` over SSH when Discord itself is the
problem -- can say when each job last succeeded instead of leaving it to be
inferred from an absence.

It also stamps the instance (host, commit, pid). Two copies of the bot running
at once each look perfectly healthy from inside; with the instance on every
failure message and in `/ops`, the second copy shows up as a second name.
"""

from __future__ import annotations

import contextvars
import functools
import logging
import os
import socket
import sqlite3
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import REPO_ROOT

log = logging.getLogger(__name__)

# How long rows are kept. A job that runs every 15 minutes writes ~2,900 rows
# a month; the question /ops answers is about the last few days.
KEEP_DAYS = 30

# Outcomes. "quiet" is a run that finished without error and sent nothing --
# the normal result for most jobs on most days, and the reason this exists.
SENT, QUIET, FAILED, RUNNING = "sent", "quiet", "failed", "running"
OK = (SENT, QUIET)


# -- instance ------------------------------------------------------------------


@dataclass(frozen=True)
class Instance:
    host: str
    commit: str
    pid: int
    started_at: datetime

    @property
    def label(self) -> str:
        return f"{self.host}@{self.commit} pid {self.pid}"


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return out.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


@functools.lru_cache(maxsize=1)
def instance() -> Instance:
    """This process. Read once at startup: the updater resets the checkout
    under a running bot, and what matters is the commit that was loaded."""
    host = socket.gethostname().split(".")[0] or "unknown"
    return Instance(host, _git_commit(), os.getpid(), datetime.now().astimezone())


# -- counting what a run sends ---------------------------------------------------

# Per run, how many messages it sent. Set by the scheduler around each job;
# asyncio gives every scheduled run its own task, and so its own copy.
_run_state: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "alliegent_run_state", default=None
)


def counting(send: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Wrap a sender so a run can tell "sent something" from "stayed quiet"."""

    @functools.wraps(send)
    async def wrapped(*args, **kwargs):
        result = await send(*args, **kwargs)
        state = _run_state.get()
        if state is not None:
            state["sent"] += 1
        return result

    return wrapped


def note_failure(exc: BaseException) -> None:
    """For a job that handles its own failure (the calendar import reports
    once a day rather than every run): still record the run as failed."""
    state = _run_state.get()
    if state is not None:
        state["error"] = type(exc).__name__


# -- ledger --------------------------------------------------------------------


@dataclass
class Run:
    job: str
    started_at: datetime
    outcome: str
    duration: float | None
    error: str
    instance: str


class Ledger:
    """A local SQLite table of job runs. Every write is best-effort: losing a
    row is acceptable, failing a job because the ledger is unhappy is not."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY,
                    job TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    finished_at REAL,
                    outcome TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    instance TEXT NOT NULL DEFAULT ''
                )"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS runs_job ON runs (job, started_at)")
            db.execute(
                "DELETE FROM runs WHERE started_at < ?",
                (time.time() - KEEP_DAYS * 86400,),
            )
            # Natural-language input: one row per message read, its outcome
            # updated as the preview is tapped or expires. Never the text.
            db.execute(
                """CREATE TABLE IF NOT EXISTS nl_inputs (
                    message_id INTEGER PRIMARY KEY,
                    at REAL NOT NULL,
                    intent TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    latency REAL,
                    version TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT ''
                )"""
            )
            db.execute(
                "DELETE FROM nl_inputs WHERE at < ?",
                (time.time() - KEEP_DAYS * 86400,),
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def start(self, job: str, who: str, now: float | None = None) -> int | None:
        try:
            with self._connect() as db:
                cur = db.execute(
                    "INSERT INTO runs (job, started_at, outcome, instance) VALUES (?, ?, ?, ?)",
                    (job, time.time() if now is None else now, RUNNING, who),
                )
                return cur.lastrowid
        except Exception:
            log.exception("ops ledger: could not record the start of %s", job)
            return None

    def finish(
        self, run_id: int | None, outcome: str, error: str = "", now: float | None = None
    ) -> None:
        if run_id is None:
            return
        try:
            with self._connect() as db:
                db.execute(
                    "UPDATE runs SET finished_at = ?, outcome = ?, error = ? WHERE id = ?",
                    (time.time() if now is None else now, outcome, error, run_id),
                )
        except Exception:
            log.exception("ops ledger: could not record the end of run %s", run_id)

    def nl_record(
        self,
        message_id: int,
        intent: str,
        outcome: str,
        *,
        latency: float | None = None,
        version: str = "",
        error: str = "",
        now: float | None = None,
    ) -> None:
        try:
            with self._connect() as db:
                db.execute(
                    """INSERT OR REPLACE INTO nl_inputs
                       (message_id, at, intent, outcome, latency, version, error)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        message_id,
                        time.time() if now is None else now,
                        intent,
                        outcome,
                        latency,
                        version,
                        error,
                    ),
                )
        except Exception:
            log.exception("ops ledger: could not record message %s", message_id)

    def nl_outcome(self, message_id: int, outcome: str, error: str = "") -> None:
        try:
            with self._connect() as db:
                db.execute(
                    "UPDATE nl_inputs SET outcome = ?, error = ? WHERE message_id = ?",
                    (outcome, error, message_id),
                )
        except Exception:
            log.exception("ops ledger: could not update message %s", message_id)

    def nl_counts(self, since: float) -> dict[str, int]:
        """How the messages read since `since` turned out, by outcome."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT outcome, COUNT(*) FROM nl_inputs WHERE at >= ? GROUP BY outcome",
                (since,),
            ).fetchall()
        return {outcome: count for outcome, count in rows}

    def _row(self, row) -> Run:
        job, started, finished, outcome, error, who = row
        return Run(
            job=job,
            started_at=datetime.fromtimestamp(started).astimezone(),
            outcome=outcome,
            duration=None if finished is None else finished - started,
            error=error,
            instance=who,
        )

    def last_runs(self) -> dict[str, Run]:
        """Each job's most recent run, whatever its outcome."""
        with self._connect() as db:
            rows = db.execute(
                """SELECT job, started_at, finished_at, outcome, error, instance
                   FROM runs r WHERE id = (
                       SELECT id FROM runs WHERE job = r.job
                       ORDER BY started_at DESC, id DESC LIMIT 1)"""
            ).fetchall()
        return {row[0]: self._row(row) for row in rows}

    def last_ok(self) -> dict[str, Run]:
        """Each job's most recent run that finished without error."""
        with self._connect() as db:
            rows = db.execute(
                """SELECT job, started_at, finished_at, outcome, error, instance
                   FROM runs r WHERE id = (
                       SELECT id FROM runs WHERE job = r.job AND outcome IN (?, ?)
                       ORDER BY started_at DESC, id DESC LIMIT 1)""",
                OK,
            ).fetchall()
        return {row[0]: self._row(row) for row in rows}

    def instances_since(self, since: float) -> list[str]:
        """Every instance that recorded a run since `since`, so two copies
        writing to the same ledger are visible as two names."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT DISTINCT instance FROM runs WHERE started_at >= ? ORDER BY instance",
                (since,),
            ).fetchall()
        return [row[0] for row in rows if row[0]]


def recorded(
    ledger: Ledger | None, name: str, func: Callable[[], Awaitable[None]]
) -> Callable[[], Awaitable[None]]:
    """Run a job inside a ledger row. Exceptions pass through unchanged, so
    the scheduler's own failure notice still fires."""

    async def run() -> None:
        state = {"sent": 0, "error": ""}
        token = _run_state.set(state)
        run_id = ledger.start(name, instance().label) if ledger else None
        try:
            await func()
        except Exception as exc:
            if ledger:
                ledger.finish(run_id, FAILED, type(exc).__name__)
            raise
        finally:
            _run_state.reset(token)
        if ledger:
            if state["error"]:
                ledger.finish(run_id, FAILED, state["error"])
            else:
                ledger.finish(run_id, SENT if state["sent"] else QUIET)

    return run


# -- report --------------------------------------------------------------------

ICONS = {SENT: "✅", QUIET: "💤", FAILED: "❌", RUNNING: "⏳"}


def _when(moment: datetime, now: datetime) -> str:
    if moment.date() == now.date():
        return moment.strftime("%H:%M")
    if abs((moment.date() - now.date()).days) < 7:
        return moment.strftime("%a %H:%M")
    return moment.strftime("%m-%d %H:%M")


def _uptime(since: datetime, now: datetime) -> str:
    minutes = int((now - since).total_seconds() // 60)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    return f" ({seconds:.1f}s)" if seconds < 60 else f" ({seconds / 60:.1f}m)"


def report(
    ledger: Ledger | None,
    next_runs: dict[str, datetime | None],
    features: list[str],
    tz: ZoneInfo,
    me: Instance | None = None,
    now: datetime | None = None,
) -> str:
    """The /ops message: who is running, each job's last run and last
    success, when it runs next, and which features are on.

    `me` is the bot process asking; None means the report is read from
    outside it (`cli ops`), so there is no instance of its own to show."""
    now = now or datetime.now(tz)
    lines = ["**alliegent ops**"]
    if me is not None:
        lines.append(
            f"Instance: `{me.host}` · commit `{me.commit}` · pid {me.pid} · "
            f"up {_uptime(me.started_at, now)}"
        )
    else:
        lines.append("Read from the ledger file, outside the bot: no next runs.")
    last: dict[str, Run] = {}
    ok: dict[str, Run] = {}
    if ledger is None:
        lines.append("⚠️ No job ledger in this process.")
    else:
        try:
            last, ok = ledger.last_runs(), ledger.last_ok()
            if me is None:
                seen = ledger.instances_since(now.timestamp() - 86400)
                if seen:
                    lines.append(
                        "Instances in the last 24h: " + ", ".join(f"`{w}`" for w in seen)
                    )
            else:
                # Only runs since this process started: the copy before the
                # last deploy or restart is not a rival, one still running is.
                others = [
                    w
                    for w in ledger.instances_since(me.started_at.timestamp())
                    if w != me.label
                ]
                if others:
                    lines.append(
                        "⚠️ Another instance has run jobs since this one started: "
                        + ", ".join(f"`{w}`" for w in others)
                    )
        except Exception as exc:
            log.exception("ops ledger unreadable")
            lines.append(f"⚠️ Job ledger unreadable: {type(exc).__name__}")

    names = sorted(
        set(next_runs) | set(last),
        key=lambda n: (next_runs.get(n) is None, next_runs.get(n) or now, n),
    )
    lines += ["", "**Jobs** — last run · last success · next"]
    for name in names:
        parts = [f"`{name}`"]
        run = last.get(name)
        if run is None:
            parts.append("— not run since the ledger began")
        else:
            started = run.started_at.astimezone(tz)
            detail = f" {run.error}" if run.error else ""
            parts.append(
                f"{ICONS.get(run.outcome, '?')} {run.outcome}{detail} "
                f"{_when(started, now)}{_duration(run.duration)}"
            )
            good = ok.get(name)
            if run.outcome not in OK:
                parts.append(
                    f"last ok {_when(good.started_at.astimezone(tz), now)}"
                    if good
                    else "never ok"
                )
        upcoming = next_runs.get(name)
        if upcoming is not None:
            parts.append(f"next {_when(upcoming.astimezone(tz), now)}")
        elif name in next_runs:
            parts.append("paused")
        elif me is not None:
            parts.append("not scheduled")
        lines.append(" · ".join(parts))

    if ledger is not None:
        try:
            counts = ledger.nl_counts(now.timestamp() - 7 * 86400)
        except Exception:
            log.exception("ops ledger: natural-language counts unreadable")
            counts = {}
        if counts:
            lines += ["", nl_line(counts)]

    if features:
        lines += ["", "**Features**", "```", *(f.rstrip() for f in features), "```"]
    return "\n".join(lines)


# The order and wording of /ops's natural-language line. Every outcome the
# input layer records is here, so none goes uncounted.
NL_OUTCOMES = (
    ("added", "added"),
    ("canceled", "canceled"),
    ("expired", "expired"),
    ("pending", "waiting"),
    ("answered", "answered"),
    ("chat", "passed to chat"),
    ("unclear", "asked back"),
    ("failed", "failed"),
)


def nl_line(counts: dict[str, int]) -> str:
    total = sum(counts.values())
    known = dict(NL_OUTCOMES)
    parts = [f"{counts[k]} {label}" for k, label in NL_OUTCOMES if counts.get(k)]
    parts += [f"{v} {k}" for k, v in counts.items() if k not in known and v]
    return f"**Natural language (7d)** — {total} read: " + " · ".join(parts)


def next_runs(scheduler) -> dict[str, datetime | None]:
    if scheduler is None:
        return {}
    return {job.id: job.next_run_time for job in scheduler.get_jobs()}


def register(bot, ledger: Ledger | None, scheduler_ref: Callable[[], Any]) -> None:
    """Add /ops to the bot's command tree. Kept here, beside the report, so
    the bot module only grows by the one call that wires it in."""
    import discord

    from . import reports
    from .cli import _feature_lines

    @bot.tree.command(name="ops", description="Which jobs ran, which failed, and what runs next")
    async def ops_cmd(interaction: discord.Interaction) -> None:
        text = report(
            ledger,
            next_runs(scheduler_ref()),
            _feature_lines(bot.config, bot.secrets),
            bot.config.tz,
            me=instance(),
        )
        parts = reports.chunk(text)
        await interaction.response.send_message(parts[0], ephemeral=True)
        for part in parts[1:]:
            await interaction.followup.send(part, ephemeral=True)
