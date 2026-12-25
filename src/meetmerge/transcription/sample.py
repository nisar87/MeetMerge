"""The bundled test clip used by the 'Test' buttons (CFG-4): two synthetic voices, about 13 seconds,
FLAC, mono, 16 kHz. It is never one of the user's meetings. OWNER: B."""
from __future__ import annotations

from pathlib import Path

SAMPLE_NAME = "sample.flac"


def sample_path() -> Path:
    path = Path(__file__).resolve().parent / "assets" / SAMPLE_NAME
    if not path.is_file():
        raise FileNotFoundError(f"The bundled sample clip is missing: {path}")
    return path


def sample_duration_ms() -> int:
    import soundfile as sf

    info = sf.info(str(sample_path()))
    return int(round(info.frames * 1000 / info.samplerate))
