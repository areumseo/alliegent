"""Natural-language input on Discord: routing, previews, and the buttons."""

from __future__ import annotations

import time as clock
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace

import discord
import pytest

from alliegent import nl_input
from alliegent.agenda import AgendaService
from alliegent.config import Config, Secrets
from alliegent.integrations import discord_nl
from alliegent.integrations.discord_bot import AlliegentBot
from alliegent.nl_input import Parsed, ParseError
from alliegent.ops import Ledger

from .conftest import FakeNotionClient, make_page

AGENDA = 50
OTHER = 60
ME = 999
TODAY = date(2026, 12, 21)

SCHEMA = {
    "Name": {"type": "title"},
    "Date": {"type": "date"},
    "Status": {"type": "status"},
    "Category": {
        "type": "select",
        "select": {"options": [{"name": "Work"}, {"name": "Personal"}]},
    },
    "Priority": {
        "type": "select",
        "select": {"options": [{"name": "Low"}, {"name": "High"}]},
    },
}


def make_bot(monkeypatch, tmp_path, pages=None, mood=False):
    client = FakeNotionClient({"ds_agenda-db": pages or []}, schema=SCHEMA)
    config = Config()
    ledger = Ledger(tmp_path / "ops.db")
    bot = AlliegentBot(
        config=config,
        agenda=AgendaService(client, config, "agenda-db"),
        projects=None,
        secrets=Secrets(
            discord_channel_id=1,
            discord_agenda_channel_id=AGENDA,
            discord_mood_channel_id=70 if mood else 0,
            anthropic_api_key="sk-test",
        ),
        ledger=ledger,
        mood=object() if mood else None,
    )
    monkeypatch.setattr(
        AlliegentBot,
        "user",
        property(lambda self: SimpleNamespace(
            id=ME, mentioned_in=lambda m: f"<@{ME}>" in m.content
        )),
    )
    monkeypatch.setattr(AlliegentBot, "today", lambda self: TODAY)
    return bot, client, ledger


def answer_with(monkeypatch, parsed=None, error=None):
    calls = []

    async def fake_parse(client, model, text, today, vocab):
        calls.append((text, vocab))
        if error:
            raise error
        return parsed

    monkeypatch.setattr(nl_input, "parse", fake_parse)
    return calls


class Message:
    _next = 5000

    def __init__(self, content, channel=AGENDA, author=1, parent=None):
        Message._next += 1
        self.id = Message._next
        self.content = content
        self.author = SimpleNamespace(id=author, bot=False)
        self.mention_everyone = False
        self.reference = None
        self.replies = []

        @asynccontextmanager
        async def typing():
            yield

        self.channel = SimpleNamespace(id=channel, parent_id=parent, typing=typing)

    async def reply(self, text, view=None, **_):
        self.replies.append((text, view))
        return SimpleNamespace(id=self.id + 100000, content=text, edit=None)


class Response:
    def __init__(self):
        self.edits, self.sent, self.deferred = [], [], False

    async def edit_message(self, **kwargs):
        self.edits.append(kwargs)

    async def send_message(self, text, **kwargs):
        self.sent.append((text, kwargs))

    async def defer(self):
        self.deferred = True


class Interaction:
    def __init__(self, action, key, user=1, values=None, content="📌 preview"):
        self.data = {"custom_id": f"nl:{action}:{key}", "values": values or []}
        self.user = SimpleNamespace(id=user)
        self.message = SimpleNamespace(content=content)
        self.response = Response()
        self.final = []
        self.type = discord.InteractionType.component

    async def edit_original_response(self, **kwargs):
        self.final.append(kwargs)


def outcomes(ledger, since=0):
    return ledger.nl_counts(since)


# -- routing -------------------------------------------------------------------


async def test_a_plain_line_in_agenda_is_read(monkeypatch, tmp_path):
    bot, _, _ = make_bot(monkeypatch, tmp_path)
    calls = answer_with(monkeypatch, Parsed("add_task", title="우유"))
    await bot.on_message(Message("우유 사야 해"))
    assert calls and calls[0][0] == "우유 사야 해"


async def test_a_thread_under_agenda_counts_as_agenda(monkeypatch, tmp_path):
    bot, _, _ = make_bot(monkeypatch, tmp_path)
    calls = answer_with(monkeypatch, Parsed("add_task", title="우유"))
    await bot.on_message(Message("우유 사야 해", channel=55, parent=AGENDA))
    assert calls


async def test_elsewhere_only_a_mention_is_read(monkeypatch, tmp_path):
    bot, _, _ = make_bot(monkeypatch, tmp_path)
    calls = answer_with(monkeypatch, Parsed("add_task", title="우유"))
    await bot.on_message(Message("우유 사야 해", channel=OTHER))
    assert calls == []
    await bot.on_message(Message(f"<@{ME}> 우유 사야 해", channel=OTHER))
    assert calls[0][0] == "우유 사야 해"


