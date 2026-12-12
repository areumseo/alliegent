"""Listing calendar-copied rows whose event is gone, and acting on the list.
Titles and calendars are invented."""

from __future__ import annotations

from datetime import date, time

from alliegent import calendar_cleanup as cc

from .test_calendar_import import TODAY, Agenda, ev, item
from .test_calendar_import import jobs as make_jobs
from .test_status_groups import service as status_service


def test_a_row_whose_event_is_gone_is_a_candidate():
    rows = [
        item("Pottery", TODAY, key="Pottery-uid/2026-11-28", at=time(19)),
        item("Shift", TODAY, key="Shift-uid/2026-11-28", at=time(9)),
    ]
    got = cc.find_stale(rows, [ev("Shift", TODAY, at=time(9))])
    assert [c.title for c in got] == ["Pottery"]


def test_closed_rows_and_rows_not_from_the_calendar_are_left_out():
    done = item("Done one", TODAY, key="x/2026-11-28")
    done = done.__class__(**{**done.__dict__, "done": True})
    rows = [
        item("Rebooked old", TODAY, key="old/2026-11-28", canceled=True),
        done,
        item("Typed by hand", TODAY),
    ]
    assert cc.find_stale(rows, [ev("Other", TODAY)]) == []


def test_no_events_at_all_suggests_nothing():
    """An empty calendar is far likelier a failed read than the truth."""
    rows = [item("Pottery", TODAY, key="Pottery-uid/2026-11-28")]
    assert cc.find_stale(rows, []) == []


def test_a_moved_event_leaves_its_old_day_as_a_candidate():
    rows = [item("Dentist", date(2026, 11, 30), key="dentist/2026-11-30")]
    events = [ev("Dentist", date(2026, 12, 3), uid="dentist")]
    [c] = cc.find_stale(rows, events)
    assert c.day == date(2026, 11, 30)


def test_candidates_are_ordered_by_day_then_time():
    rows = [
        item("B", date(2026, 11, 30), key="b/1", at=time(9)),
        item("A", TODAY, key="a/1", at=time(20)),
        item("C", TODAY, key="c/1", at=time(8)),
    ]
    got = cc.find_stale(rows, [ev("Other", TODAY)])
    assert [c.title for c in got] == ["C", "A", "B"]


def test_the_message_is_numbered_and_silent_when_empty():
    assert cc.cleanup_message([]) is None
    text = cc.cleanup_message([
        cc.Candidate("p1", "Pottery", TODAY, time(19), "k1"),
        cc.Candidate("p2", "Trip", TODAY, None, "k2"),
    ])
    assert "1. Pottery" in text and "2. Trip" in text
    assert "/cleanup" in text


def test_the_saved_list_round_trips(tmp_path):
    path = tmp_path / "cleanup.json"
    assert cc.load_candidates(path) is None
    cands = [cc.Candidate("p1", "도자기", TODAY, time(19, 30), "k1"),
             cc.Candidate("p2", "Trip", TODAY, None, "k2")]
    cc.save_candidates(path, cands, TODAY)
    assert cc.load_candidates(path) == cands


class CleanupAgenda(Agenda):
    def __init__(self, *, canceled_status="Canceled", fail=()):
        super().__init__(fail=fail)
        self._canceled = canceled_status
        self.canceled = []
        self.trashed = []

    async def canceled_status(self):
        return self._canceled

    async def set_canceled(self, page_id):
        if page_id in self.fail:
            raise RuntimeError("Notion said no")
        self.canceled.append(page_id)

    async def trash(self, page_id):
        self.trashed.append(page_id)


def saved(tmp_path):
    path = tmp_path / "cleanup.json"
    cc.save_candidates(path, [
        cc.Candidate("p1", "Pottery", TODAY, time(19), "k1"),
        cc.Candidate("p2", "Trip", TODAY, None, "k2"),
        cc.Candidate("p3", "Swim", TODAY, time(7), "k3"),
    ], TODAY)
    return path


async def test_cancel_marks_the_chosen_rows_and_keeps_the_numbers(tmp_path):
    path = saved(tmp_path)
    agenda = CleanupAgenda()
    reply = await cc.apply(agenda, path, [1], "cancel")
    assert agenda.canceled == ["p1"] and "Pottery" in reply
    # The list is not renumbered by acting on it: 3 is still Swim.
    await cc.apply(agenda, path, [3], "cancel")
    assert agenda.canceled == ["p1", "p3"]


async def test_delete_moves_to_trash(tmp_path):
    agenda = CleanupAgenda()
    reply = await cc.apply(agenda, saved(tmp_path), [2, 3], "delete")
    assert agenda.trashed == ["p2", "p3"] and agenda.canceled == []
    assert "trash" in reply


async def test_out_of_range_and_no_list_change_nothing(tmp_path):
    agenda = CleanupAgenda()
    assert "Out of range" in await cc.apply(agenda, saved(tmp_path), [1, 9], "cancel")
    assert "Run `/cleanup`" in await cc.apply(agenda, tmp_path / "none.json", [1], "cancel")
    assert agenda.canceled == [] and agenda.trashed == []


async def test_without_a_canceled_status_cancel_points_to_delete(tmp_path):
    agenda = CleanupAgenda(canceled_status=None)
    reply = await cc.apply(agenda, saved(tmp_path), [1], "cancel")
    assert "delete" in reply and agenda.canceled == []


async def test_one_refused_row_does_not_stop_the_rest(tmp_path):
    agenda = CleanupAgenda(fail={"p1"})
    reply = await cc.apply(agenda, saved(tmp_path), [1, 2], "cancel")
    assert agenda.canceled == ["p2"]
    assert "Could not change" in reply and "Pottery" in reply


# -- the agenda's Canceled status -----------------------------------------------------


async def test_the_canceled_status_is_the_closed_one_that_is_not_done():
    client, svc = status_service()
    assert await svc.canceled_status() == "Cancelled"
    await svc.set_canceled("p1")
    assert client.updated == [("p1", {"Status": {"status": {"name": "Cancelled"}}})]


# -- the job -------------------------------------------------------------------------


async def test_the_job_reads_the_last_week_too_and_saves_the_list(tmp_path):
    seen = {}

    async def source(first, days, tz):
        seen["span"] = (first, days)
        return [ev("Shift", TODAY, at=time(9))]

    job, agenda = make_jobs(source, tmp_path=tmp_path)
    job.config.calendar_import.cleanup_path = str(tmp_path / "cleanup.json")
    agenda.existing = [
        item("Old class", date(2026, 11, 25), key="old/2026-11-25"),
        item("Shift", TODAY, key="Shift-uid/2026-11-28", at=time(9)),
    ]
    message = await job.calendar_cleanup()
    assert seen["span"] == (date(2026, 11, 21), 21)
    assert "1. Old class" in message
    [c] = cc.load_candidates(tmp_path / "cleanup.json")
    assert c.id == "Old class"


async def test_without_a_calendar_the_job_does_nothing():
    job, _ = make_jobs(None)
    assert await job.calendar_cleanup() is None
