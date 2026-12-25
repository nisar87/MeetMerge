"""Fixtures for owner D's tests: one set of fakes wired into a real AppServices."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))  # so tests/ui can import mr_fakes too

import mr_fakes as fk  # noqa: E402

from meetmerge.app.autostart import Autostart, MemoryRunKey  # noqa: E402
from meetmerge.app.services import AppServices  # noqa: E402
from meetmerge.contracts.paths import AppPaths  # noqa: E402


@dataclass
class Env:
    paths: AppPaths
    repo: fk.MemoryRepository
    store: fk.MemorySettingsStore
    secrets: fk.MemorySecrets
    recorder: fk.FakeRecorder
    queue: fk.FakeQueue
    connector: fk.FakeConnector
    audio: fk.FakeAudio
    storage: fk.FakeStorageOps
    run_key: MemoryRunKey
    services: AppServices


def make_env(home: Path) -> Env:
    paths = AppPaths(home)
    repo = fk.MemoryRepository()
    store = fk.MemorySettingsStore()
    secrets = fk.MemorySecrets()
    recorder = fk.FakeRecorder()
    queue = fk.FakeQueue(repo, store)
    connector = fk.FakeConnector(repo, store, secrets)
    audio, storage, run_key = fk.FakeAudio(), fk.FakeStorageOps(), MemoryRunKey()
    services = AppServices(paths, store, secrets, repo, recorder, queue, connector, audio_ops=audio.ops(),
                           storage_ops=storage.ops(), autostart=Autostart(run_key, "test-command"))
    return Env(paths, repo, store, secrets, recorder, queue, connector, audio, storage, run_key, services)


@pytest.fixture
def env(mr_home: Path):
    e = make_env(mr_home)
    yield e
    e.services.wait_background(5)
