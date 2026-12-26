"""The second look at the speakers (job_script.refine_turns), with made-up voices instead of a model."""
from __future__ import annotations

import numpy as np
import pytest

from meetmerge.transcription import job_script as js

ANNA, BEN, CARL = np.eye(6)[0], np.eye(6)[1], np.eye(6)[2]


def voice_of(truth):
    """voice(start, end) for a timeline [(start, end, person)]: the mix of everybody who speaks in it, never exactly the same."""
    def voice(a, b):
        v = sum((max(0.0, min(b, y) - max(a, x)) * p for x, y, p in truth), np.zeros(6))
        v = v + 0.15 * (b - a) * np.random.default_rng(int(a * 1000)).normal(size=6)
        return v / np.linalg.norm(v)
    return voice


def who_at(turns, t):
    return next((s for a, b, s in turns if a <= t < b), None)


def test_labels_of_one_person_are_joined():
    truth = [(0, 20, ANNA), (20, 40, BEN), (40, 60, ANNA), (60, 80, BEN)]
    out = js.refine_turns([(0, 20, 0), (20, 40, 1), (40, 60, 2), (60, 80, 3)], voice_of(truth))
    assert [who_at(out, t) for t in (10, 30, 50, 70)] == [0, 1, 0, 1]
    assert len({s for _a, _b, s in out}) == 2


def test_different_people_stay_apart_also_with_little_speech():
    truth = [(0, 30, ANNA), (30, 60, BEN), (60, 65, CARL)]
    out = js.refine_turns([(0, 30, 0), (30, 60, 1), (60, 65, 2)], voice_of(truth))
    assert [who_at(out, t) for t in (10, 45, 62)] == [0, 1, 2]


def test_a_remark_inside_another_turn_is_found():
    truth = [(0, 20, ANNA), (20, 23, BEN), (23, 40, ANNA), (40, 60, BEN)]
    out = js.refine_turns([(0, 40, 0), (40, 60, 1)], voice_of(truth))
    assert [who_at(out, t) for t in (10, 21.5, 30, 50)] == [0, 1, 0, 1]


def test_with_a_fixed_number_of_speakers_nobody_is_joined():
    same = voice_of([(0, 40, ANNA)])
    turns = [(0, 20, 0), (20, 40, 1)]
    assert len({s for *_x, s in js.refine_turns(turns, same)}) == 1
    pieces = voice_of([(0, 20, ANNA), (20, 40, 0.8 * ANNA + 0.6 * BEN)])  # alike, but the user said two people
    assert len({s for *_x, s in js.refine_turns(turns, pieces, join=False)}) == 2


def test_the_result_covers_the_speech_once_and_in_order():
    turns = [(0.0, 10.0, 0), (8.0, 15.0, 1), (15.3, 15.7, 0), (30.0, 41.3, 1)]
    out = js.refine_turns(turns, voice_of([(0, 9, ANNA), (9, 15, BEN), (15, 16, ANNA), (30, 42, BEN)]))
    assert all(a < b for a, b, _s in out) and all(x[1] <= y[0] + 1e-6 for x, y in zip(out, out[1:]))
    assert sum(b - a for a, b, _s in out) == pytest.approx(15.0 + 0.4 + 11.3)
    assert all(isinstance(s, int) for *_x, s in out)


@pytest.mark.parametrize("turns", [[], [(0.0, 0.2, 0)], [(0.0, 0.2, 0), (5.0, 9.0, 1)]])
def test_without_usable_voices_the_turns_come_back_unchanged(turns):
    assert js.refine_turns(turns, lambda a, b: None) == turns


def test_one_person_talking_alone_stays_one_person():
    out = js.refine_turns([(0, 30, 0), (30, 60, 1), (60, 63, 2), (70, 120, 0)], voice_of([(0, 120, ANNA)]))
    assert {s for *_x, s in out} == {0}


def test_quiet_speech_that_the_first_pass_missed_gets_its_own_voice():
    truth = [(0, 20, ANNA), (22, 26, BEN), (30, 50, BEN), (50, 60, ANNA)]
    turns = [(0, 20, 0), (30, 50, 1), (50, 60, 0)]
    assert who_at(js.refine_turns(turns, voice_of(truth)), 24) is None  # without the words nobody is known there ...
    assert who_at(js.refine_turns(turns, voice_of(truth), spoken=[(22.0, 26.0)]), 24) == 1  # ... and Anna, the nearest, is wrong


