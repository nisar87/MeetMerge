"""The self-contained transcription pipeline (ARCHITECTURE section 9). OWNER: B.

This ONE file is used in two ways and gives the same output in both (acceptance check 4):
  1. imported by the local engine:   job_script.run(params, in_dir, out_dir, report, ...)
  2. uploaded as `job.py` to a remote GPU machine and run there as a script: it reads `params.json`
     from the folder the inputs were sent to and writes `out/result.json` and `out/status.json`.

So it imports NOTHING from meetmerge. Allowed: the standard library, numpy, soundfile,
faster_whisper, sherpa_onnx (and, only if they happen to be installed, soxr or scipy for resampling).
It needs no password, token or key: the Whisper model comes from Hugging Face without a token and the
speaker models are plain https downloads.

Output never contains anything except what `result.json` is meant to hold. Progress goes to stdout as
lines starting with "MRJOB " followed by one JSON object.
"""
from __future__ import annotations

import bisect
import json
import os
import sys
import time

RESULT_SCHEMA_VERSION = 1
PROGRESS_PREFIX = "MRJOB "
TARGET_RATE = 16000
SPEAKER_ME = "me"
SPEAKER_OTHERS = "others"

# Share of the whole job given to each part, for the progress fraction.
_TRANSCRIBE_SHARE = 0.85


class JobError(Exception):
    """A failure with a code for status.json: model_download | out_of_memory | audio_read | gpu_unavailable | internal."""

    def __init__(self, code, message=""):
        Exception.__init__(self, "%s: %s" % (code, message) if message else code)
        self.code = code
        self.message = message


class JobCancelled(Exception):
    pass


# ----------------------------------------------------------------------------- small helpers


def _ms(seconds):
    return max(0, int(round(float(seconds) * 1000.0)))


