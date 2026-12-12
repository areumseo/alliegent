"""Cron scheduling for the jobs, sharing the bot's asyncio loop."""

from __future__ import annotations

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from . import ops
from .config import Config
from .jobs import Jobs

log = logging.getLogger(__name__)


def _hhmm(value: str) -> tuple[int, int]:
    hour, minute = value.split(":")
    return int(hour), int(minute)


# Which channel a failing job should complain in. A job that dies quietly is
# indistinguishable from a job with nothing to say, and this bot is built to
# stay quiet when there is nothing to say -- so the two look identical.
JOB_CHANNELS = {
    "daily_brief": "agenda",
    "incomplete_alert": "agenda",
    "weekly_planning": "agenda",
    "week_scaffold": "agenda",
    "weekly_review": "review",
    "project_week": "build",
    "ai_news": "news",
    "karrot_report": "karrot",
    "karrot_candidates": "karrot",
    "asset_prompt": "assets",
    "english_quiz": "english",
    "bonus_rollover": "assets",
    "espp_rollover": "assets",
    "plan_check": "assets",
    "project_log": "build",
    "project_open": "build",
    "build_costs": "build",
    "calendar_import": "agenda",
    "calendar_cleanup": "agenda",
    "mood_checkin": "mood",
    "mood_week": "mood",
    "mood_cleanup": "mood",
    "mood_backup": "mood",
}


def _announcing(jobs: Jobs, name: str, func, ledger: ops.Ledger | None = None):
    """Run a job, and say so in its own channel when it fails.

    Once per scheduled run, which is the same cadence as the message that
    failed to arrive -- so a job broken for two days says so twice, rather
    than leaving two days of silence to be noticed by accident.
    """
    kind = JOB_CHANNELS.get(name.split("@")[0], "agenda")
    body = ops.recorded(ledger, name, func)

    async def run() -> None:
        try:
            await body()
        except Exception as exc:
            log.exception("%s failed", name)
            try:
                # The instance, so a failure from a second copy of the bot
                # (an old checkout, a laptop left running) names itself.
                await jobs.notify(
                    f"⚠️ `{name}` failed: {type(exc).__name__}. "
                    "The message it would have sent is missing, not empty. "
                    f"(`{ops.instance().label}`)",
                    kind,
                )
            except Exception:
                # Reporting the failure must not become a second failure.
                log.exception("could not report the failure of %s", name)

    return run


