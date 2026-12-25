"""Fixtures for owner C's tests. Every test gets its data folder from tests/conftest.py (under .tmp/tests)."""
from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from connector_helpers import make_env, real_storage_available  # noqa: E402


@pytest.fixture(params=["fake", "real"])
def env(request, mr_home: Path):
    """Runs every test twice: on the in-memory fake, and on owner B's real SQLite repository when it is importable."""
    if request.param == "real" and not real_storage_available():
        pytest.skip("owner B's storage package is not importable")
    e = make_env(request.param, mr_home)
    yield e
    e.repo.close()


@pytest.fixture
def fake_env(mr_home: Path):
    return make_env("fake", mr_home)


@pytest.fixture
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
