"""Remember voices (SP-7): saved only when it is on and the user gave a name; later meetings get a question, never a name."""
from __future__ import annotations

import json

import mr_fakes as fk
import pytest

from meetmerge.app.voices import AHEAD, MATCH, VOICES_KEY, Voices, best_names

SARA, OMAR, NOBODY = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]


class World:
    """Meetings whose speakers have the voices given here."""

    def __init__(self, env, tmp):
        self.env, self.tmp, self.sound, self.calls, self.seconds = env, tmp, {}, [], 30.0
        env.services.voices.close()
        env.services.voices = self.voices = Voices(env.repo, env.paths, env.services.settings, self.read)

    def on(self, value=True):
        s = self.env.services.settings()
        s.transcription.remember_voices = value
        self.env.store.save(s)

    def meeting(self, **voices):
        folder = self.tmp / f"audio{len(self.sound)}"
        folder.mkdir(parents=True)
        (folder / "system.flac").write_bytes(b"x")
        mid = fk.add_meeting(self.env.repo, "M", transcript=True, audio_dir=folder)
        self.sound[folder] = voices
        return mid

    def read(self, audio, spans, models_dir, settings, wanted):
        self.calls.append(sorted(wanted))
        assert set(spans) == {"S1", "S2"}  # never the microphone
        return {k: {"seconds": self.seconds, "vector": v} for k, v in self.sound[audio.parent].items() if k in wanted}

    def name(self, mid, key, name):
        self.env.repo.rename_speaker(mid, key, name)
        self.voices.learn(mid, key, name)
        self.voices.wait()

    def look(self, mid):
        self.voices.look(mid)
        self.voices.wait()
        return self.voices.hints(mid)


@pytest.fixture
def world(env):
    w = World(env, env.paths.home)
    yield w
    w.voices.close()


def test_off_by_default_nothing_is_measured_or_saved(world):
    assert not world.voices.enabled()
    mid = world.meeting(S1=SARA, S2=OMAR)
    world.name(mid, "S1", "Sara")
    assert world.look(mid) == {} and world.calls == [] and VOICES_KEY not in world.env.repo.state


def test_a_named_voice_is_suggested_later_and_never_filled_in(world):
    world.on()
    world.name(world.meeting(S1=SARA, S2=OMAR), "S1", "Sara")
    assert world.voices.names() == ["Sara"] and world.calls == [["S1"]]  # the unnamed speaker is not even measured
    later = world.meeting(S1=NOBODY, S2=SARA)
    assert world.look(later) == {"S2": "Sara"}
    assert [s.name for s in world.env.repo.list_speakers(later)] == ["Me", "Speaker 1", "Speaker 2"]
    assert NOBODY not in [s["vector"] for p in json.loads(world.env.repo.state[VOICES_KEY])["people"] for s in p["samples"]]
    count = len(world.calls)
    world.look(later)
    assert len(world.calls) == count  # once is enough
    world.name(later, "S2", "Sara")  # the user says yes
    assert world.voices.hints(later) == {} and len(world.voices._load()["people"][0]["samples"]) == 2


def test_no_is_remembered_even_when_more_voices_are_saved(world):
    world.on()
    first = world.meeting(S1=SARA, S2=OMAR)
    world.name(first, "S1", "Sara")
    later = world.meeting(S1=SARA, S2=OMAR)
    assert world.look(later) == {"S1": "Sara"}
    world.voices.refuse(later, "S1")
    assert world.voices.hints(later) == {}
    world.name(first, "S2", "Omar")
    assert world.look(later) == {"S2": "Omar"}


def test_a_corrected_name_moves_the_voice(world):
    world.on()
    mid = world.meeting(S1=SARA, S2=OMAR)
    world.name(mid, "S1", "Omar")
    world.name(mid, "S1", "Sara")
    assert world.voices.names() == ["Sara"]
    world.name(mid, "S1", "Speaker 1")  # back to no name
    assert world.voices.names() == []


