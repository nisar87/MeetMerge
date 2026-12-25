"""TimelineClock and StreamAligner: the pad/trim rule of ARCHITECTURE 5.3, without devices or files."""
from __future__ import annotations

import numpy as np

from meetmerge.audio.testing import ManualClock
from meetmerge.audio.timeline import StreamAligner, TimelineClock

RATE = 16000


def ones(ms: int) -> np.ndarray:
    return np.ones(RATE * ms // 1000, dtype=np.int16)


def total(actions) -> int:
    return sum(a if isinstance(a, int) else len(a) for a in actions)


def test_clock_excludes_pauses():
    mc = ManualClock()
    clock = TimelineClock(mc)
    assert clock.now_ms() == 0 and not clock.started
    clock.start()
    mc.advance(2.0)
    assert clock.now_ms() == 2000
    clock.pause()
    mc.advance(10.0)
    assert clock.now_ms() == 2000 and clock.paused
    clock.resume()
    mc.advance(1.5)
    assert clock.now_ms() == 3500
    assert abs(clock.at_s(mc() - 0.5) - 3.0) < 1e-9
    assert clock.at_s(mc() + 99) == clock.now_s()  # never ahead of the present


def test_clock_pause_at_exact_position():
    mc = ManualClock()
    clock = TimelineClock(mc)
    clock.start()
    mc.advance(1.0)
    clock.pause(1.05)  # the files were padded to 1.05 s
    assert clock.now_s() == 1.05
    clock.resume()
    mc.advance(1.0)
    assert abs(clock.now_s() - 2.05) < 1e-9


def run_stream(aligner: StreamAligner, script, tick_ms: int = 100):
    """script: list of delivered ms per tick. Returns (all actions, all events)."""
    now = 0.0
    aligner.reset(now)
    actions, events = [], []
    for i, ms in enumerate(script, start=1):
        now = i * tick_ms / 1000
        expected = int(now * RATE)
        a, e = aligner.step(ones(ms), expected, now, arrival_s=now, expected_at_arrival=expected)
        actions += a
        events += e
    return actions, events


def test_steady_stream_is_never_touched():
    al = StreamAligner(RATE, 100)
    actions, events = run_stream(al, [100] * 50)
    assert events == []
    assert all(not isinstance(a, int) for a in actions)
    assert al.written == 5 * RATE


def test_no_padding_before_300_ms_without_data():
    al = StreamAligner(RATE, 100)
    actions, _ = run_stream(al, [100] * 10 + [0, 0])  # 200 ms without data
    assert al.padded_total == 0
    assert al.written == RATE


def test_gap_is_filled_and_reported_once_when_it_ends():
    al = StreamAligner(RATE, 100)
    actions, events = run_stream(al, [100] * 10 + [0] * 30 + [100] * 10)
    gaps = [e for e in events if e.kind == "gap_filled"]
    assert len(gaps) == 1
    assert 950 <= gaps[0].t_ms <= 1000
    assert 2800 <= gaps[0].detail["ms"] <= 3000
    # the file follows the clock within the tolerance at the end
    assert abs(al.written - 5 * RATE) <= al.tolerance


def test_short_gap_is_filled_without_event():
    al = StreamAligner(RATE, 100)
    _, events = run_stream(al, [100] * 10 + [0] * 6 + [100] * 10)
    assert al.padded_total > 0
    assert events == []


def test_late_burst_after_padded_gap_is_trimmed_from_its_old_end():
    al = StreamAligner(RATE, 100)
    now = 0.0
    al.reset(now)
    for i in range(1, 11):
        now = i * 0.1
        al.step(ones(100), int(now * RATE), now, arrival_s=now, expected_at_arrival=int(now * RATE))
    for i in range(11, 16):  # 500 ms nothing: padded after 300 ms
        now = i * 0.1
        al.step(ones(0), int(now * RATE), now)
    assert al.padded_total > 0
    now = 1.6
    burst = np.arange(RATE * 600 // 1000, dtype=np.int16)  # the missing 500 ms + the current 100 ms
    actions, events = al.step(burst, int(now * RATE), now, arrival_s=now, expected_at_arrival=int(now * RATE))
    trims = [e for e in events if e.kind == "drift_trim"]
    assert len(trims) == 1 and trims[0].detail["after_gap"] is True
    kept = [a for a in actions if not isinstance(a, int)][0]
    assert kept[-1] == burst[-1], "the newest audio must be kept"
    assert al.written - int(now * RATE) <= al.tolerance  # at most the tolerance ahead
    assert al.written - int(now * RATE) >= 0


def test_stream_running_fast_is_trimmed_in_small_steps():
    al = StreamAligner(RATE, 100)
    _, events = run_stream(al, [102] * 200)  # 2 % fast for 20 s
    trims = [e for e in events if e.kind == "drift_trim"]
    assert trims
    assert all(t.detail["ms"] <= 60 for t in trims)
    assert abs(al.written - 20 * RATE) <= al.tolerance


def test_stream_that_stays_behind_while_delivering_is_padded_after_two_seconds():
    al = StreamAligner(RATE, 100)
    # 250 ms of audio are lost in a 200 ms stall (too short for the idle rule), then data flows again
    actions, events = run_stream(al, [100] * 10 + [0, 0] + [50] + [100] * 40)
    lag = [e for e in events if e.kind == "gap_filled" and e.detail.get("reason") == "lag"]
    assert len(lag) == 1
    assert abs(al.written - int(5.3 * RATE)) <= al.tolerance


def test_first_data_is_placed_by_arrival_time():
    al = StreamAligner(RATE, 100)
    al.reset(0.0)
    # the device needs 200 ms before its first 20 ms chunk arrives
    actions, _ = al.step(ones(20), int(0.2 * RATE), 0.2, arrival_s=0.2, expected_at_arrival=int(0.2 * RATE))
    assert isinstance(actions[0], int) and actions[0] == int(0.18 * RATE)
    assert al.written == int(0.2 * RATE)


def test_finish_pads_to_target_and_closes_open_gap():
    al = StreamAligner(RATE, 100)
    now = 0.0
    al.reset(now)
    for i in range(1, 31):
        now = i * 0.1
        al.step(ones(0), int(now * RATE), now)
    pad, events = al.finish(3 * RATE)
    assert al.written == 3 * RATE
    assert pad == 3 * RATE - (al.written - pad)
    assert [e.kind for e in events] == ["gap_filled"]
    assert events[0].t_ms == 0


def test_the_clock_does_not_step_back_when_a_pause_ends():
    from meetmerge.audio.timeline import TimelineClock

    for uptime in (100.1, 5_000.3, 90_000.7, 9_000_000.9):
        for i in range(2000):
            now = [uptime + i * 0.0157]
            clock = TimelineClock(lambda: now[0])
            clock.start()
            now[0] += 1.6
            clock.pause(position_s=i / 1000)
            before = clock.now_ms()
            now[0] += 0.5
            clock.resume()
            assert clock.now_ms() == before == i
