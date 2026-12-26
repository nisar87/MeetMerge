"""Long meetings on a remote GPU: cutting, matching the speakers, joining, and going on after a failed part."""
from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import fake_gpu
from test_remote_engine import engine_for, fake, request_for, run  # noqa: F401  (fake is a fixture)
from meetmerge.contracts import types as T
from meetmerge.contracts.engines import EngineError
from meetmerge.contracts.types import Segment, StreamKind, TranscriptResult, Word
from meetmerge.transcription import job_script, long_meetings as lm
from meetmerge.transcription.queue import JobQueue
from meetmerge.transcription.testing import run_queue_until

RATE = 16000


def noise(seconds: float, quiet: list[tuple[float, float]] = (), seed: int = 1) -> np.ndarray:
    x = np.random.default_rng(seed).integers(-6000, 6000, int(seconds * RATE)).astype(np.int16)
    for a, b in quiet:
        x[int(a * RATE): int(b * RATE)] //= 600
    return x


def write(path: Path, data: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), data, RATE, subtype="PCM_16")
    return path


# ----------------------------------------------------------------------------- cutting


def test_part_length_follows_the_time_limit_unless_the_user_chose_one():
    assert lm.part_length_ms(60, 0) == 45 * 60_000
    assert lm.part_length_ms(120, 0) == 90 * 60_000
    assert lm.part_length_ms(60, 20) == 20 * 60_000


def test_cuts_are_at_moments_quiet_in_both_streams_and_nothing_is_lost(tmp_path):
    # At 58 s only the system stream is quiet, at 62 s both are.
    system = write(tmp_path / "system.flac", noise(120.4, [(57, 59), (61, 63)]))
    mic = write(tmp_path / "mic.flac", noise(119.0, [(61, 63)], seed=2))
    parts = lm.plan_parts([system, mic], 70_000)
    assert len(parts) == 2 and parts[0][0] == 0 and parts[1][1] == 120_400 and parts[0][1] == parts[1][0]
    assert 61_300 <= parts[0][1] <= 62_700
    for src in (system, mic):
        pieces = []
        for i, (a, b) in enumerate(parts):
            assert lm.write_slice(src, tmp_path / "cut.flac", a, b, last=i == len(parts) - 1)
            pieces.append(sf.read(str(tmp_path / "cut.flac"), dtype="int16")[0])
        assert np.array_equal(np.concatenate(pieces), sf.read(str(src), dtype="int16")[0])  # every sample, once


def test_parts_never_reach_the_limit_and_short_meetings_stay_whole(tmp_path):
    system = write(tmp_path / "system.flac", noise(300))
    assert lm.plan_parts([system], 300_000) == [(0, 300_000)]
    parts = lm.plan_parts([system], 100_000)
    assert len(parts) == 3 and all(b - a < 100_000 * 4 / 3 for a, b in parts)


def test_a_stream_that_ended_early_is_left_out_of_later_parts(tmp_path):
    mic = write(tmp_path / "mic.flac", noise(10))
    assert lm.write_slice(mic, tmp_path / "a.flac", 5_000, 20_000)
    assert sf.info(str(tmp_path / "a.flac")).frames == 5 * RATE
    assert not lm.write_slice(mic, tmp_path / "b.flac", 10_000, 20_000)


# ----------------------------------------------------------------------------- speakers and joining


def part(segments: list[tuple[int, str, str]], voices: dict[str, list[float]] | None, **stats) -> TranscriptResult:
    segs = tuple(Segment(at, at + 500, who, StreamKind.MIC if who == "me" else StreamKind.SYSTEM, text, (Word(at, at + 500, text, 0.9),))
                 for at, who, text in segments)
    if voices is not None:
        stats["speaker_profiles"] = {k: {"seconds": 30.0, "vector": v} for k, v in voices.items()}
    return TranscriptResult(1, "remote", "large-v3", "en", 10_000, True, segs, tuple(dict.fromkeys(s.speaker for s in segs)),
                            {"seconds": 5.0, "audio_seconds": 10.0, **stats})


ANNA, BEN, CARL = [1.0, 0.1, 0.0], [0.0, 1.0, 0.1], [0.1, 0.0, 1.0]


def merge(parts, **kw):
    return lm.merge_results(parts, [i * 10_000 for i in range(len(parts))], duration_ms=30_000, min_similarity=0.5, **kw)