def _short(text, limit=300):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def default_threads():
    """Threads when the caller gives 0: about half of the logical cores minus 2, at least 2."""
    n = os.cpu_count() or 4
    return max(2, n // 2 - 2)


def classify_exception(exc):
    """Map an unexpected exception to a status.json error code."""
    if isinstance(exc, JobError):
        return exc.code
    if isinstance(exc, MemoryError):
        return "out_of_memory"
    text = ("%s %s" % (type(exc).__name__, exc)).lower()
    if "out of memory" in text or "bad_alloc" in text or "failed to allocate" in text or "cuda_error_out_of_memory" in text:
        return "out_of_memory"
    return "internal"


# ----------------------------------------------------------------------------- audio


def resample(audio, rate, target=TARGET_RATE):
    """Return `audio` (float32 mono) at `target` Hz. Uses soxr or scipy when present, else a numpy
    low-pass + linear interpolation that is good enough for speech."""
    import numpy as np

    if rate == target or len(audio) == 0:
        return audio.astype(np.float32, copy=False)
    try:
        import soxr  # type: ignore

        return soxr.resample(audio, rate, target, quality="HQ").astype(np.float32, copy=False)
    except Exception:
        pass
    try:
        from math import gcd

        from scipy.signal import resample_poly  # type: ignore

        g = gcd(int(rate), int(target))
        return resample_poly(audio, int(target) // g, int(rate) // g).astype(np.float32, copy=False)
    except Exception:
        pass
    x = audio.astype(np.float32, copy=False)
    if target < rate:  # low-pass below the new Nyquist frequency before taking fewer samples
        cutoff = 0.45 * target / rate  # as a fraction of the sample rate
        taps = 127
        n = np.arange(taps) - (taps - 1) / 2.0
        h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
        h = (h / h.sum()).astype(np.float32)
        x = np.convolve(x, h, mode="same").astype(np.float32, copy=False)
    out_len = int(round(len(x) * float(target) / rate))
    pos = np.arange(out_len, dtype=np.float64) * (float(rate) / target)
    return np.interp(pos, np.arange(len(x), dtype=np.float64), x).astype(np.float32)


def join_parts(path):
    """Large files arrive as `<name>.part001of009` ... (see remote_engine.split_file). Join them into `<name>`.
    Does nothing when the file itself is there or there are no parts. Raises JobError when a part is missing."""
    path = str(path)
    folder, name = os.path.split(path)
    if os.path.exists(path) or not os.path.isdir(folder or "."):
        return
    prefix = name + ".part"
    parts = sorted(f for f in os.listdir(folder or ".") if f.startswith(prefix))
    if not parts:
        return
    total = int(parts[0].rsplit("of", 1)[1])
    expected = ["%s%03dof%03d" % (prefix, i + 1, total) for i in range(total)]
    if parts != expected:
        raise JobError("audio_read", "%s: %d of %d parts arrived" % (name, len(parts), total))
    with open(path + ".joining", "wb") as out:
        for part in parts:
            with open(os.path.join(folder, part), "rb") as f:
                out.write(f.read())
    os.replace(path + ".joining", path)


def load_audio(path):
    """Read an audio file with soundfile -> float32 mono at 16 kHz. No ffmpeg."""
    try:
        import soundfile as sf

        join_parts(path)

        data, rate = sf.read(path, dtype="float32", always_2d=True)
    except (MemoryError, JobError):
        raise
    except Exception as e:  # missing file, unknown format, broken file
        raise JobError("audio_read", "%s: %s" % (os.path.basename(str(path)), _short(e)))
    mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
    return resample(mono, int(rate), TARGET_RATE)


# ----------------------------------------------------------------------------- speaker logic (pure, tested with stubs)


def _turn_for_time(t, turns):
    """Speaker of the turn that covers time `t` (seconds); the nearest turn when none covers it."""
    best = None
    best_dist = None
    for start, end, spk in turns:
        if start <= t <= end:
            return spk
        dist = start - t if t < start else t - end
        if best_dist is None or dist < best_dist:
            best, best_dist = spk, dist
    return best


def _turn_for_span(start, end, turns):
    """Speaker with the largest overlap with [start, end]; the nearest turn when nothing overlaps."""
    totals = {}
    for ts, te, spk in turns:
        ov = min(end, te) - max(start, ts)
        if ov > 0:
            totals[spk] = totals.get(spk, 0.0) + ov
    if totals:
        return max(sorted(totals), key=lambda k: totals[k])
    return _turn_for_time((start + end) / 2.0, turns)


_SENTENCE_END = (".", "?", "!", "\u2026", "\u3002", "\uff1f", "\uff01", "\u061f", "\u06d4", "\u0964")


def _ends_sentence(text):
    return str(text).strip().rstrip("\"')]\u201d\u2019").endswith(_SENTENCE_END)


def _give_lone_first_words_to_the_next_speaker(words, speakers, turns):
    """Whisper often places the first word of a sentence too early: in the silence right after the previous person
    ("Yes," ... "that is possible"). Such a word goes to the person who says the rest of the sentence. Only a word in
    whose middle nobody speaks is moved; a word said during somebody's turn stays with that person. Changes `speakers`."""
    for i in range(len(words) - 1):
        if speakers[i] == speakers[i + 1] or _ends_sentence(words[i]["text"]):
            continue
        if i > 0 and not _ends_sentence(words[i - 1]["text"]):
            continue
        middle = (words[i]["start"] + words[i]["end"]) / 2.0
        if not any(start <= middle <= end for start, end, _spk in turns):
            speakers[i] = speakers[i + 1]


def assign_speakers(segments, turns):
    """Give every system-stream segment a speaker from the diarization turns.

    segments: [{"start": s, "end": s, "text": str, "words": [{"start", "end", "text", "prob"}, ...]}]
    turns:    [(start_s, end_s, raw_speaker_id), ...]
    Returns a new list of segments with a "speaker" (raw id). A segment is split where the speaker
    changes between two words; a single word between two words of the same other speaker is treated as
    belonging to that speaker (it is almost always a boundary error). A first word of a sentence that was
    placed in the silence before it goes to the speaker of the rest of the sentence. Without word times the whole
    segment goes to the speaker with the largest overlap.
    """
    turns = sorted(((float(a), float(b), s) for a, b, s in turns), key=lambda t: (t[0], t[1]))
    if not turns:
        return [dict(seg, speaker=None) for seg in segments]
    out = []
    for seg in segments:
        words = seg.get("words") or []
        if not words:
            out.append(dict(seg, speaker=_turn_for_span(seg["start"], seg["end"], turns)))
            continue
        spk = [_turn_for_time((w["start"] + w["end"]) / 2.0, turns) for w in words]
        for i in range(1, len(spk) - 1):
            if spk[i] != spk[i - 1] and spk[i - 1] == spk[i + 1]:
                spk[i] = spk[i - 1]
        _give_lone_first_words_to_the_next_speaker(words, spk, turns)
        begin = 0
        for i in range(1, len(words) + 1):
            if i == len(words) or spk[i] != spk[begin]:
                part = words[begin:i]
                text = "".join(w["text"] for w in part).strip()
                if text:
                    out.append({"start": part[0]["start"], "end": part[-1]["end"], "text": text, "words": part, "speaker": spk[begin]})
                begin = i
    return out


# ----------------------------------------------------------------------------- loudspeaker echo (pure, tested without models)

ECHO_SECONDS = 1.0  # the echo of a word is heard this close to the word itself (Whisper's word times are not exact)
ECHO_RUN = 3  # at least this many words in a row must be the same before anything counts as an echo
ECHO_KNOWN = 3  # after this many clear echoes the meeting is known to be on loudspeakers: single words count too


def _echo_words(segments):
    """[(start, end, plain text)] per segment. Without word times the words are spread evenly over the segment."""
    out = []
    for seg in segments:
        words = seg.get("words") or []
        if not words:
            texts = str(seg["text"]).split()
            step = (seg["end"] - seg["start"]) / float(max(1, len(texts)))
            words = [{"start": seg["start"] + i * step, "end": seg["start"] + (i + 1) * step, "text": " " + x} for i, x in enumerate(texts)]
        out.append([(float(w["start"]), float(w["end"]), "".join(c for c in str(w["text"]).lower() if c.isalnum()), w) for w in words])
    return out


def _same_words(mic, system):
    """Which words of `mic` are also in `system`, in the same order and at nearly the same time (longest common sequence)."""
    n, m = len(mic), len(system)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    same = [[False] * m for _ in range(n)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            same[i][j] = bool(mic[i][2]) and mic[i][2] == system[j][2] and abs(mic[i][0] - system[j][0]) <= ECHO_SECONDS
            best[i][j] = 1 + best[i + 1][j + 1] if same[i][j] else max(best[i + 1][j], best[i][j + 1])
    found = [False] * n
    i = j = 0
    while i < n and j < m:
        if same[i][j]:
            found[i] = True
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return found


def remove_echo(system_segments, mic_segments):
    """SP-6: on loudspeakers the microphone also hears the other people. Leaves those words out of the mic segments.

    Words go only when they repeat what the meeting sound says at the same moment, several in a row. What the user says
    stays, also in the middle of an echo: when in doubt a word is kept. Returns (mic segments, number of changed lines)."""
    if not system_segments or not mic_segments:
        return mic_segments, 0
    system = sorted((w for seg in _echo_words(system_segments) for w in seg), key=lambda w: w[0])
    mic = _echo_words(mic_segments)
    starts = [w[0] for w in system]
    longest = max(w[1] - w[0] for w in system)
    found, near = [], []
    for words in mic:
        a = bisect.bisect_left(starts, min(w[0] for w in words) - ECHO_SECONDS - longest) if words else 0
        b = bisect.bisect_right(starts, max(w[1] for w in words) + ECHO_SECONDS) if words else 0
        near.append(system[a:b])
        found.append(_same_words(words, near[-1]))

    def runs(flags, value):
        out, begin = [], None
        for i, f in enumerate(list(flags) + [not value]):
            if f == value and begin is None:
                begin = i
            elif f != value and begin is not None:
                out.append((begin, i))
                begin = None
        return out

    clear = sum(1 for flags in found for a, b in runs(flags, True) if b - a >= ECHO_RUN)
    out, changed = [], 0
    for seg, words, flags, others in zip(mic_segments, mic, found, near):
        keep_from = ECHO_RUN if clear < ECHO_KNOWN else 1
        echo = [False] * len(words)
        for a, b in runs(flags, True):
            if b - a >= keep_from:
                echo[a:b] = [True] * (b - a)
        if any(echo):
            # one or two misheard words next to an echo belong to it, when the others were speaking at that moment
            for a, b in runs(echo, False):
                if b - a <= 2 and all(any(s < w[1] and e > w[0] for s, e, _t, _w in others) for w in words[a:b]):
                    echo[a:b] = [True] * (b - a)
        if not any(echo):
            out.append(seg)
            continue
        changed += 1
        for a, b in runs(echo, False):
            part = [w[3] for w in words[a:b]]
            text = "".join(str(w["text"]) for w in part).strip()
            if any(w[2] for w in words[a:b]):
                out.append({"start": part[0]["start"], "end": part[-1]["end"], "text": text, "words": part if seg.get("words") else []})
    return out, changed


def number_speakers(segments, names=None):
    """Raw speaker ids -> 'S1', 'S2', ... by first appearance in time. Changes `segments` in place.
    `names`, when given, receives the mapping."""
    names = {} if names is None else names
    for seg in sorted(segments, key=lambda s: (s["start"], s["end"])):
        raw = seg.get("speaker")
        if raw not in names:
            names[raw] = "S%d" % (len(names) + 1)
    for seg in segments:
        seg["speaker"] = names[seg.get("speaker")]
    return segments


def _segment_json(seg, speaker, stream):
    start = _ms(seg["start"])
    end = max(start, _ms(seg["end"]))
    words = []
    for w in seg.get("words") or []:
        text = str(w.get("text", "")).strip()
        if not text:
            continue
        ws = _ms(w["start"])
        prob = w.get("prob")
        words.append({"start_ms": ws, "end_ms": max(ws, _ms(w["end"])), "text": text, "prob": None if prob is None else round(float(prob), 3)})
    return {"start_ms": start, "end_ms": end, "speaker": speaker, "stream": stream, "text": str(seg["text"]).strip(), "words": words}


def build_result(params, system_segments, mic_segments, turns, diarized, language, stats, profiles=None):
    """Put both streams together into the result.json layout (ARCHITECTURE 6.2).

    system_segments / mic_segments: pipeline segments in seconds (see assign_speakers).
    turns: diarization turns of the system stream, or None when separation is off or failed.
    profiles: {raw speaker id: voice profile} or None; ends up in stats["speaker_profiles"] under the final names.
    """
    out = []
    mic_segments, echo_lines = remove_echo(system_segments, mic_segments)
    if echo_lines:
        stats["echo_lines"] = echo_lines
    if system_segments:
        if diarized and turns:
            names = {}
            labelled = number_speakers(assign_speakers(system_segments, turns), names)
            if profiles:
                stats["speaker_profiles"] = {name: profiles[raw] for raw, name in names.items() if raw in profiles}
            for seg in labelled:
                out.append(_segment_json(seg, seg["speaker"], "system"))
        else:
            diarized = False
            for seg in system_segments:
                out.append(_segment_json(seg, SPEAKER_OTHERS, "system"))
    for seg in mic_segments or []:
        out.append(_segment_json(seg, SPEAKER_ME, "mic"))  # SP-1: everything from the microphone is the user
    out = [s for s in out if s["text"]]
    order = {"system": 0, "mic": 1}
    out.sort(key=lambda s: (s["start_ms"], s["end_ms"], order[s["stream"]]))
    speakers = []
    if any(s["speaker"] == SPEAKER_ME for s in out):
        speakers.append(SPEAKER_ME)
    for s in out:
        if s["speaker"] not in speakers:
            speakers.append(s["speaker"])
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "engine": str(params.get("engine") or "local"),
        "model": str(params.get("model") or ""),
        "language": language,
        "duration_ms": int(params.get("duration_ms") or 0),
        "diarized": bool(diarized and any(s["stream"] == "system" for s in out)),
        "speakers": speakers,
        "segments": out,
        "stats": stats,
    }


# ----------------------------------------------------------------------------- models


def preload_gpu_libraries():
    """Whisper's GPU code asks for the CUDA 12 library libcublas.so.12 by name. A remote machine may only have
    another CUDA version (Colab, December 2026), so it comes as a pip package. That is not on the library search
    path; loading it here by full path makes the later request by name succeed.
    Returns the names loaded. Does nothing on Windows or when the packages are not installed."""
    if not sys.platform.startswith("linux"):
        return []
    import ctypes
    import glob

    loaded = []
    for base in list(sys.path):
        for package in ("cublas", "cudnn"):  # cudnn: only other ctranslate2 versions ask for it
            files = glob.glob(os.path.join(base or ".", "nvidia", package, "lib", "lib*.so*"))
            for _ in range(4):  # they depend on each other: repeat until no more can be loaded
                left = []
                for path in sorted(files):
                    try:
                        ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
                        loaded.append(os.path.basename(path))
                    except OSError:
                        left.append(path)
                if not left or len(left) == len(files):
                    break
                files = left
    return loaded


def _cuda_count():
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


def _gpu_libraries_missing():
    """Name of an NVIDIA library that Whisper's GPU code needs and this Windows PC does not have, else ''. Without this
    check the model loads, and the first use of the GPU fails, for some libraries by ending the whole process."""
    if sys.platform != "win32":
        return ""
    import ctypes

    for name in ("cublas64_12.dll", "cudnn_ops64_9.dll"):
        for mode in (0, None):  # 0: also look in PATH, as the GPU code does
            try:
                ctypes.WinDLL(name, winmode=mode)
                break
            except OSError:
                pass
        else:
            return name
    return ""


def _gpu_name():
    try:
        import subprocess

        r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True, timeout=20)
        return r.stdout.strip().splitlines()[0].strip() if r.returncode == 0 and r.stdout.strip() else ""
    except Exception:
        return ""


def _looks_like_download_problem(exc):
    text = ("%s %s" % (type(exc).__name__, exc)).lower()
    keys = ("localentrynotfound", "offline", "connection", "timed out", "timeout", "resolve", "max retries", "hub", "snapshot",
            "couldn't connect", "could not connect", "network", "ssl", "urlopen", "http error", "httperror", "cannot find the requested files",
            "getaddrinfo", "name or service not known", "unable to open file 'model.bin'")
    return any(k in text for k in keys)


def load_whisper(params, models_dir, model_path=None):
    """Load the Whisper model. Returns (model, device, compute_type). Downloads from Hugging Face without a token."""
    if str(params.get("device") or "auto") != "cpu":
        preload_gpu_libraries()
    try:
        from faster_whisper import WhisperModel
    except Exception as e:
        raise JobError("internal", "faster-whisper is not installed: %s" % _short(e))
    wanted_device = str(params.get("device") or "auto")
    wanted_type = str(params.get("compute_type") or "auto")
    threads = int(params.get("cpu_threads") or 0) or default_threads()
    name = model_path or str(params.get("model") or "small")

    tries = []
    if wanted_device == "cuda":
        tries.append(("cuda", "float16" if wanted_type == "auto" else wanted_type))
    elif wanted_device == "cpu":
        tries.append(("cpu", "int8" if wanted_type == "auto" else wanted_type))
    else:  # auto: the GPU only if one is visible, and the CPU as the way out
        if _cuda_count() > 0 and not _gpu_libraries_missing():
            tries.append(("cuda", "float16" if wanted_type == "auto" else wanted_type))
        tries.append(("cpu", "int8" if wanted_type in ("auto", "float16", "int8_float16") else wanted_type))

    last = None
    for i, (device, ctype) in enumerate(tries):
        try:
            kwargs = {"device": device, "compute_type": ctype}
            if device == "cpu":
                kwargs["cpu_threads"] = threads
            if models_dir and not os.path.isdir(name):
                kwargs["download_root"] = str(models_dir)
            return WhisperModel(name, **kwargs), device, ctype
        except MemoryError:
            raise
        except Exception as e:
            last = e
            if classify_exception(e) == "out_of_memory" and i == len(tries) - 1:
                raise JobError("out_of_memory", _short(e))
            if _looks_like_download_problem(e):
                raise JobError("model_download", _short(e))
            continue
    if wanted_device == "cuda":
        raise JobError("gpu_unavailable", _short(last))
    code = classify_exception(last)
    raise JobError(code, _short(last))


def _download(url, dest, timeout=120):
    """Plain https download without any credential, to a .part file that is renamed when complete."""
    import urllib.request

    if not str(url).lower().startswith("https://"):
        raise JobError("model_download", "the model address must start with https://")
    part = dest + ".part"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "meetmerge-job"})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as f:
            while True:
                block = r.read(1024 * 256)
                if not block:
                    break
                f.write(block)
        os.replace(part, dest)
    except JobError:
        raise
    except Exception as e:
        try:
            os.remove(part)
        except OSError:
            pass
        raise JobError("model_download", "%s: %s" % (os.path.basename(dest), _short(e)))


