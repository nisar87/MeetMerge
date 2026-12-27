"""The real voice process on the bundled speech sample. Marked slow: it needs the speaker models."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from meetmerge.contracts.settings import Settings
from meetmerge.transcription import voices


def test_a_failing_process_is_an_error_not_a_crash(tmp_path):
    with pytest.raises(voices.VoiceError):
        voices.read_voices(tmp_path / "missing.flac", {"S1": [(0.0, 5.0)]}, tmp_path, Settings())


def test_nobody_wanted_gives_an_empty_answer_without_models(tmp_path):
    request = {"audio": "missing.flac", "spans": {"S1": [[0, 5]]}, "wanted": [], "models_dir": str(tmp_path), "params": {}}
    done = subprocess.run([sys.executable, "-m", "meetmerge.transcription.voices"], input=json.dumps(request), capture_output=True, text=True)
    assert done.returncode == 0 and json.loads(done.stdout) == {}
