"""Long meetings on a remote GPU: cut the audio into parts, match the speakers, join the results. OWNER: B.

A remote job has a time limit. A meeting that would pass it is sent as several jobs, one after the other
(ARCHITECTURE 9.5). This module holds the steps that need no remote machine:

  part_length_ms    how long one part may be
  plan_parts        where to cut (at the quietest moment near each even cut)
  write_slice       one part of one stream as FLAC
  match_speakers    which speakers of different parts are the same person
  merge_results     one TranscriptResult for the whole meeting
  save_part / load_part / finished_since    finished parts are kept, so a retry repeats only what is missing

The meeting's own audio is only read.
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
from collections import Counter
from pathlib import Path

from ..contracts.engines import result_from_json, result_to_json
from ..contracts.types import RESULT_SCHEMA_VERSION, Segment, TranscriptResult

SAME_VOICE = 0.6  # voices of two parts at least this similar (cosine) are one person. Not diarization.cluster_threshold: that
# one compares short pieces of speech, which differ much more than the profiles of whole parts
PROFILES_KEY = "speaker_profiles"  # in stats of a part's result; never in the final transcript
AUTO_SHARE = 0.75  # part length = this share of the job's time limit, when the user has not chosen one
MIN_PART_MS = 60_000
SEARCH_MS = 60_000  # how far from the even cut a quiet moment may be
QUIET_MS = 800  # length of the quiet moment looked for
_FRAME_MS = 50
_DONE_SUFFIX = ".done.json"


def part_length_ms(max_minutes: int, part_minutes: int) -> int:
    minutes = float(part_minutes) if part_minutes > 0 else max_minutes * AUTO_SHARE
    return max(MIN_PART_MS, int(minutes * 60_000))


# ----------------------------------------------------------------------------- cutting


def audio_ms(path: Path) -> int:
    import soundfile as sf

    with sf.SoundFile(str(path)) as f:
        return int(f.frames * 1000 / f.samplerate)


def _loudness(path: Path, start_ms: int, end_ms: int):
    """Energy of each 50 ms frame of [start_ms, end_ms); zeros after the end of the file."""
    import numpy as np
    import soundfile as sf

    frames = (end_ms - start_ms) // _FRAME_MS
    out = np.zeros(frames)
    with sf.SoundFile(str(path)) as f:
        step = f.samplerate * _FRAME_MS // 1000
        first = start_ms * f.samplerate // 1000
        if first >= f.frames:
            return out
        f.seek(first)
        x = f.read(frames * step, dtype="float32", always_2d=True).mean(axis=1)
    n = len(x) // step
    out[:n] = (x[: n * step].reshape(n, step) ** 2).mean(axis=1)
    return out


def quiet_moment(paths: list[Path], target_ms: int, search_ms: int) -> int:
    """The middle of the quietest 0.8 s within `search_ms` of `target_ms`, over all streams together. Among equally
    quiet moments the one nearest to the target wins."""
    import numpy as np

    begin = max(0, target_ms - search_ms) // _FRAME_MS * _FRAME_MS
    end = target_ms + search_ms
    energy = sum(_loudness(p, begin, end) for p in paths)
    width = QUIET_MS // _FRAME_MS
    if len(energy) <= width:
        return target_ms
    total = np.concatenate([[0.0], np.cumsum(energy)])
    mean = (total[width:] - total[:-width]) / width
    level = 10.0 * np.log10(np.maximum(mean, 1e-9))  # below -90 dB everything counts as silence
    middle = begin + np.arange(len(level)) * _FRAME_MS + QUIET_MS // 2
    good = middle[level <= level.min() + 1.0]
    return int(good[np.argmin(np.abs(good - target_ms))])


def plan_parts(paths: list[Path], part_ms: int) -> list[tuple[int, int]]:
    """[(start_ms, end_ms), ...] covering the whole meeting without gap or overlap. One entry = no split needed."""
    total = max(audio_ms(p) for p in paths)
    count = math.ceil(total / part_ms)
    if count <= 1:
        return [(0, total)]
    even = total / count
    search = int(min(SEARCH_MS, even * 0.1))
    cuts = [0] + [quiet_moment(paths, int(even * i), search) for i in range(1, count)] + [total]
    return list(zip(cuts, cuts[1:]))


def write_slice(src: Path, dst: Path, start_ms: int, end_ms: int, *, last: bool = False) -> bool:
    """Write [start_ms, end_ms) of `src` to `dst` as FLAC. False when the stream ended before that moment."""
    import soundfile as sf

    with sf.SoundFile(str(src)) as f:
        first = start_ms * f.samplerate // 1000
        stop = f.frames if last else min(f.frames, end_ms * f.samplerate // 1000)
        if first >= stop:
            return False
        f.seek(first)
        left = stop - first
        with sf.SoundFile(str(dst), "w", samplerate=f.samplerate, channels=f.channels, format="FLAC", subtype="PCM_16") as out:
            while left > 0:
                block = f.read(min(left, f.samplerate * 30), dtype="int16", always_2d=True)
                if not len(block):
                    break
                out.write(block)
                left -= len(block)
    return True


# ----------------------------------------------------------------------------- the same person in different parts


def _unit(vector: list[float]) -> list[float]:
    size = math.sqrt(sum(v * v for v in vector))
    return [v / size for v in vector] if size > 0 else vector


def match_speakers(parts: list[TranscriptResult], *, min_similarity: float = SAME_VOICE, max_speakers: int = 0) -> dict[tuple[int, str], int]:
    """(part index, speaker name in that part) -> number of the person, for every separated speaker.

    Speakers of different parts are joined when their voices are similar enough, the most similar first. Two
    speakers of ONE part stay two people: the separation heard them side by side. With a fixed `max_speakers`
    the joining goes on, also inside a part, until at most that many people are left. A speaker without a voice
    profile is never guessed: they stay a person of their own (unless the maximum makes no other choice possible).
    """
    groups: list[dict] = []
    for i, part in enumerate(parts):
        profiles = part.stats.get(PROFILES_KEY) or {}
        for name in part.speakers:
            if name in ("me", "others"):
                continue
            p = profiles.get(name) or {}
            vector = [float(v) for v in p.get("vector") or []]
            groups.append({"members": [(i, name)], "vector": _unit(vector) if any(vector) else None, "weight": max(0.1, float(p.get("seconds") or 0.1))})

    def join(a: dict, b: dict) -> None:
        if a["vector"] is None or b["vector"] is None:
            a["vector"] = a["vector"] or b["vector"]
        else:
            a["vector"] = _unit([x * a["weight"] + y * b["weight"] for x, y in zip(a["vector"], b["vector"])])
        a["weight"] += b["weight"]
        a["members"] += b["members"]
        groups.remove(b)

    def best(forced: bool) -> tuple[float, dict, dict] | None:
        found = None
        for x, a in enumerate(groups):
            for b in groups[x + 1:]:
                comparable = a["vector"] is not None and b["vector"] is not None and len(a["vector"]) == len(b["vector"])
                if not forced and (not comparable or {m[0] for m in a["members"]} & {m[0] for m in b["members"]}):
                    continue
                similarity = sum(p * q for p, q in zip(a["vector"], b["vector"])) if comparable else -2.0
                if found is None or similarity > found[0]:
                    found = (similarity, a, b)
        return found

    while (pair := best(False)) is not None and pair[0] >= min_similarity:
        join(pair[1], pair[2])
    while max_speakers > 0 and len(groups) > max_speakers and (pair := best(True)) is not None:
        join(pair[1], pair[2])
    return {member: number for number, g in enumerate(groups) for member in g["members"]}


def merge_results(parts: list[TranscriptResult], starts_ms: list[int], *, duration_ms: int, min_similarity: float = SAME_VOICE,
                  max_speakers: int = 0) -> TranscriptResult:
    """One result for the whole meeting: times moved to the meeting's clock, speakers numbered S1, S2, ... by first appearance."""
    person = match_speakers(parts, min_similarity=min_similarity, max_speakers=max_speakers)
    moved: list[tuple[Segment, int | None]] = []
    for i, (part, offset) in enumerate(zip(parts, starts_ms)):
        for s in part.segments:
            words = tuple(dataclasses.replace(w, start_ms=w.start_ms + offset, end_ms=w.end_ms + offset) for w in s.words)
            moved.append((dataclasses.replace(s, start_ms=s.start_ms + offset, end_ms=s.end_ms + offset, words=words), person.get((i, s.speaker))))
    moved.sort(key=lambda m: (m[0].start_ms, m[0].end_ms, m[0].stream.value != "system"))
    names: dict[int, str] = {}
    segments = []
    for s, who in moved:
        if who is not None:
            s = dataclasses.replace(s, speaker=names.setdefault(who, f"S{len(names) + 1}"))
        segments.append(s)
    speakers = list(dict.fromkeys(s.speaker for s in segments))
    if "me" in speakers:
        speakers.remove("me")
        speakers.insert(0, "me")

    languages: Counter[str] = Counter()
    for p in parts:
        if p.language:
            languages[p.language] += len(p.segments)
    stats = {k: v for k, v in parts[0].stats.items() if k not in (PROFILES_KEY, "diarization_error", "profile_error")}
    stats["parts"] = len(parts)
    for key in ("seconds", "audio_seconds"):
        stats[key] = round(sum(float(p.stats.get(key) or 0) for p in parts), 1)
    stats.pop("echo_lines", None)
    echo = sum(int(p.stats.get("echo_lines") or 0) for p in parts)
    if echo:
        stats["echo_lines"] = echo
    for key in ("diarization_error", "profile_error"):
        problems = [f"part {i + 1}: {p.stats[key]}" for i, p in enumerate(parts) if p.stats.get(key)]
        if problems:
            stats[key] = "; ".join(problems)
    return TranscriptResult(
        schema_version=RESULT_SCHEMA_VERSION, engine=parts[0].engine, model=parts[0].model,
        language=languages.most_common(1)[0][0] if languages else None, duration_ms=duration_ms,
        diarized=any(p.diarized for p in parts), segments=tuple(segments), speakers=tuple(speakers), stats=stats,
    )


# ----------------------------------------------------------------------------- finished parts


def part_dir(work_dir: Path, index: int) -> Path:
    return work_dir / f"part_{index + 1:02d}"


def _done_file(work_dir: Path, index: int) -> Path:
    return work_dir / f"part_{index + 1:02d}{_DONE_SUFFIX}"


def save_part(work_dir: Path, index: int, key: str, result: TranscriptResult) -> None:
    dst = _done_file(work_dir, index)
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps({"key": key, "result": json.loads(result_to_json(result))}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, dst)


def load_part(work_dir: Path, index: int, key: str) -> TranscriptResult | None:
    """The kept result of a finished part, when it was made from the same audio with the same settings."""
    try:
        d = json.loads(_done_file(work_dir, index).read_text(encoding="utf-8"))
        return result_from_json(json.dumps(d["result"])) if d["key"] == key else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def finished_since(work_dir: Path, wall_time: float) -> bool:
    """True when a part was finished after `wall_time` (seconds since the epoch)."""
    try:
        return any(f.stat().st_mtime >= wall_time for f in work_dir.glob("part_*" + _DONE_SUFFIX))
    except OSError:
        return False
