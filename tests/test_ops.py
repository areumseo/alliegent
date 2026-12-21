from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from alliegent import ops
from alliegent.config import Config
from alliegent.jobs import Jobs
from alliegent.scheduler import _announcing, build_scheduler

TZ = ZoneInfo("Asia/Seoul")
ME = ops.Instance("mini", "abc1234", 42, datetime(2026, 12, 12, 7, 0, tzinfo=TZ))


def run(coro):
    return asyncio.run(coro)


def make_jobs(sent):
    async def notify(message, kind="agenda"):
        sent.append((message, kind))
        return []

    return Jobs(None, None, Config(), notify)


def test_a_run_that_sends_is_sent_and_one_that_does_not_is_quiet(tmp_path):
    """The distinction the ledger exists for: from outside, a quiet day and a
    dead job look the same."""
    ledger = ops.Ledger(tmp_path / "ops.db")
    sent = []
    jobs = make_jobs(sent)

    async def talks():
        await jobs.notify("hello", "agenda")

    async def silent():
        await jobs._send(None, "agenda")

    run(ops.recorded(ledger, "talks", talks)())
    run(ops.recorded(ledger, "silent", silent)())
    last = ledger.last_runs()
    assert last["talks"].outcome == ops.SENT
    assert last["silent"].outcome == ops.QUIET
    assert last["talks"].duration is not None


def test_a_failure_is_recorded_and_still_raised(tmp_path):
    ledger = ops.Ledger(tmp_path / "ops.db")

    async def broken():
        raise TimeoutError

    with pytest.raises(TimeoutError):
        run(ops.recorded(ledger, "broken", broken)())
    run_ = ledger.last_runs()["broken"]
    assert run_.outcome == ops.FAILED
    assert run_.error == "TimeoutError"
    assert "broken" not in ledger.last_ok()


def test_the_failure_notice_names_the_instance(tmp_path):
    """Two copies of the bot each look healthy from inside; the instance on
    the notice is how the second one shows itself."""
    ledger = ops.Ledger(tmp_path / "ops.db")
    sent = []
    jobs = make_jobs(sent)

    async def broken():
        raise ValueError

    run(_announcing(jobs, "daily_brief", broken, ledger)())
    assert len(sent) == 1
    message, kind = sent[0]
    assert kind == "agenda"
    assert ops.instance().label in message
    # The notice itself is a send, but the run is still a failure.
    assert ledger.last_runs()["daily_brief"].outcome == ops.FAILED


def test_a_job_that_handles_its_own_failure_is_still_failed(tmp_path):
    """The calendar import reports once a day and swallows the exception;
    the ledger must not read its once-a-day notice as a successful send."""
    ledger = ops.Ledger(tmp_path / "ops.db")
    sent = []
    jobs = make_jobs(sent)

    async def boom(*args):
        raise ConnectionError

    jobs.calendar_range = boom
    jobs.calendar_import = boom
    run(ops.recorded(ledger, "calendar_import", jobs.run_calendar_import)())
    assert sent  # it did say so
    assert ledger.last_runs()["calendar_import"].outcome == ops.FAILED


def test_runs_running_at_once_count_their_own_sends(tmp_path):
    """Jobs share one event loop; one job's message must not make another
    job's quiet run look like a send."""
    ledger = ops.Ledger(tmp_path / "ops.db")
    jobs = make_jobs([])

    async def talks():
        await asyncio.sleep(0.01)
        await jobs.notify("hi", "agenda")

    async def silent():
        await asyncio.sleep(0.02)

    async def both():
        await asyncio.gather(
            ops.recorded(ledger, "talks", talks)(),
            ops.recorded(ledger, "silent", silent)(),
        )

    run(both())
    last = ledger.last_runs()
    assert last["talks"].outcome == ops.SENT
    assert last["silent"].outcome == ops.QUIET


def test_no_ledger_still_runs_the_job():
    ran = []

    async def job():
        ran.append(1)

    run(ops.recorded(None, "x", job)())
    assert ran == [1]


def test_the_scheduler_records_into_the_ledger(tmp_path):
    ledger = ops.Ledger(tmp_path / "ops.db")
    jobs = make_jobs([])
    scheduler = build_scheduler(jobs, Config(), ledger)
    job = scheduler.get_job("calendar_import")
    run(job.func())
    assert "calendar_import" in ledger.last_runs()


