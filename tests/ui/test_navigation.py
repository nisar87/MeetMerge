"""The single window: sidebar navigation, the Overview page and its numbers, Stop reachable from
every page, and leaving Settings with unsaved changes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import mr_fakes as fk
import pytest

from meetmerge.contracts.recorder import RecorderState, SilenceWarning
from meetmerge.contracts.types import StreamKind
from meetmerge.ui import theme
from meetmerge.ui.overview import gather, week_start
from meetmerge.ui.texts import t

PAGES = ("overview", "meetings", "jobs", "settings")


def go(app, pump, page):
    app.window.sidebar.buttons[page].click()
    pump()


def utc(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_start_page_and_sidebar_navigation(app, env, pump):
    w = app.window
    assert w.current_page == "overview" and w.stack.currentWidget() is w.overview
    for page in (*PAGES, "overview"):
        go(app, pump, page)
        assert w.current_page == page and w.stack.currentWidget() is w.pages[page]
        assert w.pages[page].isVisible()
        assert [n for n, b in w.sidebar.buttons.items() if b.isChecked()] == [page]
    go(app, pump, "overview")  # a second click keeps the tick
    assert w.sidebar.buttons["overview"].isChecked()


def test_overview_states(app, env, pump):
    panel = app.window.panel
    assert panel.state_label.text() == t("REC_STATE_IDLE") and not panel.timer_label.isVisible()
    assert app.window.sidebar.status_label.text() == t("REC_STATE_IDLE")
    assert not app.window.sidebar.stop_button.isVisible()
    panel.start_stop.click()
    pump()
    assert panel.state_label.text() == t("REC_STATE_RECORDING") and panel.timer_label.isVisible()
    assert panel.pause_button.isVisible() and app.window.sidebar.stop_button.isVisible()
    env.recorder.emit(SilenceWarning(StreamKind.SYSTEM, True, 75))
    pump()
    assert "silent_spk" in panel.banner_keys() and not app.window.strip.isVisible()


@pytest.mark.parametrize("page", PAGES)
def test_stop_and_warnings_reachable_on_every_page(app, env, pump, page):
    app.window.panel.start_stop.click()
    pump()
    env.recorder.emit(SilenceWarning(StreamKind.SYSTEM, True, 75))
    go(app, pump, page)
    shown = app.window.panel if page == "overview" else app.window.strip
    assert shown.isVisible() and "silent_spk" in shown.banner_keys()
    stop = app.window.sidebar.stop_button
    assert stop.isVisible() and stop.isEnabled() and stop.text()
    stop.click()
    env.services.wait_background(5)
    pump()
    assert env.recorder.state() == RecorderState.IDLE
    assert not stop.isVisible() and not app.window.strip.isVisible()


def test_overview_numbers_are_real(app, env, pump):
    now = datetime.now().astimezone()
    fk.add_meeting(env.repo, "This week", started_at=utc(now), duration_ms=3_600_000)
    old = fk.add_meeting(env.repo, "Older", started_at=utc(week_start(now) - timedelta(days=2)), duration_ms=1_800_000)
    env.queue.enqueue(old)
    stats = gather(app.ctx)
    assert (stats.week, stats.total_ms, stats.waiting) == (1, 5_400_000, 1)
    assert stats.free_bytes == env.services.free_bytes() or stats.free_bytes > 0
    app.ctx.changed()
    pump()
    values = app.window.overview.values
    assert values["week"].text() == "1" and values["hours"].text() == "1.5 h" and values["waiting"].text() == "1"
    assert app.window.sidebar.buttons["jobs"].count.text() == "1"


def test_recent_meeting_card_opens_the_meeting(app, env, pump):
    mid = fk.add_meeting(env.repo, "Card meeting", transcript=True)
    app.ctx.changed()
    pump()
    card = app.window.overview.cards[0]
    assert "Card meeting" in card.accessibleName()
    card.click()
    pump()
    assert app.window.current_page == "meetings" and app.window.page.meeting_id == mid


@pytest.mark.parametrize("page", ["overview", "meetings", "jobs"])
def test_leaving_unsaved_settings_asks(app, env, asked, pump, page):
    go(app, pump, "settings")
    settings = app.settings_window
    settings.page("general").name_edit.setText("Changed")
    asked.answer = False
    go(app, pump, page)
    assert asked == ["ask"] and app.window.current_page == "settings" and settings.is_dirty
    assert app.window.sidebar.buttons["settings"].isChecked()
    asked.answer = True
    go(app, pump, page)
    assert app.window.current_page == page and not settings.is_dirty
    assert settings.page("general").name_edit.text() == "Me" and env.store.saves == 0


def test_cancel_on_settings_goes_back(app, env, pump):
    app.show_settings("audio")
    app.settings_window.cancel_button.click()
    pump()
    assert app.window.current_page == "overview" and app.window.isVisible()
    app.show_settings("")
    assert app.settings_window.isVisible()


def test_theme_setting(qapp):
    try:
        for name, expected in (("light", "light"), ("dark", "dark"), ("nonsense", "dark")):
            theme.set_theme(name)
            assert theme.theme_name() == expected
        theme.set_theme("system")
        assert theme.theme_name() in ("light", "dark")
    finally:
        theme.set_theme("dark")
