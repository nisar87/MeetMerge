"""Backup (ST-8). OWNER: B.

Two copies, both made without stopping the app:

* `daily_copy`: the database (transcripts, summaries, notes) as <home>/backups/meetings-<date>.db, the last 14 days.
  It helps against a damaged database or a mistake, not against a broken disk.
* `run_backup`: everything, sound included, in a folder the user chose, usually on another disk. The backup has the layout
  of a data folder, so "Change..." in Settings, Storage can open it. Only new and changed files are copied. Nothing is
  deleted there: a meeting that was deleted in the app stays in the backup.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import uuid
from datetime import date
from pathlib import Path
from typing import Callable, Collection

from ..contracts.paths import FINAL_SUFFIX, JOURNAL_SUFFIX, AppPaths
from ..contracts.storage import Repository
from .datafolder import _copy_verified, _is_inside

log = logging.getLogger(__name__)

FOLDER_NAME = "MeetMerge backup"
KEEP_DAYS = 14
ID_KEY = "backup_id"
_SPARE = 50 * 1024 * 1024
_DAILY = re.compile(r"^meetings-\d{4}-\d{2}-\d{2}\.db$")
_RESTORE_NAME = "How to restore.txt"
_RESTORE_TEXT = """This folder is a backup made by MeetMerge.

To get your meetings back:
1. Install MeetMerge and open it.
2. Copy this whole folder to your PC, for example to Documents, and give the copy another name.
3. In MeetMerge open Settings, Storage. Press "Change..." and choose the copy.

meetings.db holds the transcripts, summaries and notes. The folder "older" holds the same file from the last days, in case
something was deleted by mistake: replace meetings.db in your copy with one of them, under the name meetings.db.
"""


class BackupError(Exception):
    """code: 'no_folder' (cannot be reached or written) | 'no_space' | 'inside' | 'other_data' | 'stopped' | 'damaged' (the app's own
    database; the last good copy stays) | 'failed'"""

    def __init__(self, code: str, detail: str = "", *, need: int = 0) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.need = code, need


def target_folder(chosen: Path) -> Path:
    """The folder of the backup itself. Choosing an existing backup folder again does not make one inside it."""
    chosen = Path(chosen)
    return chosen if chosen.name == FOLDER_NAME else chosen / FOLDER_NAME


def _snapshot(src: Path, dst: Path) -> None:
    """One consistent, checked copy of a database in use. `dst` is replaced only by a good copy."""
    part = dst.with_name(dst.name + ".part")
    part.unlink(missing_ok=True)
    a = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=10.0)
    try:
        b = sqlite3.connect(part)
        try:
            a.backup(b)
            b.execute("PRAGMA journal_mode = DELETE")  # one file, nothing beside it
            ok = b.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                raise BackupError("damaged", str(ok))
        finally:
            b.close()
        os.replace(part, dst)
    except sqlite3.OperationalError:  # busy, or the disk
        raise
    except sqlite3.DatabaseError as e:
        raise BackupError("damaged", str(e)) from e
    finally:
        a.close()
        part.unlink(missing_ok=True)


def _remove_old(folder: Path) -> None:
    for old in sorted(p for p in folder.iterdir() if _DAILY.match(p.name))[:-KEEP_DAYS]:
        try:
            old.unlink()
        except OSError as e:
            log.warning("old backup %s not removed: %s", old.name, e)


def _daily_name(day: date | None) -> str:
    return f"meetings-{(day or date.today()).isoformat()}.db"


def daily_copy(paths: AppPaths, day: date | None = None) -> bool:
    """Today's copy of the database inside the data folder. False when it is there already."""
    folder = paths.home / "backups"
    target = folder / _daily_name(day)
    if target.exists():
        return False
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _snapshot(paths.db_file, target)
    except (OSError, sqlite3.Error) as e:
        raise BackupError("failed", str(e)) from e
    _remove_old(folder)
    return True


def ensure_id(repo: Repository) -> str:
    """The name of this set of meetings. It is in the database, so a copy and a restored folder keep it."""
    value = repo.get_state(ID_KEY)
    if not value:
        value = uuid.uuid4().hex
        repo.set_state(ID_KEY, value)
    return value