def diarization_model_paths(models_dir, segmentation_url, embedding_url):
    """Where the two speaker models live under `models_dir` (existing or not): (segmentation .onnx, embedding .onnx)."""
    base = os.path.join(str(models_dir), "diarization")
    seg_name = os.path.basename(str(segmentation_url).split("?")[0])
    emb_name = os.path.basename(str(embedding_url).split("?")[0])
    seg_dir = seg_name
    for suffix in (".tar.bz2", ".tar.gz", ".tgz", ".tar"):
        if seg_dir.endswith(suffix):
            seg_dir = seg_dir[: -len(suffix)]
            break
    if seg_name.endswith(".onnx"):
        seg_path = os.path.join(base, seg_name)
    else:
        seg_path = os.path.join(base, seg_dir, "model.onnx")
    return seg_path, os.path.join(base, emb_name)


def ensure_diarization_models(models_dir, segmentation_url, embedding_url):
    """Download the speaker models if they are not there yet. Returns (segmentation .onnx, embedding .onnx)."""
    seg_path, emb_path = diarization_model_paths(models_dir, segmentation_url, embedding_url)
    base = os.path.join(str(models_dir), "diarization")
    os.makedirs(base, exist_ok=True)
    if not os.path.isfile(seg_path):
        seg_name = os.path.basename(str(segmentation_url).split("?")[0])
        if seg_name.endswith(".onnx"):
            _download(segmentation_url, seg_path)
        else:
            import tarfile

            archive = os.path.join(base, seg_name)
            _download(segmentation_url, archive)
            try:
                with tarfile.open(archive) as tar:
                    root = os.path.realpath(base)
                    for member in tar.getmembers():  # never write outside the models folder
                        target = os.path.realpath(os.path.join(base, member.name))
                        if not (target == root or target.startswith(root + os.sep)) or member.issym() or member.islnk():
                            raise JobError("model_download", "the speaker model archive has an unsafe entry")
                    tar.extractall(base)
            except JobError:
                raise
            except Exception as e:
                raise JobError("model_download", "speaker model archive: %s" % _short(e))
            finally:
                try:
                    os.remove(archive)
                except OSError:
                    pass
            if not os.path.isfile(seg_path):
                raise JobError("model_download", "model.onnx was not found in the speaker model archive")
    if not os.path.isfile(emb_path):
        _download(embedding_url, emb_path)
    return seg_path, emb_path