async def test_mood_never_reaches_the_parser(monkeypatch, tmp_path):
    bot, _, _ = make_bot(monkeypatch, tmp_path, mood=True)
    calls = answer_with(monkeypatch, Parsed("add_task", title="x"))
    handled = []

    async def mood_handler(_bot, message):
        handled.append(message)

    monkeypatch.setattr("alliegent.integrations.discord_mood.handle_message", mood_handler)
    await bot.on_message(Message(f"<@{ME}> 오늘 너무 힘들었어", channel=70))
    assert handled and calls == []


async def test_the_same_message_is_read_once(monkeypatch, tmp_path):
    bot, _, _ = make_bot(monkeypatch, tmp_path)
    calls = answer_with(monkeypatch, Parsed("add_task", title="우유"))
    message = Message("우유 사야 해")
    await bot.on_message(message)
    await bot.on_message(message)
    assert len(calls) == 1
    # And across a restart: the ids are kept on disk.
    again, _, _ = make_bot(monkeypatch, tmp_path)
    await again.on_message(message)
    assert len(calls) == 1


async def test_a_long_message_in_agenda_is_turned_away_unread(monkeypatch, tmp_path):
    bot, _, _ = make_bot(monkeypatch, tmp_path)
    calls = answer_with(monkeypatch, Parsed("other"))
    message = Message("가" * 301)
    await bot.on_message(message)
    assert calls == [] and "long" in message.replies[0][0]


async def test_other_requests_go_to_chat_when_mentioned(monkeypatch, tmp_path):
    bot, _, ledger = make_bot(monkeypatch, tmp_path)
    answer_with(monkeypatch, Parsed("other"))
    got = []

    async def chat(channel_id, text):
        got.append(text)
        return "done"

    bot.chat.respond = chat
    await bot.on_message(Message(f"<@{ME}> 치과 끝났어"))
    assert got == ["치과 끝났어"]
    assert outcomes(ledger) == {"chat": 1}


async def test_other_requests_unmentioned_get_a_pointer(monkeypatch, tmp_path):
    bot, _, ledger = make_bot(monkeypatch, tmp_path)
    answer_with(monkeypatch, Parsed("other"))

    async def chat(*_):
        raise AssertionError("not mentioned: chat stays out of it")

    bot.chat.respond = chat
    message = Message("치과 끝났어")
    await bot.on_message(message)
    assert "/done" in message.replies[0][0]
    assert outcomes(ledger) == {"unclear": 1}


async def test_a_parse_failure_falls_back_to_the_command(monkeypatch, tmp_path):
    bot, client, ledger = make_bot(monkeypatch, tmp_path)
    answer_with(monkeypatch, error=ParseError("timeout"))
    message = Message("우유 사야 해")
    await bot.on_message(message)
    assert "/add" in message.replies[0][0]
    assert client.created == []
    assert outcomes(ledger) == {"failed": 1}


# -- reading -------------------------------------------------------------------


async def test_a_query_is_answered_without_asking(monkeypatch, tmp_path):
    pages = [
        make_page("a", "Report", day="2026-12-22"),
        make_page("b", "Gym", day="2026-12-23", status="Done"),
        make_page("c", "Next week thing", day="2026-12-29"),
    ]
    bot, client, ledger = make_bot(monkeypatch, tmp_path, pages)
    answer_with(monkeypatch, Parsed("query_tasks", range="this_week"))
    message = Message("이번 주 뭐 남았어?")
    await bot.on_message(message)
    text, view = message.replies[0]
    assert view is None
    assert "Report" in text and "Gym" not in text and "Next week thing" not in text
    assert client.created == [] and client.updated == []
    assert outcomes(ledger) == {"answered": 1}


async def test_undated_items_can_be_asked_for(monkeypatch, tmp_path):
    pages = [make_page("a", "우유"), make_page("b", "x", day="2026-12-22")]
    bot, _, _ = make_bot(monkeypatch, tmp_path, pages)
    answer_with(monkeypatch, Parsed("query_tasks", range="undated"))
    message = Message("날짜 없는 거 뭐 있어?")
    await bot.on_message(message)
    assert "우유" in message.replies[0][0] and "x" not in message.replies[0][0].split("\n", 1)[1]


# -- adding --------------------------------------------------------------------


async def preview(monkeypatch, tmp_path, parsed, pages=None):
    bot, client, ledger = make_bot(monkeypatch, tmp_path, pages)
    answer_with(monkeypatch, parsed)
    message = Message("…")
    await bot.on_message(message)
    return bot, client, ledger, message


async def test_an_add_is_previewed_and_nothing_written_yet(monkeypatch, tmp_path):
    bot, client, ledger, message = await preview(
        monkeypatch, tmp_path, Parsed("add_task", title="치과 예약", date_text="내일", time="15:00")
    )
    text, view = message.replies[0]
    assert text.startswith("📌 **치과 예약** — Tue 12/22 15:00")
    ids = {item.custom_id for item in view.children}
    assert ids == {f"nl:add:{message.id}", f"nl:cancel:{message.id}", f"nl:cat:{message.id}"}
    assert client.created == []
    assert outcomes(ledger) == {"pending": 1}


