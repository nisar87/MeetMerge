"""The one test that runs the real models (TR-3, TR-5): Whisper `tiny` plus speaker separation on the bundled
sample, on the CPU, through the real LocalEngine. Marked slow: run with `uv run pytest tests/transcription -m slow -s`.

It needs the test models that the spikes left in <project>/.tmp/models (no network is used); it is skipped
with a clear message when they are not there."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

from meetmerge.contracts import types as T
from meetmerge.contracts.engines import TranscriptionRequest
from meetmerge.transcription import job_script
from meetmerge.transcription.local_engine import LocalEngine
from meetmerge.transcription.sample import sample_duration_ms, sample_path

PROJECT = Path(__file__).resolve().parents[2]
CACHE = PROJECT / ".tmp" / "models"


@pytest.mark.slow
def test_tiny_model_and_speaker_separation_on_the_bundled_sample(paths, store, capsys):
    whisper = CACHE / "hf" / "hub" / "models--Systran--faster-whisper-tiny"
    seg_src = CACHE / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
    emb_src = CACHE / "campplus_en.onnx"
    for needed in (whisper, seg_src, emb_src):
        if not needed.exists():
            pytest.skip(f"test model not found: {needed}")
    settings = store.load()
    settings.engine.local.model = "tiny"
    settings.engine.local.device = "cpu"
    # put the cached models where the app expects them inside this test's data folder (no download)
    shutil.copytree(whisper, paths.models_dir / whisper.name)
    seg_dst, emb_dst = job_script.diarization_model_paths(str(paths.models_dir), settings.diarization.segmentation_url, settings.diarization.embedding_url)
    Path(seg_dst).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(seg_src, seg_dst)
    shutil.copyfile(emb_src, emb_dst)

    engine = LocalEngine(settings, paths)
    sample_before = sample_path().read_bytes()
    request = TranscriptionRequest(
        job_id=1, meeting_uid="sample", system_audio=sample_path(), mic_audio=None, duration_ms=sample_duration_ms(),
        work_dir=paths.job_dir(1), models_dir=paths.models_dir, model="tiny", language="en", diarize=True, max_speakers=0,
    )
    progress = []
    started = time.monotonic()
    result = engine.transcribe(request, progress.append, lambda: False)
    seconds = time.monotonic() - started

    text = " ".join(s.text for s in result.segments).lower()
    with capsys.disabled():
        print(f"\n[slow] tiny + speaker separation on {sample_duration_ms() / 1000:.1f} s of audio: {seconds:.1f} s "
              f"(device {result.stats.get('device')}, {result.stats.get('compute_type')}); speakers {list(result.speakers)}; diarized {result.diarized}")
        for s in result.segments:
            print(f"[slow]   {s.start_ms / 1000:6.2f}-{s.end_ms / 1000:6.2f} {s.speaker:>3}  {s.text}")
        if result.stats.get("diarization_error"):
            print(f"[slow]   diarization error: {result.stats['diarization_error']}")
    assert result.engine == "local" and result.model == "tiny" and result.language == "en"
    assert result.segments and len(text.split()) >= 10, text
    assert all(s.stream == T.StreamKind.SYSTEM and s.words for s in result.segments)  # word times (TR-10)
    assert all(0 <= s.start_ms <= s.end_ms <= sample_duration_ms() + 500 for s in result.segments)
    assert result.diarized and "diarization_error" not in result.stats
    assert set(result.speakers) == {"S1", "S2"}, result.speakers  # the sample has two voices
    assert result.stats["device"] == "cpu" and result.stats["compute_type"] == "int8"
    stages = [p.stage for p in progress]
    assert T.JobStage.TRANSCRIBING in stages and T.JobStage.DIARIZING in stages
    assert sample_path().read_bytes() == sample_before
    assert seconds < 300