def test_report_shows_last_success_after_a_failure(tmp_path):
    ledger = ops.Ledger(tmp_path / "ops.db")
    now = datetime(2026, 12, 12, 9, 0, tzinfo=TZ)
    ok = ledger.start("ai_news", ME.label, now=(now - timedelta(days=1)).timestamp())
    ledger.finish(ok, ops.SENT, now=(now - timedelta(days=1)).timestamp() + 30)
    bad = ledger.start("ai_news", ME.label, now=(now - timedelta(hours=1)).timestamp())
    ledger.finish(bad, ops.FAILED, "TimeoutError", now=(now - timedelta(hours=1)).timestamp() + 5)
    q = ledger.start("daily_brief", ME.label, now=(now - timedelta(hours=1)).timestamp())
    ledger.finish(q, ops.QUIET, now=(now - timedelta(hours=1)).timestamp() + 2)

    text = ops.report(
        ledger,
        {
            "ai_news": now + timedelta(days=1),
            "daily_brief": now + timedelta(hours=23),
            "plan_check": now + timedelta(hours=2),
        },
        ["  on   agenda"],
        TZ,
        me=ME,
        now=now,
    )
    assert "`mini` · commit `abc1234`" in text
    news = next(line for line in text.splitlines() if line.startswith("`ai_news`"))
    assert "❌ failed TimeoutError 08:00" in news
    assert "last ok" in news
    brief = next(line for line in text.splitlines() if line.startswith("`daily_brief`"))
    assert "💤 quiet" in brief and "last ok" not in brief
    plan = next(line for line in text.splitlines() if line.startswith("`plan_check`"))
    assert "not run" in plan and "next 11:00" in plan
    # Soonest first.
    order = [line.split("`")[1] for line in text.splitlines() if line.startswith("`")]
    assert order.index("plan_check") < order.index("daily_brief") < order.index("ai_news")
    assert "on   agenda" in text


def test_report_flags_another_instance_running_now(tmp_path):
    ledger = ops.Ledger(tmp_path / "ops.db")
    now = datetime(2026, 12, 12, 9, 0, tzinfo=TZ)
    # Before this process started: the previous deploy, not a rival.
    ledger.start("x", "mini@old pid 1", now=(ME.started_at - timedelta(hours=1)).timestamp())
    assert "Another instance" not in ops.report(ledger, {}, [], TZ, me=ME, now=now)
    ledger.start("x", "laptop@abc1234 pid 9", now=(now - timedelta(minutes=5)).timestamp())
    text = ops.report(ledger, {}, [], TZ, me=ME, now=now)
    assert "Another instance" in text and "laptop@abc1234 pid 9" in text


def test_old_rows_are_pruned(tmp_path):
    path = tmp_path / "ops.db"
    ledger = ops.Ledger(path)
    old = datetime.now() - timedelta(days=ops.KEEP_DAYS + 1)
    ledger.start("ancient", "x", now=old.timestamp())
    ledger.start("recent", "x")
    ledger = ops.Ledger(path)
    assert set(ledger.last_runs()) == {"recent"}


def test_report_without_a_ledger_says_so():
    text = ops.report(None, {"daily_brief": None}, [], TZ, me=ME)
    assert "No job ledger" in text
    assert "paused" in text


# -- natural-language input ------------------------------------------------------


def test_natural_language_outcomes_are_counted(tmp_path):
    from alliegent.ops import nl_line

    ledger = ops.Ledger(tmp_path / "ops.db")
    ledger.nl_record(1, "add_task", "pending", latency=0.4, version="nl-1")
    ledger.nl_record(2, "query_tasks", "answered")
    ledger.nl_outcome(1, "added")
    assert ledger.nl_counts(0) == {"added": 1, "answered": 1}
    assert nl_line(ledger.nl_counts(0)) == (
        "**Natural language (7d)** — 2 read: 1 added · 1 answered"
    )


def test_the_report_shows_the_natural_language_line(tmp_path):
    ledger = ops.Ledger(tmp_path / "ops.db")
    ledger.nl_record(1, "add_task", "canceled")
    text = ops.report(ledger, {}, [], ZoneInfo("Asia/Seoul"))
    assert "Natural language (7d)" in text and "1 canceled" in text
