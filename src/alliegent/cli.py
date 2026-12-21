"""Run a single job from the terminal, without waiting for its scheduled time.

Prints to stdout by default, so the Notion property mapping in alliegent.toml
can be checked before letting the scheduler loose:

    uv run python -m alliegent.cli brief
    uv run python -m alliegent.cli scaffold          # preview only
    uv run python -m alliegent.cli scaffold --commit # actually create rows
    uv run python -m alliegent.cli feeds             # what each news feed returns
    uv run python -m alliegent.cli config            # effective config, secrets redacted
    uv run python -m alliegent.cli ops               # the job ledger, as /ops shows it
    uv run python -m alliegent.cli plan              # last month against its plan
    uv run python -m alliegent.cli projectlog        # each project's day, as posted at 22:00
    uv run python -m alliegent.cli nleval            # NL parser vs tests/nl_cases.toml

Add --send to post the result to the Discord channel the job would normally
use. That verifies the token, the channel IDs, and the bot's permissions in
one shot, instead of waiting until 08:00 to find out something is wrong.
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from .agenda import AgendaService, ProjectService
from .config import DEFAULT_TOML, duplicate_env_keys, get_config, get_secrets
from .integrations.notion import NotionClient, NotionError
from .jobs import Jobs

JOBS = (
    "brief",
    "news",
    "incomplete",
    "planning",
    "scaffold",
    "projectweek",
    "review",
    "plan",
    "projectlog",
    "projectopen",
    "buildcosts",
    "buildtools",
    "calendarimport",
    "calendarcleanup",
)

# Diagnostics rather than jobs: they report on the setup instead of producing
# a message, so they have nothing to post and no channel to post it to.
CHECKS = ("feeds", "calendars", "config", "ops", "nleval")

# Which channel each job posts to, mirroring jobs.py.
JOB_CHANNEL = {
    "brief": "agenda",
    "news": "news",
    "incomplete": "agenda",
    "planning": "agenda",
    "scaffold": "agenda",
    "projectweek": "build",
    "review": "review",
    "plan": "assets",
    "projectlog": "build",
    "projectopen": "build",
    "buildcosts": "build",
    "buildtools": "build",
    "calendarimport": "agenda",
    "calendarcleanup": "agenda",
}


def _render_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"' if value else '""  # blank: off / unset'
    if isinstance(value, list):
        return "[" + ", ".join(_render_value(item) for item in value) + "]"
    return str(value)


def _render_config(values: dict, prefix: str = "") -> list[str]:
    """The merged config as dotted keys, so a default that lives only in
    config.py is printed beside the values alliegent.toml actually sets.
    Walking the model dump rather than a hand-kept list is the point: a new
    setting shows up here without anyone remembering to add it."""
    lines = []
    for key, value in values.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            lines.extend(_render_config(value, f"{path}."))
        else:
            lines.append(f"{path} = {_render_value(value)}")
    return lines


def _feature_lines(config, secrets) -> list[str]:
    """Which features the current settings switch on, and why the rest are
    off. Mirrors the wiring in main.py, where a feature is on exactly when
    its database (or channel, or key) is configured."""

    def on_off(name: str, on: bool, reason: str) -> str:
        return f"  {'on ' if on else 'off'}  {name}" + ("" if on else f" — {reason}")

    lines = [
        on_off(
            "agenda",
            bool(secrets.notion_token and secrets.notion_agenda_db_id),
            "needs NOTION_TOKEN and NOTION_AGENDA_DB_ID",
        ),
        on_off("projects", bool(secrets.notion_projects_db_id),
               "needs NOTION_PROJECTS_DB_ID"),
        on_off("karrot", bool(secrets.notion_karrot_db_id),
               "needs NOTION_KARROT_DB_ID"),
        on_off(
            "karrot expenses (net revenue)",
            bool(secrets.notion_karrot_db_id and secrets.notion_karrot_expenses_db_id),
            "needs NOTION_KARROT_EXPENSES_DB_ID; without it revenue is gross",
        ),
        on_off("assets", bool(secrets.notion_assets_db_id),
               "needs NOTION_ASSETS_DB_ID"),
        on_off(
            "plans",
            bool(secrets.notion_assets_db_id and secrets.notion_plans_db_id),
            "needs NOTION_ASSETS_DB_ID and NOTION_PLANS_DB_ID",
        ),
        on_off(
            "retirement",
            bool(secrets.notion_assets_db_id and secrets.notion_retirement_db_id),
            "needs NOTION_ASSETS_DB_ID and NOTION_RETIREMENT_DB_ID",
        ),
        on_off("build costs", bool(secrets.notion_build_tools_db_id),
               "needs NOTION_BUILD_TOOLS_DB_ID"),
        on_off(
            "build spend (actual usage charges)",
            bool(secrets.notion_build_tools_db_id and secrets.notion_build_spend_db_id),
            "needs NOTION_BUILD_SPEND_DB_ID; without it usage is estimated",
        ),
    ]

    english_needs = {
        "NOTION_ENGLISH_EXPRESSIONS_DB_ID": secrets.notion_english_expressions_db_id,
        "NOTION_ENGLISH_MISTAKES_DB_ID": secrets.notion_english_mistakes_db_id,
        "NOTION_ENGLISH_REVIEWS_DB_ID": secrets.notion_english_reviews_db_id,
        "DISCORD_ENGLISH_CHANNEL_ID": secrets.discord_english_channel_id,
    }
    if not secrets.notion_english_lessons_db_id:
        lines.append(on_off("english", False, "needs NOTION_ENGLISH_LESSONS_DB_ID"))
    else:
        missing = [name for name, value in english_needs.items() if not value]
        # main.py refuses to start in this state, so say so rather than
        # calling a half-configured feature on.
        lines.append(
            on_off("english", not missing,
                   "incomplete, the bot will not start: missing " + ", ".join(missing))
        )

    lines.append(on_off("mood", bool(secrets.discord_mood_channel_id),
                        "needs DISCORD_MOOD_CHANNEL_ID"))
    if secrets.discord_mood_channel_id:
        lines.append(on_off(
            "mood backup",
            bool(config.mood.backup_dir and secrets.mood_backup_key),
            "needs [mood] backup_dir and MOOD_BACKUP_KEY",
        ))
    lines.append(on_off("ai news + mention chat", bool(secrets.anthropic_api_key),
                        "needs ANTHROPIC_API_KEY"))
    # send_ai_news_email refuses without the SMTP login, so the address alone
    # does not mean an email goes out.
    email_needs = {
        "AI_NEWS_EMAIL_TO": secrets.ai_news_email_to,
        "SMTP_USERNAME": secrets.smtp_username,
        "SMTP_PASSWORD": secrets.smtp_password,
    }
    email_missing = [name for name, value in email_needs.items() if not value]
    lines.append(on_off("ai news email", not email_missing,
                        "needs " + ", ".join(email_missing)))
    lines.append(on_off("anthropic usage (live)", bool(secrets.anthropic_admin_key),
                        "needs ANTHROPIC_ADMIN_KEY"))
    lines.append(on_off("github private repos", bool(secrets.github_token),
                        "needs GITHUB_TOKEN; public repos work without it"))

    caldav = bool(secrets.icloud_username and secrets.icloud_app_password)
    lines.append(on_off(
        "calendar read",
        caldav or bool(secrets.calendar_ics_urls),
        "needs ICLOUD_USERNAME + ICLOUD_APP_PASSWORD, or CALENDAR_ICS_URLS",
    ))
    lines.append(on_off("calendar write", bool(secrets.icloud_write_calendar),
                        "needs ICLOUD_WRITE_CALENDAR"))
    import_reason = (
        "calendar_import.every_minutes is 0" if config.calendar_import.every_minutes <= 0
        else "agenda.props.calendar_id is blank" if not config.agenda.props.calendar_id
        else "needs CalDAV (an ICS feed is not synced from)"
    )
    lines.append(on_off(
        "calendar import",
        config.calendar_import.every_minutes > 0
        and bool(config.agenda.props.calendar_id)
        and caldav,
        import_reason,
    ))
    return lines


def _boot_lines(secrets) -> list[str]:
    """Whether the bot will start at all. main.py stops at boot on a missing
    required setting or on a missing channel for any feature that is on, so
    a feature can read "on" above while the whole process refuses to run."""
    from .main import REQUIRED, enabled_routes

    problems = [
        f"  ⚠️ missing {name.upper()}" for name in REQUIRED if not getattr(secrets, name)
    ]
    for kind in enabled_routes(secrets):
        try:
            secrets.channel_for(kind)
        except RuntimeError:
            problems.append(
                f"  ⚠️ no channel for {kind}: set DISCORD_{kind.upper()}_CHANNEL_ID "
                "or DISCORD_CHANNEL_ID"
            )
    if not problems:
        return ["  ok — required settings and every enabled feature's channel are set"]
    return ["  the bot will not start:", *problems]


def effective_config(config, secrets, duplicates: dict | None = None) -> str:
    """What will actually run: alliegent.toml merged over the model defaults,
    which features that switches on, and which secrets are present.

    Secret values are never printed, only whether each is set — this output
    is meant to be pasted into a chat or an issue when asking why something
    is off, so it has to be safe to share as-is."""
    source = (
        f"{DEFAULT_TOML.name} merged over the defaults in config.py"
        if DEFAULT_TOML.exists()
        else f"no {DEFAULT_TOML.name}; model defaults only"
    )
    lines = [f"Effective config ({source})", ""]
    lines.extend(_render_config(config.model_dump()))
    lines.extend(["", "Bot start"])
    lines.extend(_boot_lines(secrets))
    lines.extend(["", "Features"])
    lines.extend(_feature_lines(config, secrets))
    lines.extend(["", "Secrets (presence only, values never shown)"])
    for name in type(secrets).model_fields:
        lines.append(f"  {name.upper()} = {'set' if getattr(secrets, name) else '(unset)'}")
    duplicates = duplicate_env_keys() if duplicates is None else duplicates
    if duplicates:
        lines.extend(["", "⚠️ Duplicate keys in .env (the last one wins):"])
        lines.extend(f"  {key} appears {count} times" for key, count in duplicates.items())
    return "\n".join(lines)


async def send_to_discord(secrets, kind: str, message: str) -> None:
    """Log in, post to the channel for `kind`, log out.

    A one-shot connection rather than the long-lived bot: this is a check,
    not a service.
    """
    import discord

    from . import reports

    secrets.require("discord_bot_token")
    channel_id = secrets.channel_for(kind)

    client = discord.Client(intents=discord.Intents.default())
    failure: Exception | None = None

    @client.event
    async def on_ready() -> None:
        nonlocal failure
        try:
            channel = client.get_channel(channel_id) or await client.fetch_channel(
                channel_id
            )
            for part in reports.chunk(message):
                await channel.send(part)
            print(f"\nSent to Discord → #{getattr(channel, 'name', channel_id)}")
        except Exception as exc:  # surfaced after the client shuts down
            failure = exc
        finally:
            await client.close()

    await client.start(secrets.discord_bot_token)
    if failure is not None:
        raise failure


async def check_feeds(config) -> int:
    """Report what each news feed is actually returning right now.

    The morning log can only say a publication was silent, which reads the
    same whether its feed moved, started refusing this user agent, or just had
    a quiet day. This is the answer to "is VentureBeat dead or was yesterday
    slow?", available at the moment the question comes up.
    """
    from .integrations.news_feeds import FEEDS, check

    print(f"Checking {len(FEEDS)} feeds\n")
    broken = []
    for health in sorted(await check(), key=lambda h: h.source):
        newest = (
            health.newest.astimezone(config.tz).strftime("%Y-%m-%d %H:%M")
            if health.newest
            else "-"
        )
        mark = "ok " if health.ok else "!! "
        print(f"{mark}{health.source:<26}{health.detail:<18}{health.entries:>3}  {newest}")
        if not health.ok:
            broken.append(health)

    if broken:
        print(
            f"\n{len(broken)} feed(s) returned nothing usable. Find the current URL "
            "or drop the publication, in integrations/news_feeds.py — a feed left "
            "in the list stays silent instead of failing."
        )
    return 1 if broken else 0


async def plan_status(plans, today) -> str:
    """Why `plan` had nothing to show, which is most days.

    Reading the rows at all proves the database id, the integration's access
    and the column names -- the three things that would otherwise first fail
    on the 1st, at nine, in the channel.
    """
    if plans is None:
        return "Plans are off: NOTION_ASSETS_DB_ID and NOTION_PLANS_DB_ID are both needed."
    from .plans import month_of, previous_month

    rows = await plans.all_plans()
    if not rows:
        return "The Plans database has no rows with a YYYY-MM title."
    month = month_of(previous_month(today.replace(day=1)))
    return (
        f"Read {len(rows)} months of plan ({rows[0].month} to {rows[-1].month}). "
        f"Nothing to show for {month}: no row for it yet, or no snapshot "
        f"dated after it ended."
    )


async def check_calendars(config) -> int:
    """The calendars on the account, the agenda's categories, and which
    calendar files under which -- what CALENDAR_CATEGORIES has to be written
    against."""
    from .calendar_import import parse_categories
    from .integrations.calendar import CALDAV_URL, calendar_names

    secrets = get_secrets()
    if not (secrets.icloud_username and secrets.icloud_app_password):
        print("No CalDAV account: set ICLOUD_USERNAME and ICLOUD_APP_PASSWORD.")
        return 1
    names = await asyncio.to_thread(
        calendar_names, CALDAV_URL, secrets.icloud_username, secrets.icloud_app_password
    )
    agenda = AgendaService(
        NotionClient(secrets.notion_token), config, secrets.notion_agenda_db_id
    )
    offered = await agenda.category_names()
    mapping = parse_categories(secrets.calendar_categories)
    print("Agenda categories: " + ", ".join(offered))
    print("\nCalendar -> category")
    for name in names:
        target = mapping.get(name.casefold())
        if target is None:
            note = "(not mapped: inferred from past titles)"
        elif target not in offered:
            note = f"{target}  ⚠️ not an agenda category, so it is ignored"
        else:
            note = target
        print(f"  {name}: {note}")
    unknown = [k for k in mapping if k not in {n.casefold() for n in names}]
    if unknown:
        print("\n⚠️ Mapped but no such calendar: " + ", ".join(unknown))
    return 0


async def _run(name: str, commit: bool, send: bool) -> int:
    config = get_config()
    # Before the secrets: a check needs the network, not a Notion token, and
    # refusing to run one because .env is incomplete helps nobody.
    if name == "feeds":
        return await check_feeds(config)
    if name == "calendars":
        return await check_calendars(config)
    if name == "config":
        # No Notion token required: this is the command for finding out
        # which settings are missing, so it must run when they are.
        print(effective_config(config, get_secrets()))
        return 0
    if name == "nleval":
        return await nl_eval(config, get_secrets())
    if name == "ops":
        # For when Discord is the thing that is down: the same report as
        # /ops, read straight from the ledger file. The scheduler lives in
        # the bot's process, so there is no "next run" from here, and the
        # instance line is this shell, not the bot.
        from .ops import Ledger, report

        path = config.ops.resolved_path
        ledger = Ledger(path) if path.exists() else None
        print(report(ledger, {}, _feature_lines(config, get_secrets()), config.tz))
        return 0

    secrets = get_secrets()
    secrets.require("notion_token", "notion_agenda_db_id")

    async def printer(message: str, kind: str = "") -> None:  # pragma: no cover
        print(message)

    client = NotionClient(secrets.notion_token)
    agenda = AgendaService(client, config, secrets.notion_agenda_db_id)
    projects = (
        ProjectService(client, config, secrets.notion_projects_db_id)
        if secrets.notion_projects_db_id
        else None
    )
    from .assets import AssetService
    from .integrations.calendar import make_range_source, make_source
    from .plans import PlanService

    assets = (
        AssetService(client, config, secrets.notion_assets_db_id)
        if secrets.notion_assets_db_id
        else None
    )
    plans = (
        PlanService(client, config, secrets.notion_plans_db_id)
        if assets and secrets.notion_plans_db_id
        else None
    )
    from .build_costs import ToolService

    costs = (
        ToolService(
            client,
            config,
            secrets.notion_build_tools_db_id,
            secrets.notion_build_spend_db_id,
        )
        if secrets.notion_build_tools_db_id
        else None
    )
    jobs = Jobs(
        agenda,
        projects,
        config,
        printer,
        assets=assets,
        plans=plans,
        costs=costs,
        anthropic_api_key=secrets.anthropic_api_key,
        calendar_source=make_source(secrets),
        calendar_range=make_range_source(secrets),
        secrets=secrets,
    )

    try:
        if name == "brief":
            message = await jobs.build_daily_brief()
        elif name == "incomplete":
            message = await jobs.build_incomplete_alert()
        elif name == "news":
            message = await jobs.build_ai_news()
        elif name == "planning":
            message = await jobs.build_weekly_planning()
        elif name == "projectweek":
            message = await jobs.build_project_week()
        elif name == "review":
            message = await jobs.build_weekly_review()
        elif name == "projectlog":
            # One message per project, each headed with its name as the forum
            # post's title would be. Nothing is posted and no thread is made.
            logs, _ = await jobs.build_project_logs()
            message = "\n\n".join(f"**{p.title}**\n{m}" for p, m in logs) or None
        elif name == "projectopen":
            message = await jobs.build_project_open()
        elif name == "buildcosts":
            # The report /build costs gives: last month, the year so far and
            # the year expected. The same text goes out on the 1st.
            message = await jobs.build_costs()
        elif name == "buildtools":
            message = await jobs.build_tools()
        elif name == "plan":
            # Never writes: no link, no Revised. A preview that changed the
            # database would make the real run on the 1st report nothing.
            message = await jobs.build_plan_check(commit=False)
            if message is None:
                print(await plan_status(plans, jobs.today()))
        elif name == "calendarimport":
            message = await jobs.calendar_import(commit=commit)
            if not commit:
                print("(preview only — pass --commit to actually add the rows)\n")
                if message is None:
                    print("Nothing new to add from the calendar.")
        elif name == "calendarcleanup":
            # Lists only; saves the numbered list /cleanup N picks from.
            message = await jobs.calendar_cleanup()
        elif name == "scaffold":
            message = await jobs.week_scaffold(commit=commit)
            if not commit:
                print("(preview only — pass --commit to actually create rows)\n")
        else:  # pragma: no cover - argparse restricts choices
            raise ValueError(name)
    except NotionError as exc:
        print(f"\nNotion error: {exc}")
        print("Run scripts/inspect_notion.py and fix the mappings in alliegent.toml.")
        return 1
    except RuntimeError as exc:
        print(f"\n{exc}")
        return 1
    finally:
        await client.aclose()

    print(message if message is not None else "(nothing to report)")

    if send:
        if message is None:
            print("\nNothing to report, so nothing was sent.")
            return 0
        try:
            await send_to_discord(secrets, JOB_CHANNEL[name], message)
        except RuntimeError as exc:
            print(f"\n{exc}")
            return 1
        except Exception as exc:
            print(f"\nDiscord send failed: {type(exc).__name__}: {exc}")
            print("Check that the bot can view and post in that channel.")
            return 1
    return 0


async def nl_eval(config, secrets) -> int:
    """Run the parser over the fixed sentences and report each miss.

    Calls the real model, so it costs a little and is not part of the test
    suite: run it after changing the prompt or schema in nl_input.py.
    """
    import tomllib
    from datetime import date
    from pathlib import Path

    from anthropic import AsyncAnthropic

    from . import nl_input
    from .config import REPO_ROOT

    secrets.require("anthropic_api_key")
    cases = tomllib.loads((Path(REPO_ROOT) / "tests" / "nl_cases.toml").read_text())
    today = date.fromisoformat(cases["today"])
    vocab = nl_input.Vocabulary(
        tuple(cases["categories"]), tuple(cases["priorities"]), tuple(cases["projects"])
    )
    client = AsyncAnthropic(api_key=secrets.anthropic_api_key)
    misses = 0
    for case in cases["case"]:
        try:
            parsed = await nl_input.parse(client, config.nl.model, case["text"], today, vocab)
            day, _ = nl_input.resolve_day(parsed, today)
            got = {
                "intent": parsed.intent,
                "day": day.isoformat() if day else "-",
                "time": parsed.time or "-",
                "category": parsed.category or "-",
                "priority": parsed.priority or "-",
                "project": parsed.project or "-",
                "range": parsed.range or "-",
            }
        except (nl_input.ParseError, nl_input.Clarify) as exc:
            got = {"error": str(exc)}
        wrong = {
            k: (v, got.get(k)) for k, v in case.items() if k != "text" and got.get(k) != v
        }
        misses += bool(wrong)
        mark = "✗" if wrong else "✓"
        detail = "  " + ", ".join(f"{k}: want {w}, got {g}" for k, (w, g) in wrong.items())
        print(f"{mark} {case['text']}{detail if wrong else ''}")
    await client.close()
    total = len(cases["case"])
    print(f"\n{total - misses}/{total} as expected ({nl_input.PROMPT_VERSION}, {config.nl.model})")
    return 1 if misses else 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="alliegent.cli", description=__doc__)
    parser.add_argument("job", choices=(*JOBS, *CHECKS))
    parser.add_argument(
        "--commit",
        action="store_true",
        help="for the scaffold job, actually create the rows in Notion",
    )
    parser.add_argument(
        "--send",
        action="store_true",
        help="post the result to the Discord channel this job uses",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)
    logging.getLogger("discord").setLevel(logging.WARNING)
    # discord.py warns about missing voice support on every connect; this bot
    # only posts text, so the warning is pure noise.
    logging.getLogger("discord.client").setLevel(logging.ERROR)
    return asyncio.run(_run(args.job, args.commit, args.send))


if __name__ == "__main__":
    raise SystemExit(main())