async def test_the_category_is_guessed_from_history_and_marked(monkeypatch, tmp_path):
    history = [
        make_page("h1", "Cafe shift", day="2026-12-14", category="Work"),
    ]
    _, _, _, message = await preview(
        monkeypatch, tmp_path, Parsed("add_task", title="Cafe shift", date_text="내일"), history
    )
    assert "Category: Work (guessed)" in message.replies[0][0]


async def test_add_writes_once_with_adds_own_code(monkeypatch, tmp_path):
    bot, client, ledger, message = await preview(
        monkeypatch, tmp_path,
        Parsed("add_task", title="치과 예약", date_text="내일", time="15:00", priority="High"),
    )
    tap = Interaction("add", message.id)
    await bot.on_interaction(tap)
    assert len(client.created) == 1
    props = client.created[0][1]
    assert props["Name"]["title"][0]["text"]["content"] == "치과 예약"
    assert props["Date"]["date"]["start"].startswith("2026-12-22T15:00")
    assert props["Priority"]["select"]["name"] == "High"
    assert tap.final[0]["content"].startswith("✅ Added — **치과 예약**")
    assert outcomes(ledger) == {"added": 1}

    # A second tap adds nothing more.
    again = Interaction("add", message.id)
    await bot.on_interaction(again)
    assert len(client.created) == 1


async def test_an_undated_add_goes_in_without_a_date(monkeypatch, tmp_path):
    bot, client, _, message = await preview(
        monkeypatch, tmp_path, Parsed("add_task", title="우유 사기")
    )
    await bot.on_interaction(Interaction("add", message.id))
    assert "Date" not in client.created[0][1]


async def test_cancel_writes_nothing(monkeypatch, tmp_path):
    bot, client, ledger, message = await preview(
        monkeypatch, tmp_path, Parsed("add_task", title="우유 사기")
    )
    tap = Interaction("cancel", message.id)
    await bot.on_interaction(tap)
    assert client.created == []
    assert tap.response.edits[0]["view"] is None
    assert "Canceled" in tap.response.edits[0]["content"]
    assert outcomes(ledger) == {"canceled": 1}
    await bot.on_interaction(Interaction("add", message.id))
    assert client.created == []


async def test_only_the_asker_can_answer(monkeypatch, tmp_path):
    bot, client, _, message = await preview(
        monkeypatch, tmp_path, Parsed("add_task", title="우유 사기")
    )
    tap = Interaction("add", message.id, user=2)
    await bot.on_interaction(tap)
    assert client.created == [] and tap.response.sent


async def test_choosing_a_category_changes_what_is_added(monkeypatch, tmp_path):
    bot, client, _, message = await preview(
        monkeypatch, tmp_path, Parsed("add_task", title="우유 사기")
    )
    pick = Interaction("cat", message.id, values=["Personal"])
    await bot.on_interaction(pick)
    assert "Category: Personal" in pick.response.edits[0]["content"]
    await bot.on_interaction(Interaction("add", message.id))
    assert client.created[0][1]["Category"]["select"]["name"] == "Personal"


async def test_an_expired_preview_adds_nothing(monkeypatch, tmp_path):
    bot, client, ledger, message = await preview(
        monkeypatch, tmp_path, Parsed("add_task", title="우유 사기")
    )
    bot.nl.pending.data[str(message.id)]["expires"] = clock.time() - 1
    tap = Interaction("add", message.id)
    await bot.on_interaction(tap)
    assert client.created == []
    assert "Expired" in tap.response.edits[0]["content"]
    assert outcomes(ledger) == {"expired": 1}


async def test_a_preview_outlives_a_restart(monkeypatch, tmp_path):
    _, client, _, message = await preview(
        monkeypatch, tmp_path, Parsed("add_task", title="우유 사기")
    )
    restarted, client2, _ = make_bot(monkeypatch, tmp_path)
    await restarted.on_interaction(Interaction("add", message.id))
    assert len(client2.created) == 1


async def test_a_past_date_is_asked_about(monkeypatch, tmp_path):
    _, client, ledger, message = await preview(
        monkeypatch, tmp_path,
        Parsed("add_task", title="치과", date_text="지난 화요일", date="2026-12-15"),
    )
    text, view = message.replies[0]
    assert view is None and "passed" in text
    assert outcomes(ledger) == {"unclear": 1}


async def test_buttons_that_are_not_ours_are_left_alone(monkeypatch, tmp_path):
    bot, _, _ = make_bot(monkeypatch, tmp_path)
    tap = Interaction("add", 1)
    tap.data["custom_id"] = "something-else"
    assert await bot.nl.on_component(tap) is False


@pytest.mark.parametrize("value", ["nl:add:x", "nl:add", "other:add:1"])
def test_custom_ids_are_read_strictly(value):
    assert discord_nl.read_custom_id(value) is None


def test_no_natural_language_without_a_key(tmp_path):
    client = FakeNotionClient()
    config = Config()
    bot = AlliegentBot(
        config=config,
        agenda=AgendaService(client, config, "agenda-db"),
        projects=None,
        secrets=Secrets(discord_channel_id=1),
    )
    assert bot.nl is None
