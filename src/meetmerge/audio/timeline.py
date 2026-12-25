"""Recorded time and stream alignment (ARCHITECTURE 5.3). Pure logic: no devices, no files, no threads.

`TimelineClock` gives the recorded time of a meeting (pauses excluded) from an injectable monotonic clock.
`StreamAligner` decides, for one stream and one writer tick, how many zero frames to insert and how many
delivered frames to drop so that the stream's file stays within the tolerance of the clock.

Two deliberate refinements of the rule as written in 5.3 (both reported to the architect):

* A trim drops the OLDEST frames of the tick, not the newest. After a real gap the file already holds
  zeros for the time of the late audio, so the old part of a burst has no place left; keeping the newest
  part keeps what follows at its true time (within the tolerance).
* A stream that keeps delivering but stays behind the clock by more than the tolerance for `lag_ms`
  (default 2 s) is padded as well. Without this a short stall (under the 300 ms idle limit) with lost
  audio would leave the stream behind for the rest of the meeting.

The first data of a newly opened source is placed by its arrival time (padding zeros in front), because a
device needs 40 to 200 ms before it delivers anything (spike 02/04).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

MonotonicClock = Callable[[], float]

IDLE_MS_DEFAULT = 300
LAG_MS_DEFAULT = 2000
GAP_EVENT_MS = 1000  # a gap longer than this is logged as one 'gap_filled' event when it ends


class TimelineClock:
    """Recorded time since the start of a meeting, pauses excluded."""

    def __init__(self, clock: MonotonicClock = time.monotonic) -> None:
        self._clock = clock
        self._origin: float | None = None  # monotonic time that corresponds to recorded time 0
        self._frozen: float | None = None  # recorded seconds while paused (or before start)

    def raw(self) -> float:
        """The underlying monotonic clock (seconds). Chunk arrival times are on this clock."""
        return self._clock()

    def start(self) -> None:
        self._origin = self._clock()
        self._frozen = None

    @property
    def started(self) -> bool:
        return self._origin is not None

    @property
    def paused(self) -> bool:
        return self._frozen is not None

    def now_s(self) -> float:
        if self._frozen is not None:
            return self._frozen
        if self._origin is None:
            return 0.0
        return max(0.0, self._clock() - self._origin)

    def now_ms(self) -> int:
        # + 1 microsecond: clock - (clock - 1.6) can be 1.5999999..., and time must not step back 1 ms after a pause
        return int(self.now_s() * 1000 + 0.001)

    def at_s(self, monotonic_time: float) -> float:
        """Recorded seconds at a given monotonic time (for chunk arrival times). Clamped to the present."""
        if self._frozen is not None:
            return self._frozen
        if self._origin is None:
            return 0.0
        return max(0.0, min(monotonic_time, self._clock()) - self._origin)

    def pause(self, position_s: float | None = None) -> None:
        """Stop the clock. `position_s` sets the recorded time exactly (the frame count the files were
        padded to), so files and clock agree to the sample while paused."""
        if self._frozen is not None:
            return
        self._frozen = self.now_s() if position_s is None else max(0.0, position_s)

    def resume(self, at: float | None = None) -> None:
        """Go on from the frozen position. `at`: the monotonic moment that position belongs to (default: now)."""
        if self._frozen is None:
            return
        self._origin = (self._clock() if at is None else at) - self._frozen
        self._frozen = None


@dataclass(frozen=True, slots=True)
class AlignEvent:
    kind: str  # 'gap_filled' | 'drift_trim'
    t_ms: int  # recorded time the event refers to (start of the gap / position of the trim)
    detail: dict = field(default_factory=dict)


class StreamAligner:
    """Pad/trim decisions for one stream. The caller writes exactly what `step` returns, in order:
    an `int` means that many zero frames, an array means those samples."""

    def __init__(
        self,
        rate: int,
        tolerance_ms: int = 100,
        *,
        idle_ms: int = IDLE_MS_DEFAULT,
        lag_ms: int = LAG_MS_DEFAULT,
    ) -> None:
        self.rate = rate
        self.tolerance = max(1, int(rate * tolerance_ms / 1000))
        self._idle_s = idle_ms / 1000.0
        self._lag_s = lag_ms / 1000.0
        self.written = 0  # frames this stream has in its file (as decided here)
        self.padded_total = 0
        self.trimmed_total = 0
        self._ref_s: float | None = None  # idle time is measured from here until data arrives
        self._last_data_s: float | None = None
        self._lag_since_s: float | None = None
        self._new_source = True
        self._gap_frames = 0
        self._gap_start_frame = 0

    # ------------------------------------------------------------------ control

    def reset(self, now_s: float) -> None:
        """Call at start and at resume: idle time starts now, the next data is placed by arrival time."""
        self._ref_s = now_s
        self._last_data_s = None
        self._lag_since_s = None
        self._new_source = True

    def new_source(self) -> None:
        """The next data comes from a newly opened device: place it by its arrival time."""
        self._new_source = True
        self._lag_since_s = None

    # ------------------------------------------------------------------ the rule

    def step(
        self,
        samples: np.ndarray,
        expected_now: int,
        now_s: float,
        *,
        arrival_s: float | None = None,
        expected_at_arrival: int | None = None,
    ) -> tuple[list[np.ndarray | int], list[AlignEvent]]:
        """One writer tick. `samples`: what the stream delivered since the last tick (may be empty).
        `expected_now`: frames the file should hold now. `now_s`: monotonic time. `arrival_s` and
        `expected_at_arrival`: arrival time of the newest chunk and the expected frame count then."""
        out: list[np.ndarray | int] = []
        events: list[AlignEvent] = []
        if self._ref_s is None:
            self._ref_s = now_s
        n = len(samples)
        tol = self.tolerance

        if n == 0:
            idle_since = self._last_data_s if self._last_data_s is not None else self._ref_s
            deficit = expected_now - self.written
            if deficit > tol and now_s - idle_since >= self._idle_s:
                self._pad(deficit - tol // 2, out)
            return out, events

        if self._new_source:
            self._new_source = False
            if expected_at_arrival is not None:
                front = expected_at_arrival - n - self.written
                if front > 0:
                    self._pad(front, out)
        self._last_data_s = arrival_s if arrival_s is not None else now_s

        deficit = expected_now - (self.written + n)
        if deficit < -tol:
            drop = min(n, -deficit - tol // 2)
            events.append(
                AlignEvent(
                    "drift_trim",
                    self._ms(self.written),
                    {"frames": int(drop), "ms": self._ms(drop), "after_gap": self._gap_frames > 0},
                )
            )
            samples = samples[drop:]
            self.trimmed_total += drop
        self._close_gap(events)
        if len(samples):
            out.append(samples)
            self.written += len(samples)

        deficit = expected_now - self.written
        if deficit > tol:
            if self._lag_since_s is None:
                self._lag_since_s = now_s
            elif now_s - self._lag_since_s >= self._lag_s:
                pad = deficit - tol // 2
                events.append(
                    AlignEvent(
                        "gap_filled",
                        self._ms(self.written),
                        {"frames": int(pad), "ms": self._ms(pad), "reason": "lag"},
                    )
                )
                out.append(int(pad))
                self.written += pad
                self.padded_total += pad
                self._lag_since_s = None
        else:
            self._lag_since_s = None
        return out, events

    def finish(self, target_frames: int) -> tuple[int, list[AlignEvent]]:
        """At pause and stop: zero frames needed to reach `target_frames` (never negative: the caller
        chooses the target as the largest of the clock and both streams)."""
        events: list[AlignEvent] = []
        pad = max(0, target_frames - self.written)
        if pad:
            if self._gap_frames:
                self._gap_frames += pad
            self.written += pad
            self.padded_total += pad
        self._close_gap(events)
        return pad, events

    # ------------------------------------------------------------------ helpers

    def _ms(self, frames: int) -> int:
        return int(frames * 1000 / self.rate)

    def _pad(self, frames: int, out: list) -> None:
        if frames <= 0:
            return
        if self._gap_frames == 0:
            self._gap_start_frame = self.written
        self._gap_frames += frames
        out.append(int(frames))
        self.written += frames
        self.padded_total += frames

    def _close_gap(self, events: list[AlignEvent]) -> None:
        if self._gap_frames:
            ms = self._ms(self._gap_frames)
            if ms > GAP_EVENT_MS:
                events.append(
                    AlignEvent(
                        "gap_filled",
                        self._ms(self._gap_start_frame),
                        {"frames": int(self._gap_frames), "ms": ms, "reason": "no_data"},
                    )
                )
            self._gap_frames = 0