def test_the_same_voice_keeps_its_name_in_every_part():
    r = merge([part([(0, "S1", "a1"), (1000, "S2", "b1"), (2000, "me", "m")], {"S1": ANNA, "S2": BEN}),
               part([(0, "S1", "b2"), (1000, "S2", "a2"), (2000, "S3", "c2")], {"S1": BEN, "S2": [0.9, 0.3, 0.1], "S3": CARL}),
               part([(0, "S1", "c3"), (1000, "S2", "b3")], {"S1": CARL, "S2": BEN})])
    assert [(s.start_ms, s.speaker, s.text) for s in r.segments] == [
        (0, "S1", "a1"), (1000, "S2", "b1"), (2000, "me", "m"), (10_000, "S2", "b2"), (11_000, "S1", "a2"), (12_000, "S3", "c2"),
        (20_000, "S3", "c3"), (21_000, "S2", "b3")]
    assert r.segments[3].words[0].start_ms == 10_000
    assert r.speakers == ("me", "S1", "S2", "S3") and r.duration_ms == 30_000 and r.diarized
    assert r.stats["parts"] == 3 and r.stats["seconds"] == 15.0
    assert "speaker_profiles" not in r.stats  # a voice profile is personal: it does not go into the stored transcript


def test_two_people_of_one_part_are_never_joined_by_themselves():
    r = merge([part([(0, "S1", "x"), (1000, "S2", "y")], {"S1": ANNA, "S2": [0.95, 0.2, 0.0]}), part([(0, "S1", "z")], {"S1": ANNA})])
    assert [s.speaker for s in r.segments] == ["S1", "S2", "S1"]


def test_without_a_voice_profile_nobody_is_guessed_but_a_fixed_number_is_kept():
    parts = [part([(0, "S1", "x"), (1000, "S2", "y")], {"S1": ANNA, "S2": BEN}), part([(0, "S1", "z")], None)]
    assert [s.speaker for s in merge(parts).segments] == ["S1", "S2", "S3"]
    assert len(merge(parts, max_speakers=2).speakers) == 2
    split = [part([(0, "S1", "x"), (1000, "S2", "y"), (2000, "S3", "w")], {"S1": ANNA, "S2": BEN, "S3": [0.9, 0.2, 0.1]})] * 2
    assert [s.speaker for s in merge(split, max_speakers=2).segments] == ["S1", "S2", "S1"] * 2


def test_a_part_without_speaker_separation_or_speech_is_still_joined():
    silent = dataclasses.replace(part([], None), language=None, diarized=False)
    r = merge([silent, part([(0, "others", "x")], None, diarization_error="no model"), part([(0, "S1", "y")], {"S1": ANNA})])
    assert [(s.start_ms, s.speaker) for s in r.segments] == [(10_000, "others"), (20_000, "S1")]
    assert r.stats["diarization_error"] == "part 2: no model" and r.language == "en"


def test_overlapping_speech_is_not_used_for_a_voice_profile():
    assert job_script.clear_turns([(0, 4, "a"), (3, 6, "b"), (6, 7, "b"), (9, 10, "a")]) == [(0, 3, "a"), (4, 7, "b"), (9, 10, "a")]


# ----------------------------------------------------------------------------- the engine, with the fake tool


def long_meeting(make_meeting, repo, seconds: float = 100.0) -> int:
    mid = make_meeting()
    folder = Path(repo.get_meeting(mid).audio_dir)
    write(folder / "system.flac", noise(seconds))
    write(folder / "mic.flac", noise(seconds, seed=3))
    return mid


def runs(folder: Path) -> list[dict]:
    import json

    return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob("run_*.json"))]


