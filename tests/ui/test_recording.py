"""Recording states against fake recorder events (UI-SPEC 4.1), playback lock, closing and quitting."""
from __future__ import annotations

import mr_fakes as fk
import pytest
from meetmerge.contracts.recorder import CallDevice, PcSlept
from meetmerge.contracts.recorder import (
    DeviceChanged,
    Levels,
    RecorderError,
    RecorderErrorCode,
    RecorderState,
    SilenceWarning,
)
from meetmerge.contracts.types import MeetingStatus, StreamKind
from meetmerge.ui.texts import t


def start(app, pump):
    app.window.panel.start_stop.click()
    pump()


def test_idle_then_recording_then_paused_then_saved(app, env, pump):
    panel = app.window.panel
    assert panel.state_label.text() == t("REC_STATE_IDLE")
    assert panel.pause_button.isHidden() and panel.timer_label.isHidden()
    assert panel.spk_name.toolTip() or panel.spk_name.text()
    start(app, pump)
    assert env.recorder.state() == RecorderState.RECORDING
    assert panel.state_label.text() == t("REC_STATE_RECORDING")
    assert panel.start_stop.text() == t("REC_BTN_STOP")
    assert not panel.pause_button.isHidden()
    env.recorder.emit(Levels(-20, -30, -25, -35, 65_000))
    pump()
    assert panel.timer_label.text() == "00:01:05"
    assert app.tray.state == "rec"
    panel.pause_button.click()
    pump()
    assert panel.state_label.text() == t("REC_STATE_PAUSED")
    assert panel.pause_button.text() == t("REC_BTN_RESUME")
    assert app.tray.state == "paused"
    panel.start_stop.click()
    pump()
    assert panel.state_label.text() == t("REC_STATE_IDLE")
    assert env.services.current_meeting_id() is None
    assert len(app.window.list_pane.model.rows()) == 1


def test_popup_and_main_panel_agree(app, pump):
    app.tray.popup.show_near()
    start(app, pump)
    assert app.tray.popup.panel.state_label.text() == app.window.panel.state_label.text()
    assert app.tray.popup.panel.start_stop.text() == t("REC_BTN_STOP")


def test_silence_warning_appears_and_goes(app, env, pump):
    start(app, pump)
    env.recorder.emit(SilenceWarning(StreamKind.SYSTEM, True, 60))
    pump()
    assert "silent_spk" in app.window.panel.banner_keys()
    assert app.tray.state == "rec_warn"
    env.recorder.emit(SilenceWarning(StreamKind.SYSTEM, False, 0))
    pump()
    assert "silent_spk" not in app.window.panel.banner_keys()
    assert app.tray.state == "rec"


def test_device_change_and_lost_device(app, env, pump):
    start(app, pump)
    env.recorder.emit(DeviceChanged(StreamKind.SYSTEM, "Headphones", "Speakers (Realtek Audio)", 1000))
    pump()
    assert "device" in app.window.panel.banner_keys()
    assert "Speakers (Realtek Audio)" in app.window.panel.banners[0].text()
    assert app.ctx.recorder.device_names[StreamKind.SYSTEM] == "Speakers (Realtek Audio)"
    env.recorder.emit(DeviceChanged(StreamKind.MIC, "Microphone", "", 2000))
    pump()
    assert "lost_mic" in app.window.panel.banner_keys()
    assert app.ctx.recorder.is_recording


def test_could_not_start_shows_error_and_leaves_no_meeting(app, env, pump):
    env.recorder.fail_start = RecorderError(RecorderErrorCode.NO_OUTPUT_DEVICE)
    start(app, pump)
    assert app.window.panel.banner_keys() == ["error"]
    assert app.window.panel.banners[0].text() == t("REC_ERR_NO_SPEAKER")
    assert app.window.list_pane.model.rows() == []


def test_recording_row_shows_recording_page(app, pump):
    start(app, pump)
    row = app.window.list_pane.model.rows()[0]
    assert row.status == MeetingStatus.RECORDING
    app.window.show_meeting(row.id)
    pump()
    assert app.window.right.currentWidget() is app.window.recording_page


def test_playback_disabled_while_recording(app, env, pump):
    mid = fk.add_meeting(env.repo, "Old meeting", transcript=True, audio_dir=env.paths.home / "a")
    app.ctx.changed()
    app.window.show_meeting(mid)
    pump()
    bar = app.window.page.player_bar
    assert app.window.page.player.enabled and bar.play_button.isEnabled()
    start(app, pump)
    assert not app.window.page.player.enabled and not bar.play_button.isEnabled()
    app.window.panel.start_stop.click()
    pump()
    assert app.window.page.player.enabled and bar.play_button.isEnabled()


