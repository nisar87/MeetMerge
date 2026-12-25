"""Model download and cache for the local engine: <data folder>/models (ARCHITECTURE 4). OWNER: B.

Whisper models are kept in Hugging Face cache layout directly under `models_dir`; the two speaker models
are under `models_dir/diarization/`. Nothing here needs a token.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable

from . import job_script

ProgressFn = Callable[[float | None], None]  # fraction 0..1, or None when unknown


class ModelDownloadError(Exception):
    pass


def _folder_bytes(folder: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def whisper_repo_id(name: str) -> str | None:
    """Hugging Face repository of a faster-whisper model name, or None when `name` is not a known short name."""
    if "/" in name:
        return name
    try:
        from faster_whisper.utils import _MODELS  # the library's own name table

        return _MODELS.get(name)
    except Exception:
        return None


def find_whisper_model(name: str, models_dir: Path) -> Path | None:
    """The local folder of a Whisper model if it is already on this PC, else None. Never uses the network."""
    if os.path.isdir(name):
        return Path(name)
    try:
        from faster_whisper.utils import download_model

        return Path(download_model(name, local_files_only=True, cache_dir=str(models_dir)))
    except Exception:
        return None


def ensure_whisper_model(name: str, models_dir: Path, on_progress: ProgressFn | None = None) -> Path:
    """Return the local folder of the model, downloading it first when needed (480 MB for 'small').
    Raises ModelDownloadError with a short reason."""
    models_dir = Path(models_dir)
    found = find_whisper_model(name, models_dir)
    if found is not None:
        return found
    models_dir.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    watcher = None
    if on_progress is not None:
        on_progress(None)
        repo = whisper_repo_id(name)
        watcher = threading.Thread(target=_watch_download, args=(repo, models_dir, on_progress, stop), daemon=True)
        watcher.start()
    try:
        from faster_whisper.utils import download_model

        return Path(download_model(name, cache_dir=str(models_dir)))
    except Exception as e:
        text = " ".join(str(e).split())[:300] or type(e).__name__
        raise ModelDownloadError(f"{name}: {text}") from e
    finally:
        stop.set()
        if watcher is not None:
            watcher.join(timeout=2)


def _watch_download(repo: str | None, models_dir: Path, on_progress: ProgressFn, stop: threading.Event) -> None:
    """Report the download as a fraction by comparing the cache folder's size with the size Hugging Face states."""
    total = 0
    if repo:
        try:
            from huggingface_hub import HfApi

            info = HfApi().model_info(repo, files_metadata=True)
            total = sum(int(s.size or 0) for s in info.siblings or [])
        except Exception:
            total = 0
    if total <= 0:
        return
    start = _folder_bytes(models_dir)
    while not stop.wait(0.5):
        done = _folder_bytes(models_dir) - start
        on_progress(max(0.0, min(0.99, done / total)))


def diarization_models_present(models_dir: Path, segmentation_url: str, embedding_url: str) -> bool:
    seg, emb = job_script.diarization_model_paths(str(models_dir), segmentation_url, embedding_url)
    return os.path.isfile(seg) and os.path.isfile(emb)


def ensure_diarization_models(models_dir: Path, segmentation_url: str, embedding_url: str) -> tuple[Path, Path]:
    """Download the two speaker models (36 MB together) if missing. Raises ModelDownloadError."""
    try:
        seg, emb = job_script.ensure_diarization_models(str(models_dir), segmentation_url, embedding_url)
    except job_script.JobError as e:
        raise ModelDownloadError(e.message or str(e)) from e
    return Path(seg), Path(emb)
