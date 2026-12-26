"""A local transcription that hangs is ended and tried again; one that works slowly is left alone."""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

from transcription_helpers import Clock, clock, make_meeting, paths, repo, store  # noqa: F401
from meetmerge.contracts.types import JobState, ReasonCode
from meetmerge.transcription import queue as Q
from meetmerge.transcription.queue import JobQueue, StallWatch

MINUTE = 60.0


class Worker:
    """`cpu` / `data`: work done per minute of the pretended clock."""

    pid = 1

    def __init__(self, now):
        self.now, self.cpu, self.data, self.lines, self.code, self.terminated = now, 0.0, 0, [], None, False

    def work_done(self):
        minutes = self.now[0] / MINUTE
        return self.cpu * minutes, int(self.data * minutes)

    def poll(self):
        return self.code

    def read_progress(self):
        lines, self.lines = self.lines, []
        return lines

    def stderr_tail(self):
        return ""

    def terminate(self):
        self.terminated, self.code = True, -9


def run(watch, now, minutes, lines=lambda _m: []):
    """Minutes until it is called stuck, or None."""
    for m in range(1, minutes + 1):
        for _ in range(4):
            now[0] += 15.0
            if watch.stuck(lines(m)):
                return m
    return None


@pytest.fixture
def now():
    return [0.0]


@pytest.fixture
def made(now):
    w = Worker(now)
    return w, lambda ms=3_600_000: StallWatch(w, ms, lambda: now[0])


def test_no_progress_and_no_work_is_stuck_after_15_minutes(made, now):
    w, watch = made
    w.cpu = 0.1  # threads that only wait
    assert run(watch(), now, 60) in (15, 16)


def test_silent_work_goes_on_until_the_long_limit(made, now):
    w, watch = made
    w.cpu = 50.0
    assert run(watch(), now, 230) is None  # separating the voices of a long meeting reports nothing
    assert run(watch(), now, 400) in (240, 241)  # 2 hours + 2 x 1 hour


def test_a_download_is_work_and_a_repeated_line_is_no_progress(made, now):
    w, watch = made
    w.data = 5 * 1024 * 1024
    assert run(watch(), now, 60) is None
    w.data = 0
    same = {"type": "progress", "stage": "preparing", "fraction": 0.3}
    assert run(watch(), now, 60, lambda _m: [same]) in (15, 16, 17)
    assert run(watch(), now, 120, lambda m: [{"stage": "transcribing", "fraction": m // 10 / 100}]) is None


def test_sleep_of_the_pc_does_not_count(made, now):
    _w, watch = made
    s = watch()
    for _ in range(5):
        now[0] += 8 * 3600
        assert not s.stuck([])


def test_when_work_cannot_be_measured_only_the_long_limit_counts(made, now):
    w, watch = made
    w.work_done = lambda: None
    assert run(watch(), now, 200) is None


def test_the_queue_ends_a_stuck_job_tries_again_and_then_gives_up(paths, repo, store, make_meeting, clock, now):  # noqa: F811
    started = []

    def start(_ctl, _engine, _test):
        started.append(Worker(now))
        return started[-1]

    q = JobQueue(paths, repo, store, clock=clock, start_worker=start)
    q._monotonic = lambda: now[0]
    job, second = q.enqueue(make_meeting()), q.enqueue(make_meeting())

    def minutes(n):
        for _ in range(n):
            now[0] += MINUTE
            q.tick()

    q.tick()
    minutes(10)
    assert repo.get_job(job.id).state == JobState.RUNNING
    minutes(6)
    got = repo.get_job(job.id)
    assert started[0].terminated and got.state == JobState.RETRY_WAIT and got.reason == ReasonCode.LOCAL_STUCK
    assert "15 minutes" in got.reason_detail
    assert repo.get_job(second.id).state == JobState.RUNNING, "the next meeting is not held up"
    for _ in range(12):
        clock.advance(60)
        minutes(17)
    assert repo.get_job(job.id).state == JobState.FAILED and repo.get_job(job.id).attempt == got.max_attempts
    assert all(w.terminated for w in started)


def test_the_engine_test_ends_too(paths, repo, store, now, monkeypatch):  # noqa: F811
    w = Worker(now)
    q = JobQueue(paths, repo, store, start_worker=lambda *_a: w)
    q._monotonic = lambda: now[0]
    monkeypatch.setattr(Q.time, "sleep", lambda _s: now.__setitem__(0, now[0] + 30))
    result = q.test_engine("local")
    assert not result.ok and "stuck" in result.detail and w.terminated


def test_the_work_of_a_real_process_and_its_child_is_measured():
    code = "import subprocess,sys;subprocess.run([sys.executable,'-c',{!r}])"
    busy, idle = (subprocess.Popen([sys.executable, "-c", code.format(c)]) for c in ("while True: pass", "import time;time.sleep(60)"))
    try:
        time.sleep(3)  # both have started
        a = Q._work_done(busy.pid)[0], Q._work_done(idle.pid)[0]
        time.sleep(4)
        b = Q._work_done(busy.pid)[0], Q._work_done(idle.pid)[0]
        assert b[0] - a[0] > 0.04 >= b[1] - a[1]  # 1 % of 4 seconds
    finally:
        Q._kill_process_tree(busy.pid)
        Q._kill_process_tree(idle.pid)
