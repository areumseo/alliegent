from __future__ import annotations

from alliegent.cli import CHECKS, JOB_CHANNEL, JOBS, effective_config
from alliegent.config import Config, Secrets


def test_every_job_has_a_channel_route():
    """A job with no route would raise KeyError at --send time, which is
    exactly when someone is trying to verify their setup."""
    assert set(JOBS) == set(JOB_CHANNEL)


def test_a_check_is_not_a_job():
    """Checks report on the setup rather than producing a message, so they
    have nothing to send — and must not be held to the route invariant."""
    assert not set(CHECKS) & set(JOBS)


def test_routes_match_the_scheduled_jobs():
    assert JOB_CHANNEL["projectweek"] == "build"
    assert JOB_CHANNEL["review"] == "review"
    assert JOB_CHANNEL["brief"] == "agenda"


def test_effective_config_shows_defaults_the_toml_does_not_set():
    """The point of the command: a setting that lives only as a model
    default still shows the value that will actually run."""
    out = effective_config(Config(), Secrets(), duplicates={})
    assert "calendar_import.every_minutes = 15" in out
    assert 'agenda.props.calendar_id = "Calendar ID"' in out
    assert 'schedule.project_log_time = "22:00"' in out


def test_effective_config_never_prints_a_secret_value():
    """The output is meant to be pasted when asking why something is off."""
    secrets = Secrets(
        notion_token="notion-secret-value",
        discord_bot_token="discord-secret-value",
        notion_agenda_db_id="agenda-db-id-value",
    )
    out = effective_config(Config(), secrets, duplicates={})
    assert "notion-secret-value" not in out
    assert "discord-secret-value" not in out
    assert "agenda-db-id-value" not in out
    assert "NOTION_TOKEN = set" in out
    assert "ANTHROPIC_API_KEY = (unset)" in out


def test_effective_config_says_why_a_feature_is_off():
    out = effective_config(Config(), Secrets(notion_plans_db_id="x"), duplicates={})
    # Plans needs the assets database too; naming only the plans id would
    # send someone to check a setting that is already right.
    assert "off  plans — needs NOTION_ASSETS_DB_ID and NOTION_PLANS_DB_ID" in out
    assert "off  calendar import — needs CalDAV" in out


def test_effective_config_calls_half_configured_english_out():
    """main.py refuses to start when lessons are set without the other
    three databases, so the report must not call that on."""
    secrets = Secrets(notion_english_lessons_db_id="x")
    out = effective_config(Config(), secrets, duplicates={})
    assert "off  english — incomplete, the bot will not start" in out
    assert "NOTION_ENGLISH_REVIEWS_DB_ID" in out


def test_effective_config_names_duplicate_env_keys_without_values():
    out = effective_config(Config(), Secrets(), duplicates={"NOTION_TOKEN": 2})
    assert "NOTION_TOKEN appears 2 times" in out


def _bootable(**extra):
    return Secrets(
        notion_token="t",
        notion_agenda_db_id="a",
        discord_bot_token="d",
        discord_channel_id=1,
        **extra,
    )


def test_effective_config_says_the_bot_will_start():
    out = effective_config(Config(), _bootable(), duplicates={})
    assert "ok — required settings and every enabled feature's channel are set" in out


def test_effective_config_flags_a_missing_bot_token():
    """main.py requires it alongside the Notion settings, so without it
    nothing runs, however many features read on."""
    secrets = Secrets(notion_token="t", notion_agenda_db_id="a", discord_channel_id=1)
    out = effective_config(Config(), secrets, duplicates={})
    assert "the bot will not start:" in out
    assert "missing DISCORD_BOT_TOKEN" in out


def test_effective_config_flags_a_missing_channel_for_an_enabled_feature():
    secrets = Secrets(
        notion_token="t",
        notion_agenda_db_id="a",
        discord_bot_token="d",
        discord_agenda_channel_id=1,
        notion_karrot_db_id="k",
    )
    out = effective_config(Config(), secrets, duplicates={})
    assert "no channel for news" in out
    assert "no channel for karrot" in out
    # Review falls back to the agenda channel, so it is not flagged.
    assert "no channel for review" not in out


def test_effective_config_email_needs_the_smtp_login():
    out = effective_config(
        Config(), _bootable(ai_news_email_to="me@example.com"), duplicates={}
    )
    assert "off  ai news email — needs SMTP_USERNAME, SMTP_PASSWORD" in out
    on = effective_config(
        Config(),
        _bootable(
            ai_news_email_to="me@example.com", smtp_username="u", smtp_password="p"
        ),
        duplicates={},
    )
    assert "on   ai news email" in on
