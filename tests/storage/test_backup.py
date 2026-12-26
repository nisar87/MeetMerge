"""Backup (ST-8): the daily copy, the backup in a chosen folder, and getting the meetings back from it."""
from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from storage_helpers import sample_result
from meetmerge.contracts.paths import AppPaths
from meetmerge.storage import backup, open_repository
from meetmerge.storage.backup import BackupError, daily_copy, run_backup


@pytest.fixture
def usb(tmp_path):
    folder = tmp_path / "usb"
    folder.mkdir()
    return folder


def audio_of(home: Path) -> dict[str, bytes]:
    root = AppPaths(home).audio_root
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_a_backup_can_be_opened_as_a_data_folder_with_everything_in_it(repo, paths, make_meeting, usb):
    mid = make_meeting("Budget")
    repo.save_transcript(mid, None, sample_result(), "Me")
    paths.settings_file.write_text("version = 2\n", encoding="utf-8")
    target = run_backup(repo, paths, usb)
    assert target == usb / backup.FOLDER_NAME and (target / "How to restore.txt").exists()
    assert audio_of(target) == audio_of(paths.home) and audio_of(target)
    assert (target / "settings.toml").read_text(encoding="utf-8") == "version = 2\n"
    assert not list(target.rglob("*.part"))

    restored = usb.parent / "restored"
    shutil.copytree(target, restored)
    again = open_repository(AppPaths(restored))
    try:
        d = again.get_meeting(mid)
        assert d.row.title == "Budget" and len(again.get_segments(mid)) == len(repo.get_segments(mid)) > 0
        assert (Path(d.audio_dir) / "system.flac").exists() and restored in Path(d.audio_dir).parents
        assert again.create_meeting("20990101-100000-new", "New one", "2099-01-01T10:00:00Z")
    finally:
        again.close()


def test_the_second_run_copies_only_what_is_new_and_keeps_deleted_meetings(repo, paths, make_meeting, usb, monkeypatch):
    first = make_meeting("First")
    run_backup(repo, paths, usb)
    second = make_meeting("Second")
    first_dir = Path(repo.get_meeting(first).audio_dir)
    repo.delete_meeting(first)
    copied = []
    original = backup._copy_verified
    monkeypatch.setattr(backup, "_copy_verified", lambda src, *a: copied.append(src) or original(src, *a))
    target = run_backup(repo, paths, usb / backup.FOLDER_NAME)  # the backup folder itself is chosen: no second one inside
    assert target == usb / backup.FOLDER_NAME
    assert copied and {p.parent for p in copied} == {Path(repo.get_meeting(second).audio_dir)}
    assert not first_dir.exists() and (target / first_dir.relative_to(paths.home) / "system.flac").exists()


def test_meetings_being_recorded_are_left_out(repo, paths, make_meeting, usb):
    row = repo.get_meeting(make_meeting("Now")).row
    target = run_backup(repo, paths, usb, skip={row.uid})
    assert not audio_of(target)


def test_old_copies_go_after_14_days(repo, paths, make_meeting, usb):
    make_meeting("One")
    for n in range(1, 21):
        assert daily_copy(paths, date(2027, 1, n))
        run_backup(repo, paths, usb, day=date(2027, 1, n))
    assert not daily_copy(paths, date(2027, 1, 20)), "one a day"
    for folder in (paths.home / "backups", usb / backup.FOLDER_NAME / "older"):
        assert sorted(p.name for p in folder.iterdir()) == [f"meetings-2027-01-{n:02}.db" for n in range(7, 21)]


def test_a_backup_of_other_meetings_is_never_replaced(repo, paths, make_meeting, usb, tmp_path):
    make_meeting("Old PC")
    target = run_backup(repo, paths, usb)
    before = (target / "meetings.db").read_bytes()
    fresh = AppPaths(tmp_path / "fresh")
    fresh.ensure()
    other = open_repository(fresh)
    try:
        for n in range(2):  # empty at first, then with meetings of its own
            with pytest.raises(BackupError) as e:
                run_backup(other, fresh, usb)
            assert e.value.code == "other_data" and (target / "meetings.db").read_bytes() == before
            other.create_meeting(f"20270101-100000-x{n}", "New PC", "2027-01-01T10:00:00Z")
    finally:
        other.close()


