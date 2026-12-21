"""Reading a line into an intent, and the checks a write is gated on."""

from __future__ import annotations

import json
from datetime import date, time
from types import SimpleNamespace

import pytest

from alliegent import nl_input
from alliegent.nl_input import Clarify, Draft, Parsed, ParseError, Vocabulary

TODAY = date(2026, 12, 21)  # a Monday
VOCAB = Vocabulary(
    categories=("Work", "Personal", "Admin"),
    priorities=("Low", "Medium", "High"),
    projects=("alliegent",),
)
PROJECTS = {"alliegent": "proj-1"}


def answer(**fields) -> str:
    base = dict.fromkeys(
        ("title", "date_text", "date", "time", "category", "priority", "project", "range")
    )
    base.update(fields)
    return json.dumps(base)


# -- schema --------------------------------------------------------------------


def test_schema_offers_only_the_databases_values():
    schema = nl_input.build_schema(VOCAB)
    category = schema["properties"]["category"]["anyOf"][0]
    assert category["enum"] == ["Work", "Personal", "Admin"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])


def test_a_missing_column_leaves_only_null():
    schema = nl_input.build_schema(Vocabulary())
    assert schema["properties"]["category"] == {"type": "null"}


def test_an_answer_outside_the_vocabulary_is_refused_not_repaired():
    with pytest.raises(ParseError):
        nl_input.from_json(answer(intent="add_task", title="x", category="Health"), VOCAB)


@pytest.mark.parametrize("body", ["not json", "[]", answer(intent="delete_all")])
def test_off_schema_answers_are_refused(body):
    with pytest.raises(ParseError):
        nl_input.from_json(body, VOCAB)


# -- the call ------------------------------------------------------------------


class FakeClient:
    def __init__(self, text="", stop="end_turn", error=None):
        self.messages = self
        self.text, self.stop, self.error = text, stop, error
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return SimpleNamespace(
            stop_reason=self.stop, content=[SimpleNamespace(type="text", text=self.text)]
        )


