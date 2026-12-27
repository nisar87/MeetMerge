"""Voice profiles of speakers in one recording (SP-7). OWNER: B.

`read_voices` starts this file as its own process: it loads the whole recording and a speech model, which must neither
slow down nor crash the app. The request goes in as JSON on stdin, the profiles come out as JSON on stdout.
Everything happens on this PC, whatever engine made the transcript.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Sequence

from ..contracts.settings import Settings

TIMEOUT_S = 600.0
Spans = Mapping[str, Sequence[tuple[float, float]]]  # speaker key -> [(start_s, end_s), ...]


class VoiceError(Exception):
    pass


def read_voices(audio: Path, spans: Spans, models_dir: Path, settings: Settings, wanted: Sequence[str] | None = None) -> dict[str, dict]:
    """{speaker key: {"seconds": s, "vector": [...]}}. `spans` has every speaker, so that moments when two people talk are
    left out; `wanted` limits the answer. A speaker without usable speech is missing."""
    d = settings.diarization
    request = {"audio": str(audio), "spans": {k: [list(x) for x in v] for k, v in spans.items()}, "models_dir": str(models_dir),
               "wanted": list(wanted) if wanted is not None else None,
               "params": {"segmentation_url": d.segmentation_url, "embedding_url": d.embedding_url, "cpu_threads": 2}}
    flags = 0
    for name in ("BELOW_NORMAL_PRIORITY_CLASS", "CREATE_NO_WINDOW"):
        flags |= getattr(subprocess, name, 0)
    try:
        done = subprocess.run([sys.executable.replace("pythonw.exe", "python.exe"), "-m", "meetmerge.transcription.voices"],
                              input=json.dumps(request), capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=TIMEOUT_S, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise VoiceError(str(e)) from e
    if done.returncode:
        raise VoiceError(done.stderr.strip()[-500:] or f"exit code {done.returncode}")
    try:
        return dict(json.loads(done.stdout.strip().splitlines()[-1]))
    except (IndexError, ValueError, TypeError) as e:
        raise VoiceError(f"unreadable answer: {e}") from e


def main() -> int:
    from . import job_script

    r = json.loads(sys.stdin.read())
    turns = [(float(a), float(b), key) for key, spans in r["spans"].items() for a, b in spans if b > a]
    # The clear moments are found with everybody, then only the wanted speakers are measured.
    clear = [x for x in job_script.clear_turns(turns) if r["wanted"] is None or x[2] in r["wanted"]]
    profiles = job_script.speaker_profiles(job_script.load_audio(r["audio"]), clear, r["params"], r["models_dir"]) if clear else {}
    print(json.dumps(profiles))
    return 0


if __name__ == "__main__":
    sys.exit(main())
