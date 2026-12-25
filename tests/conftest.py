"""Shared test setup. Every test gets its own data folder inside the project's .tmp/ and the file
secret backend, so tests never touch the real data folder, the real settings or Windows credentials."""
from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = PROJECT_ROOT / ".tmp" / "tests"


@pytest.fixture(autouse=True)
def mr_home(monkeypatch: pytest.MonkeyPatch) -> Path:
    home = TMP_ROOT / uuid.uuid4().hex[:12]
    home.mkdir(parents=True)
    monkeypatch.setenv("MEETMERGE_HOME", str(home))
    monkeypatch.setenv("MEETMERGE_SECRET_BACKEND", "file")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")  # tests never download models
    yield home
    shutil.rmtree(home, ignore_errors=True)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Tests marked hardware / network / slow run only when asked for:  pytest -m hardware"""
    if config.getoption("-m"):
        return
    skip = pytest.mark.skip(reason="needs hardware, network or a real model; run with -m <marker>")
    for item in items:
        if any(m in item.keywords for m in ("hardware", "network", "slow")):
            item.add_marker(skip)