# ----------------------------------------------------------------------------- the two heavy steps


def whisper_transcribe(model, audio, params, on_fraction=None, is_cancelled=None):
    """Run faster-whisper on one stream. Returns (segments in seconds, language or None)."""
    language = str(params.get("language") or "auto").strip().lower()
    vocabulary = [str(v).strip() for v in (params.get("vocabulary") or []) if str(v).strip()]
    total = max(len(audio) / float(TARGET_RATE), 0.001)
    gen, info = model.transcribe(
        audio,
        language=None if language in ("", "auto") else language,
        beam_size=int(params.get("beam_size") or 5),
        vad_filter=bool(params.get("vad_filter", True)),
        word_timestamps=bool(params.get("word_timestamps", True)),
        condition_on_previous_text=False,  # most robust when the language changes (TR-11)
        hotwords=" ".join(vocabulary) if vocabulary else None,
    )
    segments = []
    for seg in gen:
        if is_cancelled is not None and is_cancelled():
            raise JobCancelled()
        text = (seg.text or "").strip()
        words = []
        for w in getattr(seg, "words", None) or []:
            words.append({"start": float(w.start), "end": float(w.end), "text": w.word, "prob": getattr(w, "probability", None)})
        if text:
            segments.append({"start": float(seg.start), "end": float(seg.end), "text": text, "words": words})
        if on_fraction is not None:
            on_fraction(min(1.0, float(seg.end) / total))
    return segments, getattr(info, "language", None)


