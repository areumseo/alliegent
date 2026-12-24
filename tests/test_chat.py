from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from alliegent.agenda import AgendaService
from alliegent.chat import TOOLS, ChatAgent, strip_mentions
from alliegent.config import Config

from .conftest import FakeNotionClient, make_page

DS = "ds_agenda-db"
TODAY = date(2026, 8, 9)


SCHEMA = {
    "Name": {"type": "title"},
    "Date": {"type": "date"},
    "Status": {
        "type": "status",
        "status": {
            "options": [
                {"id": "o1", "name": "Not started"},
                {"id": "o2", "name": "In progress"},
                {"id": "o5", "name": "On hold"},
                {"id": "o3", "name": "Canceled"},
                {"id": "o4", "name": "Done"},
            ],
            "groups": [
                {"id": "g1", "name": "To-do", "option_ids": ["o1"]},
                {"id": "g2", "name": "In progress", "option_ids": ["o2", "o5"]},
                {"id": "g3", "name": "Complete", "option_ids": ["o3", "o4"]},
            ],
        },
    },
    "Category": {
        "type": "select",
        "select": {"options": [{"name": "Work"}, {"name": "Personal"}]},
    },
    "Priority": {
        "type": "select",
        "select": {"options": [{"name": "Low"}, {"name": "Medium"}, {"name": "High"}]},
    },
}


def build(pages=None, projects=None):
    client = FakeNotionClient({DS: pages or []}, schema=SCHEMA)
    config = Config()
    config.agenda.props.project = "Project DB"
    agent = ChatAgent(
        "sk-test", AgendaService(client, config, "agenda-db"), config, projects=projects
    )
    agent._today = lambda: TODAY  # pinned so tests don't drift with the calendar
    return agent, client


# -- mention stripping -----------------------------------------------------


def test_mention_is_removed_so_the_model_sees_the_request():
    assert strip_mentions("<@123> 내일 뭐 있지?", 123) == "내일 뭐 있지?"


def test_nickname_mention_form_is_removed_too():
    assert strip_mentions("<@!123> hello", 123) == "hello"


def test_a_bare_mention_leaves_nothing_to_answer():
    assert strip_mentions("<@123>", 123) == ""


def test_other_peoples_mentions_survive():
    assert strip_mentions("<@123> ask <@456> about it", 123) == "ask <@456> about it"


# -- tools -----------------------------------------------------------------


async def test_list_agenda_reports_status_per_item():
    agent, _ = build(
        [
            make_page("p1", "보고서", day="2026-08-09", status="Done"),
            make_page("p2", "회의 준비", day="2026-08-09", status="Not started"),
        ]
    )
    out = await agent._run_tool("list_agenda", {"day": "2026-08-09"})
    assert "보고서 [done]" in out
    assert "회의 준비 [not done]" in out


async def test_list_agenda_says_so_when_the_day_is_empty():
    agent, _ = build()
    assert "No items" in await agent._run_tool("list_agenda", {"day": "2026-08-09"})


async def test_add_item_writes_and_confirms():
    agent, client = build()
    out = await agent._run_tool("add_item", {"title": "장보기", "day": "2026-08-10"})
    assert client.created
    assert "장보기" in out and "2026-08-10" in out


# -- add_item's optional fields ------------------------------------------------


class Projects:
    """Stands in for ProjectService.find."""

    async def find(self, name):
        if name.casefold() == "alliegent":
            return SimpleNamespace(id="proj-1", title="alliegent")
        raise ValueError(f"No open project called {name!r}. Open projects: alliegent.")


def written(client):
    return client.created[-1][1]


async def test_add_item_takes_time_category_priority_and_project():
    agent, client = build(projects=Projects())
    out = await agent._run_tool(
        "add_item",
        {"title": "치과 예약", "day": "2026-08-10", "time": "15:00",
         "category": "personal", "priority": "high", "project": "Alliegent"},
    )
    props = written(client)
    assert props["Date"]["date"]["start"].startswith("2026-08-10T15:00")
    assert props["Category"]["select"]["name"] == "Personal"
    assert props["Priority"]["select"]["name"] == "High"
    assert props["Project DB"]["relation"] == [{"id": "proj-1"}]
    assert "at 15:00" in out and "Tell the person" not in out


