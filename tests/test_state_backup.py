from __future__ import annotations

import json
import stat
from datetime import date, timedelta

import pytest

from alliegent.agenda import AgendaService
from alliegent.config import Config, Secrets
from alliegent.jobs import Jobs
from alliegent.mood import BackupSkipped, MoodStore, new_backup_key
from alliegent.state_backup import (
    backup_state,
    rehearse,
    restore_state,
    state_files,
)

from .conftest import FakeNotionClient

DAY = date(2026, 12, 13)


@pytest.fixture
def files(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    cal = data / "calendar_imported.json"
    cal.write_text(json.dumps(["a", "b", "c"]))
    threads = data / "ask_threads.json"
    threads.write_text(json.dumps({"11": [["q", "a"]]}))
    return {"calendar_imported.json": cal, "ask_threads.json": threads}


def test_round_trip_rotation_and_permissions(files, tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    key = new_backup_key()
    for back in range(3, -1, -1):
        written = backup_state(files, disk, key, DAY - timedelta(weeks=back), keep=2)
    assert sorted(p.name for p in disk.iterdir()) == [
        "state-2026-12-06.json.enc",
        "state-2026-12-13.json.enc",
    ]
    assert stat.S_IMODE(written.stat().st_mode) == 0o600
    assert b"calendar" not in written.read_bytes()
    out = tmp_path / "restored"
    restored = restore_state(written, key, out)
    assert {p.name for p in restored} == set(files)
    for path in restored:
        assert path.read_text() == files[path.name].read_text()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_missing_files_are_left_out_and_nothing_is_written_for_none(files, tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    key = new_backup_key()
    files["ask_threads.json"].unlink()
    written = backup_state(files, disk, key, DAY, keep=8)
    assert [p.name for p in restore_state(written, key, tmp_path / "r")] == [
        "calendar_imported.json"
    ]
    files["calendar_imported.json"].unlink()
    assert backup_state(files, disk, key, DAY + timedelta(weeks=1), keep=8) is None


def test_never_creates_a_missing_disk(files, tmp_path):
    with pytest.raises(BackupSkipped):
        backup_state(files, tmp_path / "Volumes" / "Gone", new_backup_key(), DAY, keep=8)
    assert not (tmp_path / "Volumes").exists()


def test_restore_never_overwrites(files, tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    key = new_backup_key()
    written = backup_state(files, disk, key, DAY, keep=8)
    with pytest.raises(FileExistsError):
        restore_state(written, key, files["ask_threads.json"].parent)


def test_state_files_follow_the_config(tmp_path):
    config = Config()
    config.calendar_import.imported_path = str(tmp_path / "cal.json")
    paths = state_files(config)
    assert paths["calendar_imported.json"] == tmp_path / "cal.json"
    assert paths["ask_threads.json"].name == "ask_threads.json"
    assert paths["ask_threads.json"].is_absolute()


def test_rehearsal_reads_both_backups(files, tmp_path):
    from alliegent.mood import backup

    disk = tmp_path / "disk"
    disk.mkdir()
    key = new_backup_key()
    store = MoodStore(tmp_path / "mood.db")
    store.upsert(DAY, 4, "kept")
    backup(store, disk, key, DAY, keep=8)
    backup_state(files, disk, key, DAY, keep=8)
    result = rehearse(disk, key)
    assert result.ok
    assert "1 check-ins, last 2026-12-13" in result.lines[0]
    assert "calendar_imported.json (3 entries)" in result.lines[1]
    assert "ask_threads.json (1 entries)" in result.lines[1]
    assert list(disk.iterdir()) and not (disk / "mood.db").exists()


def test_rehearsal_fails_on_a_wrong_key_or_empty_folder(files, tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    assert not rehearse(disk, new_backup_key()).ok
    backup_state(files, disk, new_backup_key(), DAY, keep=8)
    result = rehearse(disk, new_backup_key())
    assert not result.ok and "could not be read" in result.lines[1]


async def test_weekly_job_writes_both(files, tmp_path):
    sent = []

    async def notify(message, kind):
        sent.append((message, kind))

    disk = tmp_path / "disk"
    disk.mkdir()
    config = Config()
    config.mood.backup_dir = str(disk)
    config.calendar_import.imported_path = str(files["calendar_imported.json"])
    store = MoodStore(tmp_path / "mood.db")
    jobs = Jobs(
        AgendaService(FakeNotionClient(), config, "agenda-db"),
        None,
        config,
        notify,
        clock=lambda: DAY,
        mood=store,
    )
    jobs._secrets = Secrets(mood_backup_key=new_backup_key())
    await jobs.run_mood_backup()
    assert sent == []
    names = sorted(p.name for p in disk.iterdir())
    assert names == ["mood-2026-12-13.db.enc", "state-2026-12-13.json.enc"]
