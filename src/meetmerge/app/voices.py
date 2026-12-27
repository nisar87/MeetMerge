"""Remember voices (SP-7): off unless the user turns it on. OWNER: D.

- `learn`: the user gave a speaker a name, so the voice of that speaker is saved under the name.
- `look`: the unnamed speakers of a meeting are compared with the saved voices. Voices of unnamed speakers are never saved.
- `hints`: the names found. The page shows them as a question; nothing is renamed before the user says yes.

Saved voices are in app_state 'voices', the hints of a meeting in 'voice_hints:<uid>'. No assistant can read either.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
from pathlib import Path
from typing import Any, Callable

from ..contracts.paths import AppPaths
from ..contracts.settings import Settings
from ..contracts.storage import Repository
from ..contracts.types import AudioState

log = logging.getLogger("meetmerge.app.voices")
VOICES_KEY = "voices"
HINTS_KEY = "voice_hints:{uid}"
SAMPLES = 5  # recordings kept for each person; the best one counts, because a voice sounds different on every device
SAVE_SECONDS = 10.0  # less clear speech than this is not saved
LOOK_SECONDS = 5.0  # less than this is not compared
MATCH = 0.6  # 56 people, one half of a meeting saved, the other half asked: 95 of 100 right, 2 wrong, 0 of 107 strangers got a name
AHEAD = 0.1  # the best saved voice must be this much more alike than the second best
_NUMBERED = re.compile(r"S\d+")
_DEFAULT_NAME = re.compile(r"speaker \d+", re.IGNORECASE)


def best_names(profiles: dict[str, dict], people: list[dict], taken: set[str] = frozenset(), refused: set[tuple[str, str]] = frozenset()) -> dict[str, str]:
    """{speaker key: name} for the speakers who sound clearly like one saved person. Each person is used once."""
    pairs = []
    for key, p in profiles.items():
        if p["seconds"] < LOOK_SECONDS:
            continue
        scores = sorted(((max(sum(a * b for a, b in zip(s["vector"], p["vector"])) for s in person["samples"]
                              if len(s["vector"]) == len(p["vector"])), person["name"])
                         for person in people if any(len(s["vector"]) == len(p["vector"]) for s in person["samples"])), reverse=True)
        if not scores or scores[0][0] < MATCH or (len(scores) > 1 and scores[0][0] - scores[1][0] < AHEAD):
            continue
        score, name = scores[0]
        if name.lower() not in taken and (key, name.lower()) not in refused:
            pairs.append((score, key, name))
    out: dict[str, str] = {}
    for _score, key, name in sorted(pairs, reverse=True):
        if name not in out.values():
            out[key] = name
    return out


def _read(audio: Path, spans: Any, models_dir: Path, settings: Settings, wanted: Any) -> dict[str, dict]:
    from ..transcription.voices import read_voices  # owner B

    return read_voices(audio, spans, models_dir, settings, wanted)


class Voices:
    def __init__(self, repo: Repository, paths: AppPaths, settings: Callable[[], Settings], read: Callable[..., dict[str, dict]] = _read) -> None:
        self._repo, self._paths, self._settings, self._read = repo, paths, settings, read
        self._lock = threading.RLock()
        self._tasks: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._asked: set[tuple[int, int, int]] = set()  # (meeting, transcript, revision) already looked at or waiting
        self._forgotten = 0  # a voice that is still being measured when the user deletes voices is not saved
        self._closed = False

    # ---- saved voices
    def enabled(self) -> bool:
        return self._settings().transcription.remember_voices

    def _load(self) -> dict:
        try:
            data = json.loads(self._repo.get_state(VOICES_KEY) or "{}")
        except ValueError:
            log.warning("the saved voices cannot be read")
            data = {}
        return {"revision": int(data.get("revision") or 0), "people": list(data.get("people") or [])}

    def _store(self, data: dict) -> None:
        data["revision"] += 1
        self._repo.set_state(VOICES_KEY, json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    def names(self) -> list[str]:
        return sorted((p["name"] for p in self._load()["people"]), key=str.lower)

    def forget(self, names: list[str] | None = None) -> None:
        """Delete the saved voices of these people, or of everybody."""
        with self._lock:
            self._forgotten += 1
            data = self._load()
            data["people"] = [] if names is None else [p for p in data["people"] if p["name"] not in names]
            self._store(data)

    # ---- learn
    def learn(self, meeting_id: int, key: str, name: str) -> None:
        """After the user named or renamed a speaker."""
        info = self._repo.get_transcript_info(meeting_id) if self.enabled() and _NUMBERED.fullmatch(key) else None
        if info is not None:
            self._add(lambda n=self._forgotten: self._learn(meeting_id, info.id, key, " ".join(name.split()), n))

    def _learn(self, meeting_id: int, transcript: int, key: str, name: str, forgotten: int) -> None:
        detail = self._repo.get_meeting(meeting_id)
        profile = None if _DEFAULT_NAME.fullmatch(name) else self._measure(meeting_id, [key]).get(key)
        if profile is not None and profile["seconds"] < SAVE_SECONDS:
            log.info("a voice was not saved: only %.0f s of clear speech", profile["seconds"])
            profile = None
        info = self._repo.get_transcript_info(meeting_id)
        if info is None or info.id != transcript:
            return  # transcribed again meanwhile: the key may be somebody else now
        with self._lock:
            if self._forgotten != forgotten or not self.enabled():
                return
            data = self._load()
            before = json.dumps(data)
            for p in data["people"]:  # the speaker had another name before: that was a mistake
                p["samples"] = [s for s in p["samples"] if (s["uid"], s["transcript"], s["key"]) != (detail.row.uid, transcript, key)]
            if profile is not None:
                person = next((p for p in data["people"] if p["name"].lower() == name.lower()), None)
                if person is None:
                    person = {"name": name, "samples": []}
                    data["people"].append(person)
                others = [s for s in person["samples"] if s["uid"] != detail.row.uid or s["transcript"] == transcript]  # one transcript of a meeting is enough
                person["samples"] = [*others, {"uid": detail.row.uid, "transcript": transcript, "key": key, **profile}][-SAMPLES:]
            data["people"] = [p for p in data["people"] if p["samples"]]
            if json.dumps(data) == before:
                return
            old = data["revision"]
            self._store(data)
            hints = self._hints(detail.row.uid)
            if hints.get("revision") == old:  # the other speakers of this meeting are other people: no need to look again
                self._store_hints(detail.row.uid, {**hints, "revision": data["revision"]})

    # ---- look
    def look(self, meeting_id: int) -> None:
        """Compare the unnamed speakers with the saved voices, once for each transcript and each change of the voices."""
        if not self.enabled():
            return
        data, info = self._load(), self._repo.get_transcript_info(meeting_id)
        if not data["people"] or info is None or not self._unnamed(meeting_id):
            return
        mark = (meeting_id, info.id, data["revision"])
        hints = self._hints(self._repo.get_meeting(meeting_id).row.uid)
        with self._lock:
            if mark in self._asked or (hints.get("transcript"), hints.get("revision")) == mark[1:]:
                return
            self._asked.add(mark)
        self._add(lambda: self._look(meeting_id))

    def _look(self, meeting_id: int) -> None:
        data, info, detail = self._load(), self._repo.get_transcript_info(meeting_id), self._repo.get_meeting(meeting_id)
        if info is None or not self.enabled():
            return
        old = self._hints(detail.row.uid)
        refused = old.get("refused", []) if old.get("transcript") == info.id else []  # a new transcript has new speakers
        profiles = self._measure(meeting_id, self._unnamed(meeting_id))
        taken = {s.name.lower() for s in detail.speakers}
        found = best_names(profiles, data["people"], taken, {(k, n) for k, n in refused})
        self._store_hints(detail.row.uid, {"transcript": info.id, "revision": data["revision"], "found": found, "refused": refused})

    def hints(self, meeting_id: int) -> dict[str, str]:
        """{speaker key: name} to ask the user about."""
        if not self.enabled():
            return {}
        detail, info = self._repo.get_meeting(meeting_id), self._repo.get_transcript_info(meeting_id)
        saved = self._hints(detail.row.uid)
        if info is None or saved.get("transcript") != info.id:
            return {}
        known, taken, open_ = set(self.names()), {s.name.lower() for s in detail.speakers}, self._unnamed(meeting_id)
        return {k: n for k, n in saved.get("found", {}).items() if k in open_ and n in known and n.lower() not in taken}

    def refuse(self, meeting_id: int, key: str) -> None:
        """The user says it is somebody else: never ask this again for this speaker."""
        uid = self._repo.get_meeting(meeting_id).row.uid
        with self._lock:
            hints = self._hints(uid)
            name = hints.get("found", {}).pop(key, None)
            if name is not None:
                hints["refused"] = [*hints.get("refused", []), [key, name.lower()]]
                self._store_hints(uid, hints)

    # ---- parts
    def _hints(self, uid: str) -> dict:
        try:
            return dict(json.loads(self._repo.get_state(HINTS_KEY.format(uid=uid)) or "{}"))
        except (ValueError, TypeError):
            return {}

    def _store_hints(self, uid: str, hints: dict) -> None:
        self._repo.set_state(HINTS_KEY.format(uid=uid), json.dumps(hints, ensure_ascii=False))

    def _unnamed(self, meeting_id: int) -> list[str]:
        return [s.key for s in self._repo.get_meeting(meeting_id).speakers if _NUMBERED.fullmatch(s.key) and _DEFAULT_NAME.fullmatch(s.name)]

    def _measure(self, meeting_id: int, wanted: list[str]) -> dict[str, dict]:
        detail = self._repo.get_meeting(meeting_id)
        folder = Path(detail.audio_dir)
        audio = next((p for p in (folder / "system.flac", folder / "system.wav") if p.is_file()), None)
        if not wanted or audio is None or detail.row.audio_state != AudioState.FINAL:
            return {}
        spans: dict[str, list[tuple[float, float]]] = {}
        for s in self._repo.get_segments(meeting_id):
            if _NUMBERED.fullmatch(s.speaker_key):
                spans.setdefault(s.speaker_key, []).append((s.start_ms / 1000, s.end_ms / 1000))
        return self._read(audio, spans, self._paths.models_dir, self._settings(), wanted)

    # ---- one background thread, one task after the other
    def _add(self, task: Callable[[], None]) -> None:
        with self._lock:
            if self._closed:
                return
            self._tasks.put(task)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="voices", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        while (task := self._tasks.get()) is not None:
            try:
                if not self._closed:
                    task()
            except Exception as e:  # noqa: BLE001 - only a suggestion: the meeting is complete without it
                if not self._closed:
                    log.warning("voices: %r", e)
            finally:
                self._tasks.task_done()

    def busy(self) -> bool:
        return self._tasks.unfinished_tasks > 0

    def wait(self) -> None:
        """Tests: until everything asked for so far is done."""
        self._tasks.join()

    def close(self) -> None:
        self._closed = True
        self._tasks.put(None)