def test_a_damaged_database_never_replaces_a_good_copy(repo, paths, make_meeting, usb):
    for n in range(30):
        make_meeting(f"M{n}")
    target = run_backup(repo, paths, usb)
    before = (target / "meetings.db").read_bytes()
    bad = AppPaths(usb.parent / "bad")
    shutil.copytree(target, bad.home)
    data = bytearray(bad.db_file.read_bytes())
    con = sqlite3.connect(bad.db_file)
    root, size = con.execute("SELECT rootpage FROM sqlite_master WHERE name = 'segments'").fetchone()[0], con.execute("PRAGMA page_size").fetchone()[0]
    con.close()
    data[(root - 1) * size:root * size] = b"\x07" * size
    bad.db_file.write_bytes(data)
    for run in (lambda: run_backup(repo, bad, usb), lambda: daily_copy(bad)):
        with pytest.raises(BackupError) as e:
            run()
        assert e.value.code == "damaged"
    assert (target / "meetings.db").read_bytes() == before
    assert not list((bad.home / "backups").iterdir())


def test_a_stopped_backup_goes_on_at_the_next_run(repo, paths, make_meeting, usb):
    for n in range(3):
        make_meeting(f"M{n}")
    calls = []
    with pytest.raises(BackupError) as e:
        run_backup(repo, paths, usb, should_stop=lambda: len(calls) > 3, on_progress=lambda d, t: calls.append(d))
    assert e.value.code == "stopped"
    target = usb / backup.FOLDER_NAME
    assert 0 < len(audio_of(target)) < len(audio_of(paths.home)) and not list(target.rglob("*.part"))
    run_backup(repo, paths, usb)
    assert audio_of(target) == audio_of(paths.home)


def test_the_recording_format_is_not_kept_beside_the_final_file(repo, paths, make_meeting, usb):
    folder = Path(repo.get_meeting(make_meeting("One")).audio_dir)
    flac = (folder / "system.flac").read_bytes()
    (folder / "system.flac").unlink()
    (folder / "system.wav").write_bytes(b"journal")
    there = run_backup(repo, paths, usb) / folder.relative_to(paths.home)
    assert (there / "system.wav").exists()
    (folder / "system.wav").unlink()
    (folder / "system.flac").write_bytes(flac)
    run_backup(repo, paths, usb)
    assert (there / "system.flac").exists() and not (there / "system.wav").exists()


def test_problems_with_the_folder_have_their_own_code(repo, paths, make_meeting, usb, monkeypatch):
    make_meeting("One")

    def code(folder):
        with pytest.raises(BackupError) as e:
            run_backup(repo, paths, folder)
        return e.value.code

    assert code(usb / "gone") == "no_folder" and not (usb / "gone").exists()
    assert code(paths.home) == code(paths.home / "audio") == code(Path("relative")) == "inside"
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(100, 99, 1))
    with pytest.raises(BackupError) as e:
        run_backup(repo, paths, usb)
    assert e.value.code == "no_space" and e.value.need > 50 * 1024 * 1024


def test_a_changed_file_is_copied_again(repo, paths, make_meeting, usb):
    folder = Path(repo.get_meeting(make_meeting("One")).audio_dir)
    target = run_backup(repo, paths, usb)
    file = folder / "manifest.json"
    file.write_text('{"new": 1}', encoding="utf-8")
    os.utime(file, (2_000_000_000, 2_000_000_000))
    run_backup(repo, paths, usb)
    assert (target / file.relative_to(paths.home)).read_text(encoding="utf-8") == '{"new": 1}'
