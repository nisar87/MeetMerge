"""Changing the data folder (D-10): move everything, or start empty. OWNER: B.

The caller (AppServices) makes sure nothing records and no job runs, and closes the repository first.
The old folder is never changed or deleted.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Callable

from ..contracts.paths import AppPaths, write_pointer
from ..contracts.storage import StorageError

log = logging.getLogger(__name__)

_SKIP_DIRS = {"jobs"}  # working folders of jobs are not worth moving
_SKIP_SUFFIXES = ("-wal", "-shm", ".tmp")
_CHUNK = 1024 * 1024


def _is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _check_target(new: Path, old: Path | None = None) -> None:
    if not str(new).strip() or not new.is_absolute():
        raise StorageError("Choose a full folder path for the data folder.")
    if new.exists() and not new.is_dir():
        raise StorageError(f"{new} is a file, not a folder.")
    if old is not None:
        if new.resolve() == old.resolve():
            raise StorageError("That is already the data folder.")
        if _is_inside(new, old) or _is_inside(old, new):
            raise StorageError("The new data folder cannot be inside the current one, or contain it.")
    if new.exists() and any(new.iterdir()):
        raise StorageError(f"The folder {new} is not empty. Choose an empty or new folder.")


def _files_to_copy(old: Path) -> list[Path]:
    out: list[Path] = []
    for root, dirs, files in os.walk(old):
        rel_root = Path(root).relative_to(old)
        if rel_root == Path("."):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in files:
            if name == "app.lock" and rel_root == Path("."):
                continue  # belongs to the running app, not to the data
            if name.endswith(_SKIP_SUFFIXES) and (name.startswith("meetings.db") or name.endswith(".tmp")):
                continue
            out.append(Path(root) / name)
    return out


def _copy_verified(src: Path, dst: Path, done: int, total: int, on_progress: Callable[[int, int], None]) -> int:
    dst.parent.mkdir(parents=True, exist_ok=True)
    h_src = hashlib.sha256()
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            block = fi.read(_CHUNK)
            if not block:
                break
            h_src.update(block)
            fo.write(block)
            done += len(block)
            on_progress(min(done, total), total)
        fo.flush()
        os.fsync(fo.fileno())
    h_dst = hashlib.sha256()
    with open(dst, "rb") as f:
        while True:
            block = f.read(_CHUNK)
            if not block:
                break
            h_dst.update(block)
    if h_src.digest() != h_dst.digest():
        raise StorageError(f"The copy of {src.name} is not the same as the original.")
    shutil.copystat(src, dst, follow_symlinks=True)
    return done


def _copy_database(src: Path, dst: Path) -> None:
    """Copy through SQLite's backup API: gives one consistent file even if a -wal file exists."""
    a = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=5.0)
    try:
        b = sqlite3.connect(dst)
        try:
            a.backup(b)
            b.execute("PRAGMA journal_mode = WAL")
            ok = b.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                raise StorageError(f"The copied database did not pass its check: {ok}")
            tables_a = {r[0]: a.execute(f'SELECT count(*) FROM "{r[0]}"').fetchone()[0] for r in a.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('meetings','segments','summaries','jobs','templates')")}
            tables_b = {r[0]: b.execute(f'SELECT count(*) FROM "{r[0]}"').fetchone()[0] for r in b.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('meetings','segments','summaries','jobs','templates')")}
            if tables_a != tables_b:
                raise StorageError("The copied database does not have the same number of rows as the original.")
        finally:
            b.close()
    finally:
        a.close()


def move_home(old: Path, new: Path, on_progress: Callable[[int, int], None]) -> None:
    """Copy the whole data folder to `new`, verify every file, then remember `new` as the data folder.
    `on_progress(done_bytes, total_bytes)`. The old folder is left in place. On any failure the partial
    copy is removed, the pointer is not changed and StorageError is raised."""
    old, new = Path(old), Path(new)
    if not old.is_dir():
        raise StorageError(f"The current data folder {old} does not exist.")
    _check_target(new, old)
    files = _files_to_copy(old)
    db_name = AppPaths(old).db_file.name
    # The database last: what an assistant saves while the sound is copied must not stay behind.
    files.sort(key=lambda f: f == old / db_name)
    total = sum(f.stat().st_size for f in files)
    free_base = new if new.exists() else next(p for p in new.parents if p.exists())
    try:
        free = shutil.disk_usage(free_base).free
    except OSError:
        free = total + 1
    if free < total + 50 * 1024 * 1024:
        raise StorageError(f"There is not enough free space in {free_base}: {total // (1024 * 1024)} MB are needed.")
    created_new = not new.exists()
    done = 0
    try:
        new.mkdir(parents=True, exist_ok=True)
        on_progress(0, total)
        for src in files:
            rel = src.relative_to(old)
            dst = new / rel
            if rel == Path(db_name):
                size = src.stat().st_size
                _copy_database(src, dst)
                done += size
                on_progress(min(done, total), total)
            else:
                done = _copy_verified(src, dst, done, total, on_progress)
        AppPaths(new).ensure()
        on_progress(total, total)
    except BaseException as e:
        try:
            if created_new:
                shutil.rmtree(new, ignore_errors=True)
            else:
                for child in new.iterdir():
                    shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(e, StorageError):
            raise
        if isinstance(e, (OSError, sqlite3.Error)):
            raise StorageError(f"The meetings could not be copied: {e}") from e
        raise
    write_pointer(new)
    log.info("data folder moved: %d files, %d bytes", len(files), total)


def start_empty(new: Path) -> None:
    """Make `new` an empty data folder and remember it. The old folder and its meetings stay where they are."""
    new = Path(new)
    _check_target(new)
    try:
        AppPaths(new).ensure()
    except OSError as e:
        raise StorageError(f"The folder {new} could not be created: {e}") from e
    write_pointer(new)