def _check_same_meetings(target: Path, own_id: str) -> None:
    """After a new installation the data folder is empty. Its backup must never replace the backup of the old meetings."""
    if not target.exists():
        return
    try:
        con = sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True, timeout=10.0)
        try:
            row = con.execute("SELECT value FROM app_state WHERE key = ?", (ID_KEY,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error as e:
        raise BackupError("other_data", f"the backup there cannot be read: {e}") from e
    if row is None or row[0] != own_id:
        raise BackupError("other_data")


def _same(src: os.stat_result, dst: Path) -> bool:
    try:
        there = dst.stat()
    except OSError:
        return False
    return there.st_size == src.st_size and abs(there.st_mtime - src.st_mtime) <= 2  # USB disks (FAT) store 2 s steps


def _changed_files(paths: AppPaths, target: Path, skip: Collection[str]) -> list[tuple[Path, Path, int]]:
    out = []
    for root, dirs, files in os.walk(paths.audio_root):
        dirs[:] = [d for d in dirs if d not in skip]
        for name in files:
            src = Path(root) / name
            if name.endswith((".tmp", ".part")):
                continue
            dst = target / src.relative_to(paths.home)
            try:
                info = src.stat()
            except FileNotFoundError:
                continue
            if not _same(info, dst):
                out.append((src, dst, info.st_size))
    return out


def run_backup(repo: Repository, paths: AppPaths, chosen: Path, *, skip: Collection[str] = (), day: date | None = None,
               on_progress: Callable[[int, int], None] = lambda _d, _t: None, should_stop: Callable[[], bool] = lambda: False) -> Path:
    """Bring the backup in `chosen` up to date and return its folder. `skip`: uids of meetings that are being recorded.
    Raises BackupError. An interrupted run leaves a usable backup, and the next run goes on where it stopped."""
    target = target_folder(chosen)
    if not Path(chosen).is_absolute() or _is_inside(target, paths.home) or _is_inside(paths.home, target):
        raise BackupError("inside")

    def progress(done: int, total: int) -> None:
        if should_stop():
            raise BackupError("stopped")
        on_progress(done, total)

    need = 0
    try:
        if not Path(chosen).is_dir():  # a missing USB disk must not become a new folder somewhere else
            raise BackupError("no_folder", str(chosen))
        target.mkdir(exist_ok=True)
        db = target / paths.db_file.name
        _check_same_meetings(db, ensure_id(repo))
        files = _changed_files(paths, target, skip)
        total = sum(size for _s, _d, size in files)
        need = total + 2 * paths.db_file.stat().st_size + _SPARE
        if shutil.disk_usage(target).free < need:
            raise BackupError("no_space", need=need)
        progress(0, total)
        # The text first: it is small and cannot be made again.
        _snapshot(paths.db_file, db)
        older = target / "older"
        older.mkdir(exist_ok=True)
        shutil.copyfile(db, older / _daily_name(day))
        _remove_old(older)
        if paths.settings_file.exists():
            shutil.copyfile(paths.settings_file, target / paths.settings_file.name)
        (target / _RESTORE_NAME).write_text(_RESTORE_TEXT, encoding="utf-8")
        done = 0
        for src, dst, size in files:
            part = dst.with_name(dst.name + ".part")
            try:
                _copy_verified(src, part, done, total, progress)
                os.replace(part, dst)
            except FileNotFoundError:
                if src.exists():
                    raise
                log.info("%s was deleted during the backup", src.name)
            finally:
                part.unlink(missing_ok=True)
            if dst.suffix == FINAL_SUFFIX:  # saved earlier in the format used while recording: not needed twice
                dst.with_suffix(JOURNAL_SUFFIX).unlink(missing_ok=True)
            done += size
            progress(done, total)
    except BackupError:
        raise
    except OSError as e:
        reachable = target.is_dir()
        raise BackupError("failed" if reachable else "no_folder", str(e), need=need) from e
    except Exception as e:  # sqlite3.Error, and StorageError of a copy that is not the same
        raise BackupError("failed", str(e), need=need) from e
    log.info("backup finished: %d files, %d bytes", len(files), total)
    return target
