"""Retention sweep (REC-13) and data-folder change (D-10)."""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from storage_helpers import sample_result
from meetmerge.contracts import types as T
from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.settings import Settings
from meetmerge.contracts.storage import NewJob, StorageError
from meetmerge.storage import open_repository
from meetmerge.storage.datafolder import move_home, start_empty
from meetmerge.storage.retention import run_retention


def _days_ago(n: int) -> str:
    return (datetime.now(UTC) - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_retention_deletes_only_old_audio_that_has_a_transcript(repo, paths, make_meeting):
    old_done = make_meeting("old, transcribed", started_at=_days_ago(40))
    old_raw = make_meeting("old, never transcribed", started_at=_days_ago(40))
    old_busy = make_meeting("old, redo queued", started_at=_days_ago(40))
    recent = make_meeting("recent", started_at=_days_ago(5))
    for mid in (old_done, old_busy, recent):
        repo.save_transcript(mid, None, sample_result(), "Me")
    repo.create_job(NewJob(old_busy, ("local",), "small", 3))
    settings = Settings()
    assert run_retention(repo, settings) == 0  # 0 days = keep forever (the default)
    assert {m.id for m in repo.meetings_for_retention(30)} == {old_done, old_raw, old_busy}
    assert repo.meetings_for_retention(0) == []

    settings.storage.retention_days = 30
    assert run_retention(repo, settings) == 1
    state = lambda mid: repo.get_meeting(mid).row.audio_state  # noqa: E731
    assert state(old_done) == T.AudioState.DELETED and len(repo.get_segments(old_done)) == 4  # the text stays
    assert state(old_raw) == state(old_busy) == state(recent) == T.AudioState.FINAL
    for mid in (old_raw, old_busy, recent):
        assert (Path(repo.get_meeting(mid).audio_dir) / "system.flac").exists()
    assert not (Path(repo.get_meeting(old_done).audio_dir) / "system.flac").exists()
    assert run_retention(repo, settings) == 0  # nothing left to do


def test_move_home_copies_everything_verifies_and_leaves_the_old_folder(repo, paths, make_meeting):
    mid = make_meeting("To be moved")
    repo.save_transcript(mid, None, sample_result(), "Me")
    repo.add_summary(mid, "A summary", author="Claude", source="mcp")
    uid = repo.get_meeting(mid).row.uid
    paths.settings_file.write_text("[general]\nuser_name = \"Alex\"\n", encoding="utf-8")
    (paths.logs_dir / "app.log").write_text("log line\n", encoding="utf-8")
    (paths.jobs_dir / "job_9").mkdir(parents=True)
    (paths.jobs_dir / "job_9" / "system.flac").write_bytes(b"work copy")
    repo.close()  # the app closes the database before moving

    new = paths.home.parent / (paths.home.name + "-moved")
    progress: list[tuple[int, int]] = []
    move_home(paths.home, new, lambda done, total: progress.append((done, total)))
    try:
        np = AppPaths(new)
        assert progress[0][0] == 0 and progress[-1][0] == progress[-1][1] > 0
        assert all(a[0] <= b[0] for a, b in zip(progress, progress[1:]))
        old_audio = paths.meeting_audio_dir(uid)
        for name in ("system.flac", "mic.flac"):
            assert (np.meeting_audio_dir(uid) / name).read_bytes() == (old_audio / name).read_bytes()
            assert (old_audio / name).exists()  # the old folder is untouched
        assert np.settings_file.read_text(encoding="utf-8") == paths.settings_file.read_text(encoding="utf-8")
        assert (np.logs_dir / "app.log").exists() and np.models_dir.is_dir()
        assert not (np.jobs_dir / "job_9").exists()  # job working folders are not moved
        moved = open_repository(np)
        assert moved.get_meeting(mid).row.title == "To be moved" and len(moved.get_segments(mid)) == 4 and len(moved.search("delivery")) == 1
        assert Path(moved.get_meeting(mid).audio_dir) == np.meeting_audio_dir(uid)
        moved.close()
        still = open_repository(paths)
        assert still.count_meetings() == 1
        still.close()
        with pytest.raises(StorageError, match="not empty"):
            move_home(paths.home, new, lambda a, b: None)
    finally:
        import shutil

        shutil.rmtree(new, ignore_errors=True)


def test_move_home_refuses_bad_targets_and_cleans_up_after_a_failure(repo, paths, make_meeting, monkeypatch):
    make_meeting()
    repo.close()
    nop = lambda a, b: None  # noqa: E731
    with pytest.raises(StorageError, match="already"):
        move_home(paths.home, paths.home, nop)
    with pytest.raises(StorageError, match="inside"):
        move_home(paths.home, paths.home / "sub", nop)
    with pytest.raises(StorageError, match="inside"):
        move_home(paths.home, paths.home.parent, nop)
    with pytest.raises(StorageError, match="full folder path"):
        move_home(paths.home, Path("relative/folder"), nop)
    with pytest.raises(StorageError, match="does not exist"):
        move_home(paths.home / "nope", paths.home.parent / "x", nop)

    from meetmerge.storage import datafolder

    real = datafolder._copy_verified
    calls = []

    def flaky(src, dst, done, total, on_progress):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("disk unplugged")
        return real(src, dst, done, total, on_progress)

    monkeypatch.setattr(datafolder, "_copy_verified", flaky)
    new = paths.home.parent / (paths.home.name + "-failed")
    with pytest.raises(StorageError, match="could not be copied"):
        move_home(paths.home, new, nop)
    assert not new.exists()  # no half copy is left behind
    assert paths.db_file.exists()


def test_copy_that_differs_from_the_original_is_detected(paths, monkeypatch):
    from meetmerge.storage import datafolder

    src = paths.home / "a.bin"
    src.write_bytes(b"0123456789" * 1000)
    real_open = open

    def corrupting_open(file, mode="r", *a, **k):
        f = real_open(file, mode, *a, **k)
        if str(file).endswith("b.bin") and "w" in mode:
            real_write = f.write
            f.write = lambda data: real_write(b"X" + data[1:])  # type: ignore[method-assign]
        return f

    class Wrapper:  # file objects do not allow replacing .write, so wrap them
        def __init__(self, f):
            self._f = f

        def write(self, data):
            return self._f.write(b"X" + data[1:])

        def __getattr__(self, name):
            return getattr(self._f, name)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return self._f.__exit__(*a)

    def patched_open(file, mode="r", *a, **k):
        f = real_open(file, mode, *a, **k)
        return Wrapper(f) if str(file).endswith("b.bin") and "w" in mode else f

    monkeypatch.setattr("builtins.open", patched_open)
    with pytest.raises(StorageError, match="not the same"):
        datafolder._copy_verified(src, paths.home / "b.bin", 0, src.stat().st_size, lambda a, b: None)


def test_start_empty(paths):
    new = paths.home.parent / (paths.home.name + "-empty")
    try:
        start_empty(new)
        np = AppPaths(new)
        assert np.audio_root.is_dir() and np.logs_dir.is_dir() and not np.db_file.exists()
        repo = open_repository(np)
        assert repo.list_meetings() == []
        repo.close()
        with pytest.raises(StorageError, match="not empty"):
            start_empty(new)
        (paths.home / "file.txt").write_text("x")
        with pytest.raises(StorageError, match="is a file"):
            start_empty(paths.home / "file.txt")
    finally:
        import shutil

        shutil.rmtree(new, ignore_errors=True)


def test_pointer_file_is_not_written_while_the_environment_variable_rules(paths, monkeypatch):
    """Tests always run with MEETMERGE_HOME, so the real pointer file must never change."""
    from meetmerge.contracts import paths as cpaths

    monkeypatch.setenv("LOCALAPPDATA", str(paths.home / "fake-localappdata"))
    new = paths.home.parent / (paths.home.name + "-ptr")
    try:
        start_empty(new)
        assert not cpaths.pointer_file().exists()
        monkeypatch.delenv("MEETMERGE_HOME")
        import shutil

        shutil.rmtree(new)
        start_empty(new)
        assert cpaths.pointer_file().read_text(encoding="utf-8") == str(new) and cpaths.resolve_home() == new
    finally:
        import shutil

        shutil.rmtree(new, ignore_errors=True)


def test_the_lock_of_the_running_app_is_not_moved(tmp_path):
    from meetmerge.storage import datafolder

    (tmp_path / "app.lock").write_text("123")
    (tmp_path / "settings.toml").write_text("")
    assert [p.name for p in datafolder._files_to_copy(tmp_path)] == ["settings.toml"]