def sherpa_diarize(audio, params, models_dir):
    """Speaker turns of one stream with sherpa-onnx: [(start_s, end_s, speaker_int), ...]."""
    import sherpa_onnx

    seg_path, emb_path = ensure_diarization_models(models_dir, params.get("segmentation_url", ""), params.get("embedding_url", ""))
    threads = int(params.get("cpu_threads") or 0) or default_threads()
    max_speakers = int(params.get("max_speakers") or 0)
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=seg_path), num_threads=threads
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=emb_path, num_threads=threads),
        clustering=sherpa_onnx.FastClusteringConfig(
            num_clusters=max_speakers if max_speakers > 0 else -1, threshold=float(params.get("cluster_threshold") or 0.5)
        ),
        min_duration_on=float(params.get("min_duration_on") or 0.3),
        min_duration_off=float(params.get("min_duration_off") or 0.5),
    )
    if not config.validate():
        raise RuntimeError("the speaker model settings are not valid")
    diarizer = sherpa_onnx.OfflineSpeakerDiarization(config)
    result = diarizer.process(audio).sort_by_start_time()
    return [(float(r.start), float(r.end), int(r.speaker)) for r in result]


def speaker_profiles(audio, turns, params, models_dir):
    """One voice profile per speaker: {raw id: {"seconds": s, "vector": [...]}}. Made from the longest turns in which
    nobody else speaks, up to 60 seconds. Used to recognise the same person in the other parts of a long meeting."""
    import numpy as np
    import sherpa_onnx

    _seg_path, emb_path = ensure_diarization_models(models_dir, params.get("segmentation_url", ""), params.get("embedding_url", ""))
    threads = int(params.get("cpu_threads") or 0) or default_threads()
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=emb_path, num_threads=threads))
    pieces = {}
    for start, end, spk in clear_turns(turns):
        pieces.setdefault(spk, []).append((start, end))
    out = {}
    for spk, spans in pieces.items():
        spans.sort(key=lambda s: s[0] - s[1])
        total, vector = 0.0, None
        for start, end in spans:
            end = min(end, start + 10.0)
            if total >= 60.0 or (end - start < 0.5 and vector is not None):
                break
            stream = extractor.create_stream()
            stream.accept_waveform(TARGET_RATE, audio[int(start * TARGET_RATE): int(end * TARGET_RATE)])
            stream.input_finished()
            if not extractor.is_ready(stream):
                continue
            v = np.asarray(extractor.compute(stream), dtype=np.float64)
            size = float(np.linalg.norm(v))
            if not np.isfinite(size) or size <= 0:
                continue
            vector = v / size * (end - start) + (0.0 if vector is None else vector)
            total += end - start
        if vector is not None:
            vector = vector / float(np.linalg.norm(vector))
            out[spk] = {"seconds": round(total, 1), "vector": [round(float(x), 5) for x in vector]}
    return out