def test_spoken_runs_leave_out_lone_words():
    w = lambda *times: {"words": [{"start": a, "end": b, "text": "x"} for a, b in times]}
    assert js.spoken_runs([w((0, 0.3), (0.4, 1.0), (5.0, 6.0), (8.0, 8.4), (8.5, 9.0)), {"text": "no words"}, w((10, 10.1), (10.1, 10.3))]) == [(0.0, 1.0), (8.0, 9.0)]


def test_a_label_mixed_from_unclear_moments_goes_and_its_speech_returns_to_the_people():
    truth = [(0, 30, ANNA), (30, 60, BEN), (60, 62, ANNA), (62, 64, BEN), (64, 66, ANNA), (66, 68, BEN)]
    turns = [(0, 30, 0), (30, 60, 1), (60, 62, 2), (62.1, 64, 2), (64.1, 66, 2), (66.1, 68, 2)]
    out = js.refine_turns(turns, voice_of(truth))
    assert {s for *_x, s in out} == {0, 1}
    assert [who_at(out, t) for t in (61, 63, 65, 67)] == [0, 1, 0, 1]


def test_two_alike_people_who_both_speak_a_lot_are_not_joined():
    dora = 0.65 * ANNA + np.sqrt(1 - 0.65**2) * CARL  # 0.65 like Anna: enough for a short label, not for a long one
    out = js.refine_turns([(0, 60, 0), (60, 120, 1)], voice_of([(0, 60, ANNA), (60, 120, dora)]))
    assert [who_at(out, t) for t in (30, 90)] == [0, 1]


def test_where_the_first_pass_heard_nobody_an_unclear_voice_goes_to_the_nearest_person():
    unclear = (ANNA + BEN) / np.sqrt(2)
    truth = [(0, 20, ANNA), (22, 24, unclear), (40, 60, BEN)]
    out = js.refine_turns([(0, 20, 0), (40, 60, 1)], lambda a, b: unclear if 21 < a < 25 else voice_of(truth)(a, b), spoken=[(22.0, 24.0)])
    assert who_at(out, 23) == 0


def test_a_real_person_in_a_short_recording_is_not_taken_for_a_mixed_label():
    """The two pieces of Ben are little alike (0.3), but they are a third of all speech."""
    ben2 = 0.3 * BEN + np.sqrt(1 - 0.3**2) * CARL
    truth = [(0, 10, ANNA), (10, 13, BEN), (13, 16, ANNA), (16, 19, ben2)]
    out = js.refine_turns([(0, 10, 0), (10, 13, 1), (13, 16, 0), (16, 19, 1)], voice_of(truth))
    assert [who_at(out, t) for t in (5, 11.5, 14.5, 17.5)] == [0, 1, 0, 1]


def test_a_quiet_person_with_an_own_voice_is_not_joined_to_a_similar_one():
    dora = 0.57 * ANNA + np.sqrt(1 - 0.57**2) * CARL  # with the noise of voice_of 0.6 to 0.7 like Anna
    truth = [(0, 60, ANNA), (60, 65, dora), (65, 100, ANNA), (100, 105, dora)]
    out = js.refine_turns([(0, 60, 0), (60, 65, 1), (65, 100, 0), (100, 105, 1)], voice_of(truth))
    assert [who_at(out, t) for t in (30, 62, 80, 102)] == [0, 1, 0, 1]


def test_two_people_under_one_label_are_parted():
    truth = [(0, 6, ANNA), (7, 13, BEN), (14, 20, ANNA), (21, 27, CARL)]
    out = js.refine_turns([(0, 6, 0), (7, 13, 0), (14, 20, 0), (21, 27, 1)], voice_of(truth))
    a, b, a2, c = (who_at(out, t) for t in (3, 10, 17, 24))
    assert a == a2 and len({a, b, c}) == 3
    fixed = js.refine_turns([(0, 6, 0), (7, 13, 0), (14, 20, 0), (21, 27, 1)], voice_of(truth), join=False)
    assert len({s for *_x, s in fixed}) == 2, "the user said how many people there are"