async def test_parse_asks_for_structured_output_with_todays_date():
    client = FakeClient(answer(intent="add_task", title="치과 예약", date_text="내일"))
    parsed = await nl_input.parse(client, "m", "내일 치과 예약 추가해줘", TODAY, VOCAB)
    assert parsed.intent == "add_task" and parsed.title == "치과 예약"
    fmt = client.kwargs["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    prompt = client.kwargs["messages"][0]["content"]
    assert "2026-12-21 (Monday)" in prompt and "내일 치과 예약 추가해줘" in prompt
    # The system prompt carries no date, so it is the same on every call.
    assert "2026" not in client.kwargs["system"]


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
async def test_a_refused_or_cut_off_answer_is_a_parse_error(stop):
    with pytest.raises(ParseError):
        await nl_input.parse(FakeClient(answer(intent="other"), stop=stop), "m", "x", TODAY, VOCAB)


async def test_an_api_failure_is_a_parse_error():
    with pytest.raises(ParseError):
        await nl_input.parse(FakeClient(error=TimeoutError()), "m", "x", TODAY, VOCAB)


# -- dates ---------------------------------------------------------------------


def test_words_add_already_knows_are_worked_out_by_add_not_the_model():
    # The model got it wrong; 내일 is still tomorrow.
    parsed = Parsed("add_task", title="x", date_text="내일", date="2026-12-30")
    assert nl_input.resolve_day(parsed, TODAY) == (date(2026, 12, 22), "")


def test_other_phrasings_take_the_models_date():
    parsed = Parsed("add_task", title="x", date_text="다음 주 금요일", date="2027-01-01")
    assert nl_input.resolve_day(parsed, TODAY) == (date(2027, 1, 1), "")


def test_a_vague_day_is_left_blank_and_remembered():
    parsed = Parsed("add_task", title="x", date_text="주말쯤", date=None)
    assert nl_input.resolve_day(parsed, TODAY) == (None, "주말쯤")


def test_no_day_at_all_is_blank():
    assert nl_input.resolve_day(Parsed("add_task", title="우유"), TODAY) == (None, "")


def test_a_past_day_is_asked_about_not_written():
    parsed = Parsed("add_task", title="x", date_text="지난 화요일", date="2026-12-15")
    with pytest.raises(Clarify, match="passed"):
        nl_input.resolve_day(parsed, TODAY)


def test_a_malformed_date_is_refused():
    with pytest.raises(ParseError):
        nl_input.resolve_day(Parsed("add_task", title="x", date="12/22"), TODAY)


# -- check_add -----------------------------------------------------------------


def test_a_full_add_becomes_a_draft():
    parsed = Parsed(
        "add_task", title="치과 예약", date_text="내일", time="15:00",
        category="Personal", priority="High", project="alliegent",
    )
    draft = nl_input.check_add(parsed, TODAY, VOCAB, PROJECTS)
    assert draft == Draft(
        title="치과 예약", day=date(2026, 12, 22), at=time(15), category="Personal",
        priority="High", project_id="proj-1", project_title="alliegent",
    )


def test_an_untitled_add_is_asked_about():
    with pytest.raises(Clarify):
        nl_input.check_add(Parsed("add_task", title="  "), TODAY, VOCAB, PROJECTS)


def test_a_time_with_no_day_is_asked_about():
    with pytest.raises(Clarify, match="Which day"):
        nl_input.check_add(Parsed("add_task", title="치과", time="15:00"), TODAY, VOCAB, PROJECTS)


def test_a_time_typed_into_the_title_counts_as_add_does():
    parsed = Parsed("add_task", title="Cafe shift 11AM", date_text="today")
    draft = nl_input.check_add(
        parsed, TODAY, VOCAB, PROJECTS, time_in_title=lambda t: time(11)
    )
    assert draft.at == time(11)


@pytest.mark.parametrize("bad", ["25:00", "3pm"])
def test_a_bad_time_is_refused(bad):
    with pytest.raises(ParseError):
        nl_input.check_add(
            Parsed("add_task", title="x", date_text="today", time=bad), TODAY, VOCAB, PROJECTS
        )


def test_a_project_that_is_not_open_is_refused():
    parsed = Parsed("add_task", title="x", project="alliegent")
    with pytest.raises(ParseError):
        nl_input.check_add(parsed, TODAY, VOCAB, {})


# -- preview -------------------------------------------------------------------


def test_preview_line():
    draft = Draft(title="치과 예약", day=date(2026, 12, 22), at=time(15), category="Personal")
    assert nl_input.preview(draft) == (
        "📌 **치과 예약** — Tue 12/22 15:00 · Category: Personal · Project: none"
    )


def test_preview_marks_guesses_and_vague_days():
    draft = Draft(title="대청소", day=None, at=None, category="Personal",
                  category_guessed=True, date_note="주말쯤")
    line = nl_input.preview(draft)
    assert "no date (you said \u201c주말쯤\u201d)" in line
    assert "Personal (guessed)" in line


def test_a_draft_survives_the_pending_file():
    draft = Draft(title="x", day=date(2026, 12, 22), at=time(9, 30), category="Work",
                  priority="Low", project_id="p", project_title="P", date_note="")
    assert Draft.from_json(json.loads(json.dumps(draft.to_json()))) == draft


def test_the_regression_cases_are_well_formed():
    """`cli nleval` runs these against the model; here only their shape is
    checked, so a typo in the file fails in CI rather than at eval time."""
    import tomllib
    from pathlib import Path

    cases = tomllib.loads((Path(__file__).parent / "nl_cases.toml").read_text())
    date.fromisoformat(cases["today"])
    allowed = {"text", "intent", "day", "time", "category", "priority", "project", "range"}
    for case in cases["case"]:
        assert set(case) <= allowed, case
        assert case["intent"] in nl_input.INTENTS
        if case.get("range"):
            assert case["range"] in nl_input.RANGES
        if case.get("category", "-") != "-":
            assert case["category"] in cases["categories"]
