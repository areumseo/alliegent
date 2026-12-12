"""The small local state files, backed up beside mood.db.

`data/calendar_imported.json` (every calendar key ever copied, so a row deleted
in Notion is not brought back) and `data/ask_threads.json` (which bot messages
are /ask answers) live only on the Mac mini. Losing them is not fatal -- deleted
rows come back once, follow-ups start afresh -- but it is avoidable, so they
ride along with the weekly encrypted mood backup: same folder, same key, same
rotation, one sealed bundle per week.

    python -m alliegent.state_backup restore BACKUP OUTDIR
    python -m alliegent.state_backup check FOLDER

`check` is the restore rehearsal: it decrypts the newest mood and state
backups in memory and says what is in them, writing nothing.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .mood import BACKUP_PREFIX as MOOD_PREFIX
from .mood import BACKUP_SUFFIX as MOOD_SUFFIX
from .mood import BackupSkipped

STATE_PREFIX = "state-"
STATE_SUFFIX = ".json.enc"


def state_files(config) -> dict[str, Path]:
    """The files to keep, by the name they are restored under."""
    from .ask import THREADS_PATH
    from .config import REPO_ROOT

    threads = Path(THREADS_PATH)
    return {
        "calendar_imported.json": config.calendar_import.resolved_path,
        "ask_threads.json": threads if threads.is_absolute() else REPO_ROOT / threads,
    }


def backup_state(
    files: dict[str, Path], folder: Path, key: str, day: date, *, keep: int
) -> Path | None:
    """Seal the files that exist into one encrypted bundle in `folder`.

    Returns None when there is nothing to keep yet (a fresh install). Like the
    mood backup, the folder must already exist and is never created.
    """
    from cryptography.fernet import Fernet

    if not folder.is_dir():
        raise BackupSkipped(f"{folder} is not there")
    bundle = {name: path.read_text() for name, path in files.items() if path.is_file()}
    if not bundle:
        return None
    target = folder / f"{STATE_PREFIX}{day.isoformat()}{STATE_SUFFIX}"
    sealed = Fernet(key.encode()).encrypt(json.dumps(bundle).encode())
    partial = target.with_suffix(".partial")
    fd = os.open(partial, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(sealed)
    partial.replace(target)
    for old in sorted(folder.glob(f"{STATE_PREFIX}*{STATE_SUFFIX}"))[:-keep]:
        old.unlink()
    return target


def _open(source: Path, key: str) -> dict[str, str]:
    from cryptography.fernet import Fernet

    return json.loads(Fernet(key.encode()).decrypt(source.read_bytes()))


def restore_state(source: Path, key: str, out_dir: Path) -> list[Path]:
    """Decrypt a bundle into `out_dir`, owner-only, never overwriting.

    Restore into a new folder and copy the files into data/ by hand while
    the bot is stopped: the bot keeps both files in memory and would write
    its own copy back over a restored one.
    """
    bundle = _open(source, key)
    targets = [out_dir / name for name in bundle]
    clashes = [str(t) for t in targets if t.exists()]
    if clashes:
        raise FileExistsError(f"{', '.join(clashes)} exists; restore into a new folder")
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for target, text in zip(targets, bundle.values(), strict=True):
        fd = os.open(target, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
    return targets


@dataclass
class Rehearsal:
    lines: list[str]
    ok: bool


def _newest(folder: Path, prefix: str, suffix: str) -> Path | None:
    found = sorted(folder.glob(f"{prefix}*{suffix}"))
    return found[-1] if found else None


def rehearse(folder: Path, key: str) -> Rehearsal:
    """Decrypt the newest backups in memory and describe them."""
    lines: list[str] = []
    ok = True
    mood_file = _newest(folder, MOOD_PREFIX, MOOD_SUFFIX)
    if mood_file is None:
        lines.append("mood: no backup found")
        ok = False
    else:
        from cryptography.fernet import Fernet

        try:
            data = Fernet(key.encode()).decrypt(mood_file.read_bytes())
            with tempfile.TemporaryDirectory() as tmp:
                db = Path(tmp) / "mood.db"
                db.write_bytes(data)
                with closing(sqlite3.connect(db)) as conn:
                    rows, last = conn.execute("SELECT COUNT(*), MAX(date) FROM checkin").fetchone()
            lines.append(f"mood: {mood_file.name} — {rows} check-ins, last {last}")
        except Exception as exc:  # noqa: BLE001 -- reported, not raised
            lines.append(f"mood: {mood_file.name} could not be read ({type(exc).__name__})")
            ok = False
    state_file = _newest(folder, STATE_PREFIX, STATE_SUFFIX)
    if state_file is None:
        lines.append("state: no backup found")
        ok = False
    else:
        try:
            bundle = _open(state_file, key)
            parts = []
            for name, text in bundle.items():
                parts.append(f"{name} ({len(json.loads(text))} entries)")
            lines.append(f"state: {state_file.name} — {', '.join(parts) or 'empty'}")
        except Exception as exc:  # noqa: BLE001 -- reported, not raised
            lines.append(f"state: {state_file.name} could not be read ({type(exc).__name__})")
            ok = False
    return Rehearsal(lines, ok)


def _main() -> None:
    import argparse

    from .config import get_secrets

    parser = argparse.ArgumentParser(prog="python -m alliegent.state_backup")
    commands = parser.add_subparsers(dest="command", required=True)
    restoring = commands.add_parser("restore", help="decrypt a state backup into a folder")
    restoring.add_argument("backup", type=Path)
    restoring.add_argument("out_dir", type=Path)
    checking = commands.add_parser("check", help="rehearse a restore, writing nothing")
    checking.add_argument("folder", type=Path)
    args = parser.parse_args()
    key = get_secrets().mood_backup_key
    if not key:
        raise SystemExit("MOOD_BACKUP_KEY is not set.")
    if args.command == "restore":
        for path in restore_state(args.backup, key, args.out_dir):
            print(f"Restored {path}")
        return
    result = rehearse(args.folder.expanduser(), key)
    print("\n".join(result.lines))
    raise SystemExit(0 if result.ok else 1)


if __name__ == "__main__":
    _main()