async def test_a_category_not_in_the_database_is_left_empty_and_reported():
    agent, client = build(
        [make_page("h", "치과 예약", day="2026-08-01", category="Work")]
    )
    out = await agent._run_tool(
        "add_item", {"title": "치과 예약", "day": "2026-08-10", "category": "Health"}
    )
    # Not created as a new option, and not replaced by the history guess either.
    assert "Category" not in written(client)
    assert "'Health' is not in the database" in out and "Work, Personal" in out


async def test_an_unknown_priority_or_project_is_left_empty_and_reported():
    agent, client = build(projects=Projects())
    out = await agent._run_tool(
        "add_item",
        {"title": "x", "day": "2026-08-10", "priority": "Urgent", "project": "Nope"},
    )
    assert "Priority" not in written(client) and "Project DB" not in written(client)
    assert "'Urgent'" in out and "Nope" in out


async def test_a_project_without_a_projects_database_is_reported():
    agent, client = build()
    out = await agent._run_tool("add_item", {"title": "x", "day": "2026-08-10", "project": "a"})
    assert client.created and "no projects database" in out


async def test_without_a_category_it_is_still_inferred():
    agent, client = build([make_page("h", "Cafe shift", day="2026-08-01", category="Work")])
    await agent._run_tool("add_item", {"title": "Cafe shift", "day": "2026-08-10"})
    assert written(client)["Category"]["select"]["name"] == "Work"


async def test_a_time_in_the_title_counts_as_on_add():
    agent, client = build()
    await agent._run_tool("add_item", {"title": "Cafe shift 11AM", "day": "2026-08-10"})
    assert written(client)["Date"]["date"]["start"].startswith("2026-08-10T11:00")


async def test_a_bad_time_adds_nothing():
    agent, client = build()
    out = await agent._run_tool(
        "add_item", {"title": "x", "day": "2026-08-10", "time": "3pm-ish"}
    )
    assert client.created == [] and "Not added" in out


async def test_a_past_day_adds_nothing():
    agent, client = build()
    out = await agent._run_tool("add_item", {"title": "x", "day": "2026-08-08"})
    assert client.created == [] and "already passed" in out


async def test_today_is_not_the_past():
    agent, client = build()
    await agent._run_tool("add_item", {"title": "x", "day": "2026-08-09"})
    assert client.created


def test_add_item_keeps_only_title_and_day_required():
    tool = next(t for t in TOOLS if t["name"] == "add_item")
    assert tool["input_schema"]["required"] == ["title", "day"]
    assert {"time", "category", "priority", "project"} <= set(tool["input_schema"]["properties"])


# -- set_status --------------------------------------------------------------


async def test_set_status_puts_an_item_in_progress():
    agent, client = build([make_page("p1", "Hyun", day="2026-08-09")])
    out = await agent._run_tool(
        "set_status", {"title": "Hyun", "day": "2026-08-09", "status": "진행 중"}
    )
    assert client.updated == [("p1", {"Status": {"status": {"name": "In progress"}}})]
    assert "In progress" in out


async def test_set_status_takes_any_status_the_database_has():
    agent, client = build([make_page("p1", "Hyun", day="2026-08-09")])
    await agent._run_tool(
        "set_status", {"title": "Hyun", "day": "2026-08-09", "status": "on hold"}
    )
    assert client.updated[0][1]["Status"]["status"]["name"] == "On hold"


async def test_an_unknown_status_changes_nothing_and_lists_the_options():
    agent, client = build([make_page("p1", "Hyun", day="2026-08-09")])
    out = await agent._run_tool(
        "set_status", {"title": "Hyun", "day": "2026-08-09", "status": "blocked"}
    )
    assert client.updated == []
    assert "Not changed" in out and "On hold" in out


