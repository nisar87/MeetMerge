"""The backup part of Settings, Storage (ST-8)."""
from __future__ import annotations

import pytest

from meetmerge.app.services import BackupChanged, BackupStatus
from meetmerge.ui.settings import storage
from meetmerge.ui.texts import t


@pytest.fixture
def page(app, pump):
    app.show_settings("storage")
    pump()
    return app.settings_window.page("storage")


def test_first_click_asks_for_the_folder_saves_it_and_starts(page, env, monkeypatch, tmp_path, pump):
    started = []
    monkeypatch.setattr(env.services, "backup_now", lambda: started.append(env.store.load().storage.backup_folder) or True)
    answers = ["", str(tmp_path)]
    monkeypatch.setattr(storage, "choose_folder", lambda *_a: answers.pop(0))
    assert page.backup_text.text() == t("STO_BACKUP_NEVER")
    page.backup_button.click()
    pump()
    assert not started, "cancelled"
    page.backup_button.click()
    pump()
    page.backup_button.click()
    pump()
    assert started == [str(tmp_path)] * 2 and not answers


def test_progress_result_and_errors_are_shown(page, app, env, pump):
    def show(**status):
        env.services._backup_status = BackupStatus(**status)
        env.services._emit(BackupChanged())
        pump()
        return page.backup_text.text(), page.backup_error.text() if page.backup_error.isVisible() else ""

    assert show(running=True, percent=40) == (t("STO_BACKUP_RUNNING", p=40), "") and not page.backup_button.isEnabled()
    text, error = show(last="2026-12-25T07:30:12Z")
    assert "25 Dec 2026" in text and not error and page.backup_button.isEnabled()
    seen = {show(error=code, need=need)[1] for code, need in (("no_folder", 0), ("no_space", 10**9), ("inside", 0), ("other_data", 0),
                                                              ("stopped", 0), ("damaged", 0))}
    assert len(seen) == 6 and "" not in seen and not any("{" in s for s in seen)
    assert show(error="failed")[1] == show(error="no_folder")[1]


def test_a_failing_daily_backup_is_told_in_the_tray(app, env, pump):
    env.services._emit(BackupChanged())
    pump()
    assert app.tray.messages == []
    env.services._emit(BackupChanged(warn=True))
    pump()
    assert app.tray.messages[-1][0] == t("TRAY_MSG_BACKUP_FAILED")


def test_the_check_runs_at_the_start_and_later(app, env, monkeypatch, pump):
    calls = []
    monkeypatch.setattr(env.services, "backup_if_due", lambda: calls.append(1))
    app.start(first_run=False, in_tray=True)
    pump()
    assert calls == [1] and app._backup_timer.isActive()
