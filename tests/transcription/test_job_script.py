"""The self-contained pipeline: speaker assignment, merging, result format, failure handling.
Whisper and the speaker models are replaced by stub functions here; the real ones run in the slow test."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from transcription_helpers import write_tone
from meetmerge.contracts.engines import JobParams, result_from_json
from meetmerge.contracts.types import StreamKind
from meetmerge.transcription import job_script

SCRIPT = Path(job_script.__file__)


def w(start, end, text, prob=0.9):
    return {"start": start, "end": end, "text": text, "prob": prob}


def seg(start, end, text, words=None):
    return {"start": start, "end": end, "text": text, "words": words or []}


def params(**over):
    p = dict(schema_version=1, engine="local", model="tiny", compute_type="int8", device="cpu", language="auto", beam_size=5, vad_filter=True,
             word_timestamps=True, vocabulary=[], diarize=True, max_speakers=0, cluster_threshold=0.5, min_duration_on=0.3, min_duration_off=0.5,
             segmentation_url="https://example.invalid/seg.tar.bz2", embedding_url="https://example.invalid/emb.onnx",
             system_file="system.flac", mic_file="mic.flac", duration_ms=10000, cpu_threads=2,
             speaker_profiles=False)
    p.update(over)
    return p


# ----------------------------------------------------------------------------- it really is self-contained


def test_job_script_imports_nothing_from_the_app_and_only_allowed_modules():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    allowed_third_party = {"numpy", "soundfile", "faster_whisper", "sherpa_onnx", "ctranslate2", "soxr", "scipy"}
    stdlib = set(sys.stdlib_module_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import in job_script.py"
            names = [node.module or ""]
        else:
            continue
        for name in names:
            top = name.split(".")[0]
            assert top != "meetmerge"
            assert top in stdlib or top in allowed_third_party, f"unexpected import {name}"
            assert top not in ("winreg", "msvcrt", "_winapi"), "Windows-only module"
    text = SCRIPT.read_text(encoding="utf-8")
    for forbidden in ("C:\\\\", "C:/", "HF_TOKEN", "use_auth_token", "api_key", "Authorization"):
        assert forbidden not in text, forbidden
    assert set(f.name for f in __import__("dataclasses").fields(JobParams)) == set(params())  # the stub params cover the contract


def test_job_script_runs_as_a_plain_file_outside_the_package(tmp_path_factory, mr_home):
    """As on the remote machine: python job.py in a folder with params.json. A missing audio file must give
    status.json with ok=false and exit code 1 (no model is needed to get that far)."""
    job_dir = mr_home / "remote-sim"
    job_dir.mkdir()
    (job_dir / "job.py").write_bytes(SCRIPT.read_bytes())
    (job_dir / "params.json").write_text(json.dumps(params(mic_file=None)), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", "job.py"], cwd=job_dir, capture_output=True, text=True, timeout=120)
    assert r.returncode == 1
    status = json.loads((job_dir / "out" / "status.json").read_text(encoding="utf-8"))
    assert status["ok"] is False and status["error_code"] == "audio_read" and "system.flac" in status["error"]
    assert r.stdout.startswith('MRJOB {"stage": "preparing"}')
    assert not (job_dir / "out" / "result.json").exists()
    empty = mr_home / "nothing-here"
    empty.mkdir()
    r = subprocess.run([sys.executable, "-I", str(job_dir / "job.py")], cwd=empty, capture_output=True, text=True, timeout=120,
                       env={**__import__("os").environ, "MRJOB_DIR": ""})
    assert r.returncode == 1 and "params.json was not found" in r.stderr


# ----------------------------------------------------------------------------- speaker assignment


def test_each_word_goes_to_the_turn_that_covers_its_middle_and_segments_split_on_a_change():
    words = [w(0.0, 0.4, " Hello"), w(0.4, 0.9, " there."), w(1.1, 1.5, " Hi"), w(1.5, 2.0, " Anna."), w(2.2, 2.6, " How"), w(2.6, 3.0, " are"), w(3.0, 3.4, " you?")]
    turns = [(0.0, 1.0, 7), (1.0, 2.1, 3), (2.1, 3.5, 7)]
    out = job_script.assign_speakers([seg(0.0, 3.4, "Hello there. Hi Anna. How are you?", words)], turns)
    assert [(s["speaker"], s["text"], s["start"], s["end"]) for s in out] == [
        (7, "Hello there.", 0.0, 0.9), (3, "Hi Anna.", 1.1, 2.0), (7, "How are you?", 2.2, 3.4)]
    assert [len(s["words"]) for s in out] == [2, 2, 3]
    job_script.number_speakers(out)
    assert [s["speaker"] for s in out] == ["S1", "S2", "S1"]  # numbered by first appearance, not by the raw id


def test_word_on_a_boundary_uses_its_middle():
    out = job_script.assign_speakers([seg(0, 2, "a b", [w(0.0, 0.8, " a"), w(0.8, 1.6, " b")])], [(0.0, 1.0, 0), (1.0, 2.0, 1)])
    assert [s["speaker"] for s in out] == [0, 1]  # middle of 'b' is 1.2 s: second turn


def test_single_stray_word_between_two_words_of_another_speaker_is_smoothed():
    words = [w(0.0, 0.5, " one"), w(0.5, 1.0, " two"), w(1.0, 1.2, " three"), w(1.2, 1.8, " four"), w(1.8, 2.4, " five")]
    turns = [(0.0, 1.0, 0), (1.0, 1.2, 1), (1.2, 2.5, 0)]
    out = job_script.assign_speakers([seg(0.0, 2.4, "one two three four five", words)], turns)
    assert len(out) == 1 and out[0]["speaker"] == 0 and out[0]["text"] == "one two three four five"


def test_word_outside_every_turn_goes_to_the_nearest_turn():
    words = [w(0.0, 0.4, " early"), w(5.0, 5.4, " middle"), w(9.6, 9.9, " late")]
    turns = [(1.0, 4.0, 0), (6.0, 9.0, 1)]
    out = job_script.assign_speakers([seg(0.0, 0.4, "early", words[:1]), seg(5.0, 5.4, "middle", words[1:2]), seg(9.6, 9.9, "late", words[2:])], turns)
    assert [s["speaker"] for s in out] == [0, 1, 1]  # 5.2 s is 1.2 s after turn 0 and 0.8 s before turn 1


def test_segment_without_word_times_goes_to_the_speaker_with_most_overlap():
    turns = [(0.0, 1.0, 0), (1.0, 4.0, 1)]
    out = job_script.assign_speakers([seg(0.5, 3.0, "no words here"), seg(10.0, 11.0, "far away")], turns)
    assert [s["speaker"] for s in out] == [1, 1] and out[0]["text"] == "no words here" and out[0]["words"] == []


def test_no_turns_means_no_speaker():
    out = job_script.assign_speakers([seg(0, 1, "x", [w(0, 1, " x")])], [])
    assert out[0]["speaker"] is None


# ----------------------------------------------------------------------------- merging and the result format


def test_build_result_merges_streams_by_time_and_follows_the_contract():
    system = [seg(1.2, 4.8, "Good morning everyone.", [w(1.2, 1.5, " Good", 0.98), w(1.5, 2.0, " morning"), w(2.0, 4.8, " everyone.")]),
              seg(6.5, 9.0, "Shall we start?", [w(6.5, 7.0, " Shall"), w(7.0, 8.0, " we"), w(8.0, 9.0, " start?")])]
    mic = [seg(5.1, 6.0, " Morning. ", [w(5.1, 6.0, " Morning.")]), seg(0.2, 0.9, "Testing.")]
    turns = [(1.0, 5.0, 4), (6.0, 9.5, 2)]
    d = job_script.build_result(params(engine="remote", model="large-v3", duration_ms=9500), system, mic, turns, True, "en", {"seconds": 1.0})
    r = result_from_json(json.dumps(d))  # the contract's own validator accepts it
    assert [(s.start_ms, s.speaker, s.stream, s.text) for s in r.segments] == [
        (200, "me", StreamKind.MIC, "Testing."), (1200, "S1", StreamKind.SYSTEM, "Good morning everyone."),
        (5100, "me", StreamKind.MIC, "Morning."), (6500, "S2", StreamKind.SYSTEM, "Shall we start?")]
    assert r.speakers == ("me", "S1", "S2") and r.diarized and r.engine == "remote" and r.model == "large-v3" and r.language == "en"
    assert r.duration_ms == 9500 and r.stats == {"seconds": 1.0}
    first = r.segments[1]
    assert first.end_ms == 4800 and [(x.start_ms, x.end_ms, x.text, x.prob) for x in first.words][0] == (1200, 1500, "Good", 0.98)
    assert all(x.text == x.text.strip() for s in r.segments for x in s.words)  # trimmed
    assert r.segments[0].words == ()  # word times are optional (TR-10)


def test_build_result_without_separation_uses_others_and_drops_empty_lines():
    system = [seg(0.0, 1.0, "One."), seg(2.0, 3.0, "   "), seg(4.0, 5.0, "Two.")]
    d = job_script.build_result(params(diarize=False), system, [], None, False, None, {})
    r = result_from_json(json.dumps(d))
    assert [(s.speaker, s.text) for s in r.segments] == [("others", "One."), ("others", "Two.")]
    assert r.speakers == ("others",) and r.diarized is False and r.language is None
    d = job_script.build_result(params(), [], [seg(0, 1, "Only me.")], None, False, "ur", {})
    assert result_from_json(json.dumps(d)).speakers == ("me",) and d["diarized"] is False
    assert result_from_json(json.dumps(job_script.build_result(params(), [], [], None, False, None, {}))).segments == ()


def test_segments_with_the_same_start_keep_a_stable_order_and_bad_times_are_repaired():
    d = job_script.build_result(params(diarize=False), [seg(1.0, 0.5, "end before start"), seg(-0.2, 0.3, "negative start")],
                                [seg(1.0, 2.0, "me at the same time")], None, False, "en", {})
    r = result_from_json(json.dumps(d))
    assert [(s.start_ms, s.end_ms, s.stream.value) for s in r.segments] == [(0, 300, "system"), (1000, 1000, "system"), (1000, 2000, "mic")]


# ----------------------------------------------------------------------------- run() with stub models


@pytest.fixture
def job_dir(mr_home):
    d = mr_home / "job"
    write_tone(d / "system.flac", 4.0)
    write_tone(d / "mic.flac", 4.0)
    return d


def stub_transcribe(audio, stream, p, on_fraction):
    assert audio.dtype == np.float32 and audio.ndim == 1 and len(audio) == 4 * 16000
    on_fraction(0.5)
    on_fraction(1.0)
    if stream == "system":
        return [seg(0.5, 3.5, "Hello there. Hi Anna.", [w(0.5, 1.0, " Hello"), w(1.0, 1.8, " there."), w(2.2, 2.8, " Hi"), w(2.8, 3.5, " Anna.")])], "en"
    return [seg(1.9, 2.1, "Yes.", [w(1.9, 2.1, " Yes.")])], "de"


def test_run_writes_result_and_status_and_reports_progress(job_dir):
    seen = []
    result = job_script.run(params(duration_ms=4000), str(job_dir), str(job_dir / "out"), lambda stage, f: seen.append((stage, f)),
                            transcribe_fn=stub_transcribe, diarize_fn=lambda audio, p: [(0.0, 2.0, 1), (2.0, 4.0, 0)])
    on_disk = (job_dir / "out" / "result.json").read_text(encoding="utf-8")
    r = result_from_json(on_disk)
    assert json.loads(on_disk) == result
    assert [(s.speaker, s.text, s.stream.value) for s in r.segments] == [("S1", "Hello there.", "system"), ("me", "Yes.", "mic"), ("S2", "Hi Anna.", "system")]
    assert r.speakers == ("me", "S1", "S2") and r.diarized and r.language == "en"  # language of the system stream
    assert r.stats["audio_seconds"] == 4.0 and "seconds" in r.stats and "diarization_error" not in r.stats
    status = json.loads((job_dir / "out" / "status.json").read_text(encoding="utf-8"))
    assert status["ok"] is True and status["error_code"] == "" and status["error"] == ""
    stages = [s for s, _ in seen]
    assert stages[0] == "preparing" and stages[-1] == "done" and "diarizing" in stages
    fractions = [f for s, f in seen if s == "transcribing"]
    assert fractions == sorted(fractions) and fractions[0] == 0.0 and 0.8 < fractions[-1] <= 0.85  # the rest is for finding speakers
    assert sorted(p.name for p in job_dir.iterdir()) == ["mic.flac", "out", "system.flac"]  # nothing else is written next to the audio


def test_run_when_speaker_separation_fails_still_gives_a_transcript(job_dir):
    def broken(audio, p):
        raise RuntimeError("model file is damaged")

    r = result_from_json(json.dumps(job_script.run(params(), str(job_dir), str(job_dir / "out"), transcribe_fn=stub_transcribe, diarize_fn=broken)))
    assert [s.speaker for s in r.segments] == ["others", "me"] and r.diarized is False and r.speakers == ("me", "others")
    assert "damaged" in r.stats["diarization_error"]
    assert json.loads((job_dir / "out" / "status.json").read_text())["ok"] is True
    r = result_from_json(json.dumps(job_script.run(params(), str(job_dir), str(job_dir / "out"), transcribe_fn=stub_transcribe, diarize_fn=lambda a, p: [])))
    assert r.diarized is False and r.stats["diarization_error"]


def test_run_with_separation_off_one_stream_and_fixed_language(job_dir):
    called = []

    def transcribe(audio, stream, p, on_fraction):
        called.append((stream, p["language"]))
        return [seg(0.1, 1.0, "only the others")], "ur"

    def never(audio, p):
        raise AssertionError("diarization must not run")

    r = result_from_json(json.dumps(job_script.run(params(diarize=False, mic_file=None, language="ur"), str(job_dir), str(job_dir / "out"),
                                                   transcribe_fn=transcribe, diarize_fn=never)))
    assert called == [("system", "ur")] and [s.speaker for s in r.segments] == ["others"] and r.language == "ur"
    r = result_from_json(json.dumps(job_script.run(params(system_file=None), str(job_dir), str(job_dir / "out"), transcribe_fn=transcribe, diarize_fn=never)))
    assert [s.speaker for s in r.segments] == ["me"] and r.diarized is False  # mic only: nothing to separate


def test_run_resamples_and_mixes_to_16k_mono(job_dir):
    rate = 48000
    t = np.arange(rate * 2) / rate
    stereo = np.stack([0.2 * np.sin(2 * np.pi * 440 * t), np.zeros_like(t)], axis=1).astype(np.float32)
    sf.write(str(job_dir / "system.flac"), stereo, rate, subtype="PCM_16")
    got = {}

    def transcribe(audio, stream, p, on_fraction):
        got[stream] = audio
        return [], None

    job_script.run(params(mic_file=None, diarize=False), str(job_dir), str(job_dir / "out"), transcribe_fn=transcribe)
    assert abs(len(got["system"]) - 2 * 16000) <= 2 and got["system"].dtype == np.float32
    assert 0.05 < float(np.abs(got["system"]).max()) < 0.15  # two channels averaged: half of 0.2


def test_numpy_only_resampler_keeps_a_speech_band_tone_and_removes_what_cannot_be_kept(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_helpers(name, *a, **k):
        if name.split(".")[0] in ("soxr", "scipy"):
            raise ImportError(name)  # as on a machine that has only numpy
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_helpers)
    rate = 48000
    t = np.arange(rate) / rate
    low = job_script.resample((0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32), rate)
    high = job_script.resample((0.5 * np.sin(2 * np.pi * 15000 * t)).astype(np.float32), rate)
    assert len(low) == 16000 and 0.45 < float(np.abs(low[1000:-1000]).max()) < 0.55
    assert float(np.abs(high[1000:-1000]).max()) < 0.02  # 15 kHz cannot exist at 16 kHz: filtered out, not folded into the speech band
    same = np.ones(10, dtype=np.float32)
    assert job_script.resample(same, 16000) is same


def test_run_failures_write_status_and_raise_with_a_code(job_dir):
    out = job_dir / "out"
    with pytest.raises(job_script.JobError) as e:
        job_script.run(params(system_file="missing.flac"), str(job_dir), str(out), transcribe_fn=stub_transcribe)
    assert e.value.code == "audio_read"
    status = json.loads((out / "status.json").read_text())
    assert status["ok"] is False and status["error_code"] == "audio_read" and not (out / "result.json").exists()

    (job_dir / "system.flac").write_bytes(b"this is not audio")
    with pytest.raises(job_script.JobError) as e:
        job_script.run(params(), str(job_dir), str(out), transcribe_fn=stub_transcribe)
    assert e.value.code == "audio_read"

    write_tone(job_dir / "system.flac", 4.0)

    def oom(audio, stream, p, on_fraction):
        raise RuntimeError("CUDA failed with error out of memory")

    with pytest.raises(job_script.JobError) as e:
        job_script.run(params(), str(job_dir), str(out), transcribe_fn=oom)
    assert e.value.code == "out_of_memory" and json.loads((out / "status.json").read_text())["error_code"] == "out_of_memory"

    def boom(audio, stream, p, on_fraction):
        raise KeyError("surprise")

    with pytest.raises(job_script.JobError) as e:
        job_script.run(params(), str(job_dir), str(out), transcribe_fn=boom)
    assert e.value.code == "internal" and "KeyError" in json.loads((out / "status.json").read_text())["error"]
    with pytest.raises(job_script.JobError, match="no audio file"):
        job_script.run(params(system_file=None, mic_file=None), str(job_dir), str(out), transcribe_fn=stub_transcribe)
    with pytest.raises(job_script.JobError, match="schema_version"):
        job_script.run(params(schema_version=2), str(job_dir), str(out), transcribe_fn=stub_transcribe)


def test_a_stale_result_from_an_earlier_try_is_removed_before_a_new_run(job_dir):
    out = job_dir / "out"
    job_script.run(params(), str(job_dir), str(out), transcribe_fn=stub_transcribe, diarize_fn=lambda a, p: [(0, 4, 0)])
    assert (out / "result.json").exists()
    with pytest.raises(job_script.JobError):
        job_script.run(params(system_file="missing.flac"), str(job_dir), str(out), transcribe_fn=stub_transcribe)
    assert not (out / "result.json").exists()  # a failed run can never be mistaken for a good one


def test_run_can_be_cancelled(job_dir):
    calls = []

    def cancelled():
        calls.append(1)
        return len(calls) > 2

    with pytest.raises(job_script.JobCancelled):
        job_script.run(params(), str(job_dir), str(job_dir / "out"), transcribe_fn=stub_transcribe, is_cancelled=cancelled)
    assert not (job_dir / "out" / "result.json").exists()


def test_mixed_language_setting_is_passed_to_whisper_as_auto_detect(job_dir):
    """TR-11: 'auto' means language=None and no carry-over of text between windows."""
    class FakeModel:
        def transcribe(self, audio, **kw):
            self.kw = kw

            class Info:
                language = "ur"

            class S:
                start, end, text, words = 0.0, 1.0, " hello ", None

            return iter([S()]), Info()

    m = FakeModel()
    segs, lang = job_script.whisper_transcribe(m, np.zeros(16000, np.float32), params(language="auto", vocabulary=["Zanzibar", "Anna"]))
    assert m.kw["language"] is None and m.kw["condition_on_previous_text"] is False and m.kw["hotwords"] == "Zanzibar Anna"
    assert m.kw["vad_filter"] is True and m.kw["word_timestamps"] is True and m.kw["beam_size"] == 5
    assert segs == [{"start": 0.0, "end": 1.0, "text": "hello", "words": []}] and lang == "ur"
    job_script.whisper_transcribe(m, np.zeros(16000, np.float32), params(language="de"))
    assert m.kw["language"] == "de" and m.kw["hotwords"] is None


class LanguageModel:
    """Says what it hears from the loudness of the half minute it gets."""
    def __init__(self, heard):
        self.heard = heard

    def detect_language(self, audio):
        votes = self.heard[int(round(float(audio[0])))]
        return votes[0][0], votes[0][1], votes


@pytest.fixture
def all_is_speech(monkeypatch):
    import faster_whisper.vad as vad

    monkeypatch.setattr(vad, "get_speech_timestamps", lambda a: None)
    monkeypatch.setattr(vad, "collect_chunks", lambda a, c: ([a], []))


def half_minutes(*values):
    return np.concatenate([np.full(30 * 16000, v, np.float32) for v in values])


def test_an_unclear_start_does_not_decide_the_language_of_the_meeting(all_is_speech):
    m = LanguageModel({0: [("nl", 0.96), ("en", 0.03)], 1: [("en", 0.8), ("nl", 0.15)]})
    assert job_script.spoken_language(m, half_minutes(0, 1, 1, 1)) == "en"


def test_little_speech_in_the_microphone_takes_the_language_of_the_meeting(all_is_speech):
    m = LanguageModel({0: [("nl", 0.6), ("en", 0.3)], 1: [("ur", 0.9), ("en", 0.05)]})
    assert job_script.spoken_language(m, half_minutes(0), other="en") == "en"
    assert job_script.spoken_language(m, half_minutes(1, 1, 1), other="en") == "ur"  # clear and long: its own
    assert job_script.spoken_language(m, np.zeros(100, np.float32), other="en") == "en"


def test_when_the_language_check_fails_whisper_decides():
    assert job_script.spoken_language(object(), half_minutes(1)) is None


def test_speaker_model_download_refuses_plain_http_and_unsafe_archives(mr_home):
    with pytest.raises(job_script.JobError) as e:
        job_script.ensure_diarization_models(str(mr_home / "models"), "http://example.invalid/seg.tar.bz2", "https://example.invalid/e.onnx")
    assert e.value.code == "model_download" and "https" in e.value.message
    seg, emb = job_script.diarization_model_paths("M", "https://x/y/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2", "https://x/z/emb.onnx?download=1")
    assert Path(seg) == Path("M/diarization/sherpa-onnx-pyannote-segmentation-3-0/model.onnx") and Path(emb) == Path("M/diarization/emb.onnx")
    # models that are already there are used without any download
    base = mr_home / "models" / "diarization"
    (base / "seg").mkdir(parents=True)
    (base / "seg" / "model.onnx").write_bytes(b"x")
    (base / "emb.onnx").write_bytes(b"y")
    assert job_script.ensure_diarization_models(str(mr_home / "models"), "https://example.invalid/seg.tar.bz2", "https://example.invalid/emb.onnx") == (
        str(base / "seg" / "model.onnx"), str(base / "emb.onnx"))


# ----------------------------------------------------------------------------- the first word of a sentence placed in the silence before it


def _who_says(words, turns):
    out = job_script.assign_speakers([seg(words[0]["start"], words[-1]["end"], "x", words)], turns)
    return [(s["speaker"], s["text"]) for s in out]


REST = [w(28.91, 29.53, " that"), w(29.53, 29.73, " is"), w(29.73, 30.15, " fine.")]


def test_a_first_word_in_the_silence_goes_to_the_person_who_says_the_rest():
    turns = [(22.19, 26.39, "B"), (28.70, 33.54, "A")]  # times from the real T4 run of 25 December 2026
    before = [w(25.7, 26.14, " team.")]
    assert _who_says(before + [w(26.14, 27.24, " Yes,")] + REST, turns) == [("B", "team."), ("A", "Yes, that is fine.")]
    assert _who_says([w(26.14, 27.24, " Yes,")] + REST, turns) == [("A", "Yes, that is fine.")]


def test_a_word_said_by_the_first_person_stays_with_them():
    # B really says "But," and is interrupted: the word lies inside B's turn
    assert _who_says([w(25.0, 25.6, " team."), w(26.0, 26.3, " But,")] + REST, [(22.0, 26.4, "B"), (28.7, 33.0, "A")])[0] == ("B", "team. But,")
    turns = [(22.0, 26.0, "B"), (28.7, 33.0, "A")]
    # a complete short answer, and the last word of an unfinished sentence, are not first words of the next one
    assert _who_says([w(25.0, 25.6, " team."), w(26.1, 26.5, " Yes.")] + REST, turns)[0] == ("B", "team. Yes.")
    assert _who_says([w(25.0, 25.6, " the"), w(26.1, 26.5, " team")] + REST, turns)[0] == ("B", "the team")


# ----------------------------------------------------------------------------- loudspeaker echo (SP-6)


def spoken(start, text, step=0.4):
    words = text.split()
    return seg(start, start + step * len(words), text, [w(start + i * step, start + (i + 1) * step, " " + x) for i, x in enumerate(words)])


SYSTEM = [spoken(0.0, "Can we ship the export by the end of March?"), spoken(10.0, "Thanks. That helps a lot."), spoken(20.0, "Okay.")]


def texts(segments):
    return [s["text"] for s in segments]


def test_echo_lines_are_left_out_and_the_users_own_words_stay():
    mic = [spoken(0.15, "can we ship the export by the end of March"), spoken(6.0, "Yes, we can do that."), spoken(10.2, "Thanks, that helps a lot")]
    out, changed = job_script.remove_echo(SYSTEM, mic)
    assert texts(out) == ["Yes, we can do that."] and changed == 2


def test_own_words_inside_an_echo_line_become_a_line_of_their_own():
    line = spoken(0.1, "Can we ship the export by the end of March? I think April is safer.")
    out, changed = job_script.remove_echo(SYSTEM[:1], [line])
    assert texts(out) == ["I think April is safer."] and changed == 1 and out[0]["start"] > 3.9


def test_repeating_something_later_or_a_single_common_word_is_not_an_echo():
    mic = [spoken(5.0, "Ship the export by the end of March, yes."), spoken(20.1, "Okay.")]
    out, changed = job_script.remove_echo(SYSTEM, mic)
    assert out == mic and changed == 0


def test_a_single_word_is_an_echo_once_the_meeting_is_known_to_be_on_loudspeakers():
    system = SYSTEM + [spoken(30.0, "Let us look at the budget")]
    mic = [spoken(0.1, "Can we ship the export by the end of March?"), spoken(10.1, "Thanks. That helps a lot."), spoken(20.1, "Okay."),
           spoken(30.1, "Let us look at the budget"), spoken(25.0, "Okay.")]
    assert texts(job_script.remove_echo(system, mic)[0]) == ["Okay."]


def test_echo_without_word_times_and_the_count_in_the_result():
    system, mic = [seg(0.0, 4.0, "Can we ship the export by March?")], [seg(0.1, 4.1, "can we ship the export by March"), seg(6.0, 7.0, "Yes, sure.")]
    stats = {}
    r = job_script.build_result(params(), system, mic, None, False, "en", stats)
    assert [(s["speaker"], s["text"]) for s in r["segments"]] == [("others", "Can we ship the export by March?"), ("me", "Yes, sure.")]
    assert stats["echo_lines"] == 1


# ----------------------------------------------------------------------------- a GPU that fails after loading


def gpu_that_fails(monkeypatch):
    loaded = []

    def load(p, models_dir, model_path=None):
        device = "cpu" if p["device"] == "cpu" else "cuda"
        loaded.append(device)
        return device, device, "int8" if device == "cpu" else "float16"

    def transcribe(model, audio, p, on_fraction=None, is_cancelled=None):
        if model == "cuda":
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
        return [seg(0.0, 1.0, "Hello.", [w(0.0, 1.0, " Hello.")])], "en"

    monkeypatch.setattr(job_script, "load_whisper", load)
    monkeypatch.setattr(job_script, "whisper_transcribe", transcribe)
    monkeypatch.setattr(job_script, "_gpu_name", lambda: "GPU")
    return loaded


def test_a_gpu_error_while_transcribing_moves_the_work_to_the_cpu(job_dir, monkeypatch):
    loaded = gpu_that_fails(monkeypatch)
    r = job_script.run(params(device="auto", diarize=False), job_dir, job_dir / "out")
    assert loaded == ["cuda", "cpu"]  # once, not again for the second stream
    assert r["segments"] and r["stats"]["device"] == "cpu" and "cublas64_12" in r["stats"]["gpu_error"] and "gpu" not in r["stats"]


def test_a_gpu_the_user_asked_for_reports_its_error(job_dir, monkeypatch):
    gpu_that_fails(monkeypatch)
    with pytest.raises(job_script.JobError, match="cublas64_12"):
        job_script.run(params(device="cuda", diarize=False), job_dir, job_dir / "out")


def test_without_the_nvidia_libraries_auto_never_starts_the_gpu(monkeypatch):
    import types as pytypes

    used = []
    fake = pytypes.ModuleType("faster_whisper")
    fake.WhisperModel = lambda name, **kw: used.append(kw["device"])
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(job_script, "_cuda_count", lambda: 1)
    monkeypatch.setattr(job_script, "_gpu_libraries_missing", lambda: "cublas64_12.dll")
    assert job_script.load_whisper(params(device="auto"), None)[1] == "cpu" and used == ["cpu"]
    monkeypatch.setattr(job_script, "_gpu_libraries_missing", lambda: "")
    assert job_script.load_whisper(params(device="auto"), None)[1] == "cuda"