def clear_turns(turns):
    """The pieces of the turns during which exactly one speaker talks: [(start, end, speaker), ...]."""
    edges = sorted({t for a, b, _s in turns for t in (float(a), float(b))})
    out = []
    active = sorted((float(a), float(b), s) for a, b, s in turns)
    first = 0
    for a, b in zip(edges, edges[1:]):
        while first < len(active) and active[first][1] <= a:
            first += 1
        who = set()
        for ts, te, s in active[first:]:
            if ts >= b:
                break
            if te > a:
                who.add(s)
        if len(who) == 1:
            s = who.pop()
            if out and out[-1][2] == s and out[-1][1] == a:
                out[-1] = (out[-1][0], b, s)
            else:
                out.append((a, b, s))
    return out


# ----------------------------------------------------------------------------- run


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def _resolve(in_dir, name):
    if not name:
        return None
    return name if os.path.isabs(name) else os.path.join(str(in_dir), name)


def run(params, in_dir, out_dir, report=None, models_dir=None, model_path=None, transcribe_fn=None, diarize_fn=None, is_cancelled=None,
        profile_fn=None):
    """Transcribe one meeting. Writes `<out_dir>/result.json` and `<out_dir>/status.json`, returns the result dict.

    params:        the dict of params.json (contracts.engines.JobParams).
    in_dir:        folder of the audio files named in params (system_file, mic_file).
    report:        report(stage, fraction_or_None) for progress; stages: preparing, transcribing, diarizing, done.
    models_dir:    where models are cached (default: <in_dir>/models).
    model_path:    a local folder of the Whisper model, when the caller already has it.
    transcribe_fn: test hook: transcribe_fn(audio, stream, params, on_fraction) -> (segments, language).
    diarize_fn:    test hook: diarize_fn(audio, params) -> turns.
    profile_fn:    test hook: profile_fn(audio, turns, params) -> {raw speaker id: voice profile}.
    Raises JobError (status.json is written first) or JobCancelled.
    """
    started = time.time()
    os.makedirs(str(out_dir), exist_ok=True)
    status_path = os.path.join(str(out_dir), "status.json")
    result_path = os.path.join(str(out_dir), "result.json")
    for stale in (status_path, result_path):
        try:
            os.remove(stale)
        except OSError:
            pass
    stats = {}

    def tell(stage, fraction=None):
        if report is not None:
            report(stage, None if fraction is None else max(0.0, min(1.0, float(fraction))))

    def check_cancel():
        if is_cancelled is not None and is_cancelled():
            raise JobCancelled()

    try:
        if int(params.get("schema_version") or 0) != RESULT_SCHEMA_VERSION:
            raise JobError("internal", "params.json has an unknown schema_version")
        tell("preparing")
        models_dir = str(models_dir) if models_dir else os.path.join(str(in_dir), "models")
        streams = []
        for stream, key in (("system", "system_file"), ("mic", "mic_file")):
            path = _resolve(in_dir, params.get(key))
            if path:
                streams.append((stream, path))
        if not streams:
            raise JobError("audio_read", "no audio file was given")

        audio = {}
        seconds = {}
        for stream, path in streams:  # cheap, and a missing or broken file is found before a model is loaded
            audio[stream] = load_audio(path)
            seconds[stream] = len(audio[stream]) / float(TARGET_RATE)
        check_cancel()

        model = None
        if transcribe_fn is None:
            model, device, ctype = load_whisper(params, models_dir, model_path)
            stats["device"], stats["compute_type"] = device, ctype
            if device == "cuda":
                stats["gpu"] = _gpu_name()
        check_cancel()
        total_seconds = sum(seconds.values()) or 1.0
        diarize = bool(params.get("diarize")) and "system" in audio
        share = _TRANSCRIBE_SHARE if diarize else 1.0

        segments = {"system": [], "mic": []}
        languages = {}
        done_seconds = 0.0
        for stream, _path in streams:
            check_cancel()
            base = done_seconds

            def on_fraction(f, base=base, stream=stream):
                tell("transcribing", share * (base + f * seconds[stream]) / total_seconds)

            tell("transcribing", share * base / total_seconds)
            if transcribe_fn is not None:
                segs, lang = transcribe_fn(audio[stream], stream, params, on_fraction)
            else:
                try:
                    segs, lang = whisper_transcribe(model, audio[stream], params, on_fraction, is_cancelled)
                except JobCancelled:
                    raise
                except Exception as e:
                    # The model can load on the GPU and still fail there later (too little memory, a missing library).
                    # With the device on "auto" the CPU does the work instead.
                    if stats.get("device") != "cuda" or str(params.get("device") or "auto") != "auto":
                        raise
                    stats["gpu_error"] = _short(e)
                    stats.pop("gpu", None)
                    model = None
                    model, stats["device"], stats["compute_type"] = load_whisper(dict(params, device="cpu"), models_dir, model_path)
                    segs, lang = whisper_transcribe(model, audio[stream], params, on_fraction, is_cancelled)
            segments[stream] = list(segs)
            if lang:
                languages[stream] = str(lang)
            done_seconds += seconds[stream]
        model = None  # free the memory before the speaker models load
        check_cancel()

        turns = None
        diarized = False
        if diarize and segments["system"]:
            tell("diarizing", share)
            try:
                if diarize_fn is not None:
                    turns = list(diarize_fn(audio["system"], params))
                else:
                    turns = sherpa_diarize(audio["system"], params, models_dir)
                diarized = bool(turns)
                if not turns:
                    stats["diarization_error"] = "no speaker turns were found"
            except (JobCancelled, MemoryError):
                raise
            except Exception as e:
                # A transcript without speaker labels is better than no transcript.
                turns = None
                stats["diarization_error"] = _short(e)
        check_cancel()

        profiles = None
        if diarized and params.get("speaker_profiles"):
            try:
                if profile_fn is not None:
                    profiles = profile_fn(audio["system"], turns, params)
                else:
                    profiles = speaker_profiles(audio["system"], turns, params, models_dir)
            except (JobCancelled, MemoryError):
                raise
            except Exception as e:  # the transcript is still good; only the matching with other parts is lost
                stats["profile_error"] = _short(e)
        check_cancel()

        language = languages.get("system") or languages.get("mic")
        stats["seconds"] = round(time.time() - started, 1)
        stats["audio_seconds"] = round(max(seconds.values()), 1)
        result = build_result(params, segments["system"], segments["mic"], turns, diarized, language, stats, profiles)
        _write_json(result_path, result)
        _write_json(status_path, {"ok": True, "seconds": stats["seconds"], "gpu": stats.get("gpu", ""), "error_code": "", "error": ""})
        tell("done", 1.0)
        return result
    except JobCancelled:
        raise
    except BaseException as e:
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        code = classify_exception(e)
        message = e.message if isinstance(e, JobError) else "%s: %s" % (type(e).__name__, _short(e))
        try:
            _write_json(status_path, {"ok": False, "seconds": round(time.time() - started, 1), "gpu": stats.get("gpu", ""), "error_code": code, "error": _short(message)})
        except OSError:
            pass
        if isinstance(e, JobError):
            raise
        raise JobError(code, _short(message))


