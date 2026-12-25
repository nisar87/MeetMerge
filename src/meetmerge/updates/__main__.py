"""`python -m meetmerge.updates install --root DIR` (used by install.ps1) and `... self-test`."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .install import Install
from .release import UpdateError, fetch_latest


def self_test() -> int:
    """Load every part of the app, so a broken package is found before the version is used."""
    import importlib

    for name in ("app.main", "audio.process", "storage", "transcription.worker", "connector.server"):
        importlib.import_module(f"meetmerge.{name}")
    for name in ("faster_whisper", "sherpa_onnx", "soxr", "soundfile", "pyaudiowpatch"):
        importlib.import_module(name)
    from .. import __version__

    print(__version__)
    return 0


def install(root: Path) -> int:
    shown = ""

    def progress(step: str, _percent: int) -> None:
        nonlocal shown
        text = {"download": "Downloading MeetMerge", "packages": "Installing its parts (a few minutes)", "test": "Trying it out"}[step]
        if text != shown:
            print(f"  {text}...", flush=True)
            shown = text

    try:
        release = fetch_latest()
        if release is None:
            print("There is no release yet.", file=sys.stderr)
            return 1
        Install(root).install(release, progress)
    except UpdateError as e:
        print(f"The installation did not finish: {e}", file=sys.stderr)
        return 1
    print(f"  MeetMerge {release.version} is installed.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="meetmerge.updates")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("self-test")
    sub.add_parser("install").add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    return self_test() if args.action == "self-test" else install(args.root)


if __name__ == "__main__":
    sys.exit(main())
