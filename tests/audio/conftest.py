"""Fixtures for the audio tests. The helpers themselves are in audio_rig.py."""
from __future__ import annotations

from pathlib import Path

import pytest

from audio_rig import Rig


@pytest.fixture
def rig(mr_home: Path):
    r = Rig(mr_home)
    yield r
    r.rec.close()