def test_closing_the_window_keeps_recording(app, env, pump):
    start(app, pump)
    app.window.close()
    pump()
    assert not app.window.isVisible()
    assert env.recorder.state() == RecorderState.RECORDING and "stop" not in env.recorder.calls
    assert app.tray.messages[-1][0] == t("TRAY_MSG_STILL_RUNNING")
    app.show_main()
    app.window.close()
    assert [m for m, _ in app.tray.messages].count(t("TRAY_MSG_STILL_RUNNING")) == 1


def test_quit_while_recording_asks_and_keep_recording(app, env, asked, pump):
    start(app, pump)
    asked.answer = False
    app.request_quit()
    pump()
    assert asked == ["quit"] and app.exits == []
    assert env.recorder.state() == RecorderState.RECORDING


def test_quit_while_recording_stops_and_saves(app, env, asked, pump):
    start(app, pump)
    mid = env.services.current_meeting_id()
    app.request_quit()
    env.services.wait_background(5)
    pump()
    assert asked == ["quit"] and app.exits == [True]
    assert env.repo.get_meeting(mid).row.duration_ms == 52_000
    assert env.queue.shut_down and env.recorder.closed


def test_quit_when_idle_does_not_ask(app, asked, pump):
    app.request_quit()
    pump()
    assert asked == [] and app.exits == [True]


def test_restart_after_data_folder_change(app, pump):
    released = []
    app.release_instance = lambda: released.append(True)
    app.ctx.restart_requested.emit()
    pump()
    assert released and app.exits == ["relaunch", True]


def test_quit_while_starting_asks(app, asked, pump, monkeypatch):
    from meetmerge.app import bridge

    monkeypatch.setattr(app.ctx.recorder, "state", bridge.UI_STARTING)
    asked.answer = False
    app.request_quit()
    pump()
    assert asked == ["quit"] and app.exits == []


def test_another_device_for_calls_shows_a_banner_and_one_tray_message(app, env, pump):
    start(app, pump)
    before = len(app.tray.messages)
    env.recorder.emit(CallDevice(StreamKind.SYSTEM, "Speakers", "Headset"))
    env.recorder.emit(CallDevice(StreamKind.MIC, "Built-in microphone", "Headset microphone"))
    pump()
    assert app.window.panel.banner_keys()[:2] == ["call_system", "call_mic"]
    text = app.window.panel.banners[0].text()
    assert '"Headset"' in text and '"Speakers"' in text
    assert len(app.tray.messages) == before + 1
    env.recorder.emit(CallDevice(StreamKind.SYSTEM, "Headset", ""))
    env.recorder.emit(CallDevice(StreamKind.MIC, "Headset microphone", ""))
    pump()
    assert not [k for k in app.window.panel.banner_keys() if k.startswith("call")]


def test_sleep_during_a_recording_is_told_in_the_tray(app, env, pump):
    start(app, pump)
    env.recorder.emit(PcSlept(5000, 1800))
    pump()
    assert "asleep for 30 minutes" in app.tray.messages[-1][0]


def test_a_recording_without_a_microphone_is_told_and_marked(app, env, pump):
    start(app, pump)
    env.recorder.emit(DeviceChanged(StreamKind.MIC, "", "", 0))
    pump()
    assert "lost_mic" in app.window.panel.banner_keys() and app.ctx.recorder.needs_look
    assert "you are not being recorded" in app.tray.messages[-1][0]


def test_warnings_go_to_the_tray_while_the_window_is_behind_another_program(app, monkeypatch):
    monkeypatch.setattr(app.window, "isVisible", lambda: True)
    monkeypatch.setattr(app.window, "isMinimized", lambda: False)
    monkeypatch.setattr(app.window, "isActiveWindow", lambda: False)
    assert app.tray.main_window_visible() is False
    monkeypatch.setattr(app.window, "isActiveWindow", lambda: True)
    assert app.tray.main_window_visible() is True


@pytest.mark.parametrize(("reason", "words"), [("error", "could not be written"), ("max_hours", "longest allowed time")])
def test_a_recording_that_stopped_by_itself_is_not_reported_as_a_normal_save(app, reason, words):
    from types import SimpleNamespace

    app.tray._on_stored(SimpleNamespace(stop_reason=reason, meeting_id=1, duration_ms=5000))
    assert words in app.tray.messages[-1][0]
