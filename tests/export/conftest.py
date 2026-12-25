"""Export tests use the seeded repositories of the connector tests (fake, and owner B's real one when importable)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_CONNECTOR_TESTS = str(Path(__file__).resolve().parents[1] / "connector")
if _CONNECTOR_TESTS not in sys.path:
    sys.path.insert(0, _CONNECTOR_TESTS)

from connector_fakes import FakeRepository, seed  # noqa: E402

from meetmerge.contracts.paths import AppPaths  # noqa: E402


@pytest.fixture(params=["fake", "real"])
def seeded(request, mr_home: Path):
    """(repo, ids) on the fake repository and on the real SQLite one."""
    if request.param == "real":
        try:
            from meetmerge.storage import open_repository
        except Exception:
            pytest.skip("owner B's storage package is not importable")
        repo = open_repository(AppPaths(mr_home))
    else:
        repo = FakeRepository(mr_home)
    ids = seed(repo, mr_home)
    yield repo, ids
    repo.close()
