"""When a backup runs, what it tells, and that a meeting always comes first (ST-8). Real database, real files."""
from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import mr_fakes as fk
import pytest

from meetmerge.app import services as S
from meetmerge.app.autostart import Autostart, MemoryRunKey
from meetmerge.app.services import AppServices, BackupChanged, DataFolderBusy
from meetmerge.contracts.paths import AppPaths
from meetmerge.storage import backup, open_repository


class Real:
    def __init__(self, home: Path) -> None:
        self.paths = AppPaths(home)
        self.paths.ensure()
        self.repo = open_repository(self.paths)
        self.store, self.recorder = fk.MemorySettingsStore(), fk.FakeRecorder()
        secrets = fk.MemorySecrets()
        self.services = AppServices(self.paths, self.store, secrets, self.repo, self.recorder, fk.FakeQueue(self.repo, self.store),
                                    fk.FakeConnector(self.repo, self.store, secrets), audio_ops=fk.FakeAudio().ops(),
                                    storage_ops=fk.FakeStorageOps().ops(), autostart=Autostart(MemoryRunKey(), "x"))
        self.events: list = []
        self.services.subscribe(self.events.append)

    def choose(self, folder: Path | str) -> None:
        s = self.store.load()
        s.storage.backup_folder = str(folder)
        self.store.save(s)

    def join(self) -> None:
        self.services._backup_thread.join(20)
        assert not self.services.backup_running()

    def warnings(self) -> int:
        return sum(isinstance(e, BackupChanged) and e.warn for e in self.events)


@pytest.fixture
def real(mr_home: Path):
    r = Real(mr_home)
    yield r
    r.services.shutdown()
    r.repo.close()


def test_without_a_folder_only_the_text_is_copied_once_a_day(real):
    assert not real.services.backup_now(), "the button needs a folder"
    assert real.services.backup_if_due()
    real.join()
    assert len(list((real.paths.home / "backups").glob("meetings-*.db"))) == 1
    assert real.services.backup_status().last == "" and real.services.backup_status().error == ""
    assert not real.services.backup_if_due()


def test_daily_backup_into_the_chosen_folder(real, tmp_path):
    real.choose(tmp_path)
    assert real.services.backup_if_due()
    real.join()
    status = real.services.backup_status()
    assert status.last and status.folder == str(tmp_path) and not status.running
    assert (tmp_path / backup.FOLDER_NAME / "meetings.db").exists()
    assert not real.services.backup_if_due(), "done for today"
    assert real.services.backup_now(), "the button always runs"
    real.join()
    old = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    real.services._backup_status = S.replace(status, last=old)
    assert real.services.backup_if_due(), "the next day"
    real.join()
    other = tmp_path / "other"
    other.mkdir()
    real.choose(other)
    assert real.services.backup_if_due(), "a new folder has no backup yet"
    real.join()
    assert json.loads(real.repo.get_state(S.BACKUP_STATE_KEY))["folder"] == str(other)


def test_it_can_be_switched_off(real):
    s = real.store.load()
    s.storage.backup_daily = False
    real.store.save(s)
    assert not real.services.backup_if_due()


def test_a_missing_disk_is_told_once_a_day_and_not_before_three_days(real, tmp_path):
    real.choose(tmp_path)
    assert real.services.backup_now()
    real.join()
    real.choose(tmp_path / "unplugged")
    for days, expected in ((1, 0), (4, 1), (4, 1)):
        when = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        real.services._backup_status = S.replace(real.services.backup_status(), last=when)
        assert real.services.backup_if_due()
        real.join()
        status = real.services.backup_status()
        assert status.error == "no_folder" and status.last == when, "the time of the last good one stays"
        assert real.warnings() == expected


def test_no_backup_during_a_recording(real, tmp_path):
    real.choose(tmp_path)
    real.services.start_meeting()
    assert not real.services.backup_now() and not real.services.backup_if_due()
    real.services.stop_meeting()


@pytest.fixture
def slow(real, tmp_path, monkeypatch):
    """A backup that is held in the middle of its copying."""
    folder = real.paths.meeting_audio_dir("20260101-100000-aaaaaa")
    folder.mkdir(parents=True)
    (folder / "system.flac").write_bytes(b"x" * 100)
    entered, go = threading.Event(), threading.Event()
    original = backup._copy_verified

    def copy(*args):
        entered.set()
        assert go.wait(20)
        return original(*args)

    monkeypatch.setattr(backup, "_copy_verified", copy)
    real.choose(tmp_path)
    assert real.services.backup_now() and entered.wait(20)
    yield go
    go.set()


def test_a_recording_that_starts_ends_the_backup(real, slow):
    assert not real.services.backup_now(), "never two at once"
    assert real.services.start_meeting()
    slow.set()
    real.join()
    assert real.services.backup_status().error == "stopped" and real.warnings() == 0
    real.services.stop_meeting()
    assert real.services.backup_now()
    real.join()
    assert real.services.backup_status().error == ""


def test_the_data_folder_cannot_change_during_a_backup(real, slow, mr_home):
    with pytest.raises(DataFolderBusy):
        real.services.change_data_folder(mr_home.parent / "elsewhere", True, None)
    slow.set()
    real.join()