# ----------------------------------------------------------------------------- script entry (remote machine)


def find_job_dir():
    """The folder that holds params.json: $MRJOB_DIR, the current folder, or /content."""
    for cand in (os.environ.get("MRJOB_DIR"), os.getcwd(), "/content"):
        if cand and os.path.isfile(os.path.join(cand, "params.json")):
            return cand
    raise JobError("internal", "params.json was not found")


def _print_progress(stage, fraction):
    obj = {"stage": stage}
    if fraction is not None:
        obj["fraction"] = round(fraction, 3)
    sys.stdout.write(PROGRESS_PREFIX + json.dumps(obj) + "\n")
    sys.stdout.flush()


def main():
    # Never ask the remote machine for a Hugging Face token: the models are public (TR-7), and Colab waits for it in vain.
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    try:
        job_dir = find_job_dir()
    except JobError as e:
        sys.stderr.write("job: %s\n" % e)
        return 1
    out_dir = os.path.join(job_dir, "out")
    try:
        with open(os.path.join(job_dir, "params.json"), "r", encoding="utf-8") as f:
            params = json.load(f)
        run(params, job_dir, out_dir, _print_progress, models_dir=os.path.join(job_dir, "models"))
        return 0
    except JobError as e:
        sys.stderr.write("job failed: %s\n" % e)
    except Exception as e:  # params.json unreadable and the like
        sys.stderr.write("job failed: %s: %s\n" % (type(e).__name__, _short(e)))
        try:
            os.makedirs(out_dir, exist_ok=True)
            _write_json(os.path.join(out_dir, "status.json"), {"ok": False, "seconds": 0, "gpu": "", "error_code": "internal", "error": _short(e)})
        except OSError:
            pass
    return 1


if __name__ == "__main__":
    _code = main()
    if _code:
        sys.exit(_code)