async def test_setting_the_status_it_already_has_is_not_a_write():
    agent, client = build([make_page("p1", "Hyun", day="2026-08-09", status="In progress")])
    out = await agent._run_tool(
        "set_status", {"title": "Hyun", "day": "2026-08-09", "status": "in progress"}
    )
    assert client.updated == [] and "already" in out


async def test_set_status_needs_the_exact_title():
    agent, client = build([make_page("p1", "Hyun", day="2026-08-09")])
    out = await agent._run_tool(
        "set_status", {"title": "현", "day": "2026-08-09", "status": "in progress"}
    )
    assert client.updated == [] and "'Hyun'" in out


async def test_complete_item_marks_the_matching_row():
    agent, client = build([make_page("p1", "Diary", day="2026-08-09", status="Not started")])
    out = await agent._run_tool(
        "complete_item", {"title": "Diary", "day": "2026-08-09"}
    )
    assert client.updated
    assert "Diary" in out


async def test_complete_item_lists_candidates_when_the_title_is_wrong():
    """The model should be able to recover, so the miss explains itself."""
    agent, client = build([make_page("p1", "Diary", day="2026-08-09")])
    out = await agent._run_tool(
        "complete_item", {"title": "다이어리", "day": "2026-08-09"}
    )
    assert client.updated == []
    assert "'Diary'" in out


async def test_completing_something_already_done_is_not_an_error():
    agent, client = build([make_page("p1", "Diary", day="2026-08-09", status="Done")])
    out = await agent._run_tool("complete_item", {"title": "Diary", "day": "2026-08-09"})
    assert client.updated == []
    assert "already done" in out


async def test_a_bad_date_comes_back_as_text_not_an_exception():
    """Tool failures are returned to Claude so it can ask, rather than
    crashing the whole reply."""
    agent, _ = build()
    out = await agent._run_tool("list_agenda", {"day": "tomorrow"})
    assert "failed" in out.lower()


async def test_unknown_tool_is_reported_rather_than_raising():
    agent, _ = build()
    assert "Unknown tool" in await agent._run_tool("delete_everything", {})


# -- tool definitions ------------------------------------------------------


async def test_every_declared_tool_is_implemented():
    """A declared tool with no branch comes back as "Unknown tool" at runtime,
    which the model can do nothing useful with."""
    agent, _ = build()
    for tool in TOOLS:
        out = await agent._run_tool(tool["name"], {})
        assert "Unknown tool" not in out, tool["name"]


def test_tools_declare_their_required_arguments():
    by_name = {t["name"]: t for t in TOOLS}
    for name in ("add_item", "complete_item", "delete_item"):
        assert by_name[name]["input_schema"]["required"] == ["title", "day"]


def test_nothing_can_change_a_date():
    """Rescheduling exists on the service but is deliberately not exposed:
    silently moving an item is hard to notice and hard to undo, unlike a
    trashed row that Notion keeps."""
    assert not any("resched" in t["name"] or "move" in t["name"] for t in TOOLS)


# -- delete ----------------------------------------------------------------


async def test_delete_trashes_the_matching_row():
    agent, client = build([make_page("p1", "장보기", day="2026-08-09")])
    out = await agent._run_tool("delete_item", {"title": "장보기", "day": "2026-08-09"})
    assert client.trashed == ["p1"]
    assert "trash" in out.lower()


async def test_delete_leaves_the_row_alone_when_the_title_is_wrong():
    agent, client = build([make_page("p1", "장보기", day="2026-08-09")])
    await agent._run_tool("delete_item", {"title": "쇼핑", "day": "2026-08-09"})
    assert client.trashed == []


async def test_delete_and_complete_are_not_interchangeable():
    """Same matching logic, different outcomes — a mix-up would either lose a
    row or fail to record work as done."""
    agent, client = build([make_page("p1", "Diary", day="2026-08-09")])
    await agent._run_tool("complete_item", {"title": "Diary", "day": "2026-08-09"})
    assert client.updated and client.trashed == []
