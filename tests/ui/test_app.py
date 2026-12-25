"""One app per data folder: the second start asks the first to show its window."""
from __future__ import annotations

from meetmerge.app.main import SingleInstance
from meetmerge.contracts.paths import AppPaths


def test_second_instance_is_refused_and_wakes_the_first(mr_home, qtbot):
    shown = []
    first = SingleInstance(AppPaths(mr_home))
    first.on_show = lambda: shown.append(True)
    assert first.acquire()
    second = SingleInstance(AppPaths(mr_home))
    assert not second.acquire()
    qtbot.waitUntil(lambda: bool(shown), timeout=3000)
    first.release()
    assert second.acquire()
    second.release()