def test_too_little_speech_is_not_saved(world):
    world.on()
    world.seconds = 6.0
    world.name(world.meeting(S1=SARA, S2=OMAR), "S1", "Sara")
    assert world.voices.names() == []


def test_deleted_voices_are_gone_and_do_not_come_back(world):
    world.on()
    mid = world.meeting(S1=SARA, S2=OMAR)
    world.name(mid, "S1", "Sara")
    world.name(mid, "S2", "Omar")
    later = world.meeting(S1=SARA, S2=OMAR)
    assert world.look(later) == {"S1": "Sara", "S2": "Omar"}
    world.voices.forget(["Sara"])
    assert world.voices.names() == ["Omar"] and world.voices.hints(later) == {"S2": "Omar"}
    normal = world.voices._read

    def slow(*a):  # the user deletes everything while a voice is being measured
        world.voices.forget()
        return normal(*a)

    world.voices._read = slow
    world.name(mid, "S1", "Sara")
    assert world.voices.names() == [] and "vector" not in world.env.repo.state[VOICES_KEY]


def test_switched_off_again_it_asks_nothing(world):
    world.on()
    world.name(world.meeting(S1=SARA, S2=OMAR), "S1", "Sara")
    later = world.meeting(S1=SARA, S2=OMAR)
    assert world.look(later)
    world.on(False)
    assert world.voices.hints(later) == {}


def test_a_failing_measurement_is_tried_once_and_harms_nothing(world):
    world.on()
    first = world.meeting(S1=SARA, S2=OMAR)
    world.name(first, "S1", "Sara")
    later, calls = world.meeting(S1=SARA, S2=OMAR), []

    def broken(*a):
        calls.append(1)
        raise OSError("no model")

    world.voices._read = broken
    assert world.look(later) == {} and world.look(later) == {} and calls == [1] and not world.voices.busy()


def person(name, *vectors):
    return {"name": name, "samples": [{"vector": list(v)} for v in vectors]}


def heard(*v, seconds=30.0):
    return {"seconds": seconds, "vector": list(v)}


def test_only_a_clear_match_counts():
    side = (1 - (MATCH + 0.01) ** 2) ** 0.5
    assert best_names({"S1": heard(MATCH + 0.01, side, 0)}, [person("Sara", SARA)]) == {"S1": "Sara"}
    assert best_names({"S1": heard(MATCH - 0.01, side, 0)}, [person("Sara", SARA)]) == {}
    assert best_names({"S1": heard(1, 0, 0, seconds=3.0)}, [person("Sara", SARA)]) == {}
    near = 1 - AHEAD / 2
    assert best_names({"S1": heard(1, 0, 0)}, [person("Sara", SARA), person("Sana", (near, 0.3, 0))]) == {}  # could be both
    assert best_names({"S1": heard(1, 0, 0)}, [person("Sara", OMAR, SARA)]) == {"S1": "Sara"}  # the best recording counts
    assert best_names({"S1": heard(0.9, 0.1, 0), "S2": heard(1, 0, 0)}, [person("Sara", SARA)]) == {"S2": "Sara"}  # one person, one speaker
    assert best_names({"S1": heard(1, 0, 0)}, [person("Sara", SARA)], taken={"sara"}) == {}
    assert best_names({"S1": heard(1.0, 0.0)}, [person("Sara", SARA)]) == {}  # another voice model: not comparable


def test_a_new_transcript_is_not_a_corrected_name(world):
    """After 'Transcribe again' the key S1 can be somebody else."""
    world.on()
    mid = world.meeting(S1=SARA, S2=OMAR)
    world.name(mid, "S1", "Sara")
    world.env.repo.save_transcript(mid, None, fk.sample_transcript(), "Me")
    world.sound[next(iter(world.sound))] = {"S1": OMAR, "S2": SARA}
    world.name(mid, "S1", "Omar")
    assert world.voices.names() == ["Omar", "Sara"]