def test_a_long_meeting_goes_as_several_jobs_and_comes_back_as_one_transcript(fake, paths, repo, make_meeting):  # noqa: F811
    s, folder = fake
    mid = long_meeting(make_meeting, repo)
    engine = engine_for(s, paths)
    engine.part_ms = 40_000
    request = dataclasses.replace(request_for(paths, repo, mid), duration_ms=100_000)
    before = {p.name: p.read_bytes() for p in Path(repo.get_meeting(mid).audio_dir).iterdir()}
    result, progress = run(engine, request)
    seen = runs(folder)
    assert len(seen) == 3
    assert sum(r["seconds"]["system"] for r in seen) == pytest.approx(100.0) and max(r["seconds"]["system"] for r in seen) <= 40.0
    allowed = ("job.py", "params.json", "system.flac", "mic.flac")
    for r in seen:
        assert all(n.split(".part")[0] in allowed for n in r["cwd_files"])
        assert r["minutes"] == "45"  # every job keeps the time limit
    # Anna and Ben swap their raw numbers in the second job; the joined transcript names them alike.
    texts = [(x.speaker, x.text) for x in result.segments if x.stream == StreamKind.SYSTEM]
    assert texts == [("S1", "Hello there."), ("S2", "Hi Anna."), ("S2", "Hello there."), ("S1", "Hi Anna."), ("S1", "Hello there."), ("S2", "Hi Anna.")]
    assert result.speakers == ("me", "S1", "S2") and result.duration_ms == 100_000
    assert [x.start_ms for x in result.segments] == sorted(x.start_ms for x in result.segments) and result.segments[-1].start_ms > 60_000
    fractions = [p.fraction for p in progress if p.fraction is not None]
    assert fractions == sorted(fractions) and fractions[-1] <= 1.0
    work = Path(request.work_dir)
    assert not [f for f in work.rglob("*") if ".flac" in f.name]  # no second copy of the audio stays behind
    assert {p.name: p.read_bytes() for p in Path(repo.get_meeting(mid).audio_dir).iterdir()} == before


def test_a_retry_repeats_only_the_missing_parts(fake, paths, repo, make_meeting, monkeypatch):  # noqa: F811
    s, folder = fake
    engine = engine_for(s, paths)
    engine.part_ms = 40_000
    request = request_for(paths, repo, long_meeting(make_meeting, repo))
    monkeypatch.setenv("FAKE_GPU_FAIL_RUN", "2:no_gpu")
    with pytest.raises(EngineError) as e:
        run(engine, request)
    assert e.value.reason == T.ReasonCode.NO_GPU and len(runs(folder)) == 2
    result, _ = run(engine, request)
    assert len(runs(folder)) == 4  # part 1 was not sent again
    assert result.stats["parts"] == 3
    run(engine, dataclasses.replace(request, language="de"))
    assert len(runs(folder)) == 7  # other settings: nothing old is used


def test_cancel_between_two_parts_stops_the_rest(fake, paths, repo, make_meeting):  # noqa: F811
    s, folder = fake
    engine = engine_for(s, paths)
    engine.part_ms = 40_000
    request = request_for(paths, repo, long_meeting(make_meeting, repo))
    with pytest.raises(EngineError) as e:
        run(engine, request, cancelled=lambda: lm._done_file(Path(request.work_dir), 0).exists())
    assert e.value.reason == T.ReasonCode.CANCELLED and len(runs(folder)) == 1


def test_a_finished_part_gives_the_job_its_tries_back(fake, paths, repo, store, make_meeting, monkeypatch):  # noqa: F811
    s, folder = fake
    s.transcription.max_attempts = 1
    s.transcription.after_retries = "wait"
    s.engine.remote.part_minutes = 1  # the smallest part
    store.save(s)
    mid = long_meeting(make_meeting, repo, 100.0)
    monkeypatch.setenv("FAKE_GPU_FAIL_RUN", "2:no_gpu")
    queue = JobQueue(paths, repo, store)
    job = queue.enqueue(mid)
    run_queue_until(queue, lambda: repo.get_job(job.id).state in (T.JobState.RETRY_WAIT, T.JobState.FAILED, T.JobState.DONE), timeout_s=40)
    assert repo.get_job(job.id).state == T.JobState.RETRY_WAIT  # one try only, but part 1 was finished
    queue.retry_now(job.id)
    run_queue_until(queue, lambda: repo.get_job(job.id).state in (T.JobState.FAILED, T.JobState.DONE), timeout_s=40)
    assert repo.get_job(job.id).state == T.JobState.DONE and len(runs(folder)) == 3
    assert not paths.job_dir(job.id).exists()  # the kept parts are gone


# ----------------------------------------------------------------------------- the real job script with real models

CACHE = Path(__file__).resolve().parents[2] / ".tmp" / "models"