def build_scheduler(
    jobs: Jobs, config: Config, ledger: ops.Ledger | None = None
) -> AsyncIOScheduler:
    sched = config.schedule
    scheduler = AsyncIOScheduler(timezone=config.tz)

    def add(name: str, func, *, time: str, day_of_week: str | None = None) -> None:
        # An empty time is how a job is switched off in alliegent.toml.
        if not time.strip():
            log.info("skipped %s (no time configured)", name)
            return
        hour, minute = _hhmm(time)
        trigger = CronTrigger(
            hour=hour, minute=minute, day_of_week=day_of_week, timezone=config.tz
        )
        scheduler.add_job(
            _announcing(jobs, name, func, ledger),
            trigger,
            id=name,
            name=name,
            # A missed run (deploy, restart, host sleep) should still fire if
            # we come back within the hour, but never pile up duplicates.
            misfire_grace_time=3600,
            coalesce=True,
            max_instances=1,
        )
        log.info("scheduled %s at %s%s", name, time, f" ({day_of_week})" if day_of_week else "")

    add("daily_brief", jobs.run_daily_brief, time=sched.daily_brief)
    add("ai_news", jobs.run_ai_news, time=sched.ai_news)
    add(
        "karrot_candidates",
        jobs.run_karrot_candidates,
        time=sched.karrot_candidates_time,
        day_of_week=sched.karrot_candidates_weekday,
    )
    add(
        "karrot_report",
        jobs.run_karrot_report,
        time=sched.karrot_report_time,
        day_of_week=sched.karrot_report_weekday,
    )
    # One job per configured time; the id carries the time so two runs of the
    # same alert don't collide on a single id.
    for when in sched.incomplete_alert:
        add(f"incomplete_alert@{when}", jobs.run_incomplete_alert, time=when)
    add("english_quiz", jobs.run_english_quiz, time=sched.english_quiz)
    if jobs.mood is not None:
        add("mood_checkin", jobs.run_mood_checkin, time=sched.mood_checkin)
        add(
            "mood_week",
            jobs.run_mood_week,
            time=sched.mood_week_time,
            day_of_week=sched.mood_week_weekday,
        )
        add("mood_cleanup", jobs.run_mood_cleanup, time=sched.mood_cleanup)
        if config.mood.backup_dir:
            add(
                "mood_backup",
                jobs.run_mood_backup,
                time=sched.mood_backup_time,
                day_of_week=sched.mood_backup_weekday,
            )
    if sched.bonus_rollover_time.strip() and sched.bonus_rollover_months:
        hour, minute = _hhmm(sched.bonus_rollover_time)
        months = ",".join(str(m) for m in sched.bonus_rollover_months)
        scheduler.add_job(
            _announcing(jobs, "bonus_rollover", jobs.run_bonus_rollover, ledger),
            CronTrigger(
                month=months,
                day=sched.bonus_rollover_day,
                hour=hour,
                minute=minute,
                timezone=config.tz,
            ),
            id="bonus_rollover",
            name="bonus_rollover",
            # A day's grace: this runs twice a year, and missing it because the
            # server was restarting at 09:00 would leave a bonus counted twice.
            misfire_grace_time=24 * 3600,
            coalesce=True,
            max_instances=1,
        )
        log.info(
            "scheduled bonus_rollover on day %d of months %s at %s",
            sched.bonus_rollover_day,
            months,
            sched.bonus_rollover_time,
        )
    if sched.espp_rollover_time.strip():
        from datetime import date as _date
        from datetime import datetime as _datetime
        from datetime import time as _time
        from datetime import timedelta as _timedelta

        hour, minute = _hhmm(sched.espp_rollover_time)
        now = _datetime.now(config.tz)
        for end in sched.espp_purchase_dates:
            # The day after the period closes: the purchase price is set at the
            # close, so the contributions are shares from then on.
            day = _date.fromisoformat(end) + _timedelta(days=1)
            when = _datetime.combine(day, _time(hour, minute), tzinfo=config.tz)
            if when <= now:
                continue
            scheduler.add_job(
                _announcing(
                    jobs, f"espp_rollover@{day.isoformat()}", jobs.run_espp_rollover, ledger
                ),
                DateTrigger(run_date=when, timezone=config.tz),
                id=f"espp_rollover@{day.isoformat()}",
                name=f"espp_rollover@{day.isoformat()}",
                misfire_grace_time=24 * 3600,
                max_instances=1,
            )
            log.info("scheduled espp_rollover on %s at %s", day, sched.espp_rollover_time)
    add("plan_check", jobs.run_plan_check, time=sched.plan_report_time)
    add("project_log", jobs.run_project_log, time=sched.project_log_time)
    add("project_open", jobs.run_project_open, time=sched.project_open_time)
    every = config.calendar_import.every_minutes
    if every > 0:
        scheduler.add_job(
            # Recorded but not announced: it reports its own failures, once a day.
            ops.recorded(ledger, "calendar_import", jobs.run_calendar_import),
            CronTrigger(minute=f"*/{every}", timezone=config.tz),
            id="calendar_import",
            name="calendar_import",
            # Frequent and idempotent: a missed run is caught up by the next.
            misfire_grace_time=every * 60,
            coalesce=True,
            max_instances=1,
        )
        log.info("scheduled calendar_import every %d minutes", every)
    if sched.build_costs_time.strip():
        hour, minute = _hhmm(sched.build_costs_time)
        scheduler.add_job(
            _announcing(jobs, "build_costs", jobs.run_build_costs, ledger),
            CronTrigger(
                day=sched.build_costs_day, hour=hour, minute=minute, timezone=config.tz
            ),
            id="build_costs",
            name="build_costs",
            # Once a month: a restart at 09:30 should not cost the settlement.
            misfire_grace_time=24 * 3600,
            coalesce=True,
            max_instances=1,
        )
        log.info(
            "scheduled build_costs on day %d at %s",
            sched.build_costs_day,
            sched.build_costs_time,
        )
    add(
        "asset_prompt",
        jobs.run_asset_prompt,
        time=sched.asset_prompt_time,
        day_of_week=sched.asset_prompt_weekday,
    )
    add(
        "weekly_planning",
        jobs.run_weekly_planning,
        time=sched.weekly_planning_time,
        day_of_week=sched.weekly_planning_weekday,
    )
    add(
        "calendar_cleanup",
        jobs.run_calendar_cleanup,
        time=sched.calendar_cleanup_time,
        day_of_week=sched.calendar_cleanup_weekday,
    )
    add(
        "week_scaffold",
        jobs.run_week_scaffold,
        time=sched.week_scaffold_time,
        day_of_week=sched.week_scaffold_weekday,
    )
    add(
        "project_week",
        jobs.run_project_week,
        time=sched.project_week_time,
        day_of_week=sched.project_week_weekday,
    )
    add(
        "weekly_review",
        jobs.run_weekly_review,
        time=sched.weekly_review_time,
        day_of_week=sched.weekly_review_weekday,
    )
    return scheduler