@pytest.mark.slow
def test_real_models_recognise_the_same_people_in_both_parts(fake, paths, tmp_path, monkeypatch, capsys):  # noqa: F811
    """Whisper `tiny` and the real speaker models, on this PC, through the command line and the real job.py. In the second
    part another person speaks first, and a third person joins (the first voice made deeper)."""
    from meetmerge.contracts.engines import TranscriptionRequest
    from meetmerge.transcription.sample import sample_path

    s, folder = fake
    whisper = CACHE / "hf" / "hub" / "models--Systran--faster-whisper-tiny"
    seg_src, emb_src = CACHE / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx", CACHE / "campplus_en.onnx"
    for needed in (whisper, seg_src, emb_src):
        if not needed.exists():
            pytest.skip(f"test model not found: {needed}")
    models = tmp_path / "models"
    shutil.copytree(whisper, models / whisper.name)
    seg_dst, emb_dst = job_script.diarization_model_paths(str(models), s.diarization.segmentation_url, s.diarization.embedding_url)
    Path(seg_dst).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(seg_src, seg_dst)
    shutil.copyfile(emb_src, emb_dst)
    monkeypatch.setenv("FAKE_GPU_MODE", "real")
    monkeypatch.setenv("FAKE_GPU_MODELS", str(models))

    x, rate = sf.read(str(sample_path()), dtype="float32")
    first, second = x[: int(5.9 * rate)], x[int(5.9 * rate):]
    third = np.interp(np.arange(0, len(first), 0.78), np.arange(len(first)), first).astype(np.float32)
    pause = np.zeros(rate, dtype=np.float32)
    order = [("A", first), ("B", second)] * 2 + [("B", second), ("C", third), ("A", first), ("C", third), ("B", second)]
    spoken, at, chunks = [], 0.0, []
    for who, voice in order:
        spoken.append((at, at + len(voice) / rate, who))
        chunks += [voice, pause]
        at += (len(voice) + len(pause)) / rate
    audio = tmp_path / "meeting.flac"
    sf.write(str(audio), np.concatenate(chunks), rate, subtype="PCM_16")
    engine = engine_for(s, paths)
    engine.part_ms = int(at * 1000 * 0.55)
    request = TranscriptionRequest(job_id=9, meeting_uid="long", system_audio=audio, mic_audio=None, duration_ms=int(at * 1000),
                                   work_dir=paths.job_dir(9), models_dir=paths.models_dir, model="tiny", language="en", diarize=True, max_speakers=0)
    kept = {}
    original = lm.merge_results
    monkeypatch.setattr(lm, "merge_results", lambda parts, *a, **k: kept.update(parts=parts) or original(parts, *a, **k))
    result, _ = run(engine, request)

    assert all("speaker_profiles" in p.stats for p in kept["parts"]), [p.stats for p in kept["parts"]]
    lines = []
    for i, p in enumerate(kept["parts"]):
        for name, v in p.stats["speaker_profiles"].items():
            lines.append((f"part {i + 1} {name}", v["vector"]))
    with capsys.disabled():
        print(f"\n[slow] {at:.0f} s of audio in {len(runs(folder))} jobs; speakers {result.speakers}; {result.stats}")
        for a, va in lines:
            print(f"[slow]   {a}: " + "  ".join(f"{sum(p * q for p, q in zip(va, vb)):5.2f}" for _b, vb in lines))
        for seg in result.segments:
            print(f"[slow]   {seg.start_ms / 1000:6.1f} {seg.speaker}  {seg.text}")
    assert len(runs(folder)) == 2
    names: dict[str, dict[str, int]] = {}
    for seg in result.segments:
        for w in seg.words:
            mid = (w.start_ms + w.end_ms) / 2000
            who = next((n for a, b, n in spoken if a <= mid <= b), None)
            if who:
                names.setdefault(who, {}).setdefault(seg.speaker, 0)
                names[who][seg.speaker] += 1
    main = {who: max(c, key=c.get) for who, c in names.items()}
    assert set(main) == {"A", "B", "C"} and len(set(main.values())) == 3 and len(result.speakers) == 3, names
    assert all(c[main[who]] >= 0.85 * sum(c.values()) for who, c in names.items()), names


def test_echo_lines_of_all_parts_are_added_up():
    r = merge([part([(0, "S1", "x")], None, echo_lines=2), part([(0, "S1", "y")], None), part([(0, "S1", "z")], None, echo_lines=3)])
    assert r.stats["echo_lines"] == 5
    assert "echo_lines" not in merge([part([(0, "S1", "x")], None)] * 2).stats


def test_different_voices_in_two_parts_stay_two_people_with_the_standard_settings():
    """The speaker setting inside one recording is loose. Between parts whole voice profiles are compared: that stays strict."""
    parts = [part([(0, "S1", "a")], {"S1": [1.0, 0.0, 0.0]}), part([(0, "S1", "b")], {"S1": [0.4, 0.9165, 0.0]})]  # similarity 0.4
    assert lm.merge_results(parts, [0, 10_000], duration_ms=20_000).speakers == ("S1", "S2")
