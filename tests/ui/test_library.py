"""Status badges, the job strip, the list and the meeting page."""
from __future__ import annotations

import pytest

import mr_fakes as fk
from meetmerge.contracts.types import JobStage, JobState
from meetmerge.ui import status
from meetmerge.ui.texts import t


def open_meeting(app, pump, mid):
    app.ctx.changed()
    app.window.show_meeting(mid)
    pump()


def badge_label(env, mid) -> str:
    return status.meeting_status(env.repo.get_meeting(mid).row).label


def test_status_badges_follow_the_job(app, env, pump):
    mid = fk.add_meeting(env.repo, "Weekly")
    open_meeting(app, pump, mid)
    assert badge_label(env, mid) == t("STATUS_NONE")
    job = env.queue.enqueue(mid)
    pump()
    assert badge_label(env, mid) == t("STATUS_WAITING")
    env.queue.run(job.id, JobStage.TRANSCRIBING, 0.6)
    pump()
    assert badge_label(env, mid) == t("STATUS_LOCAL", p=60)
    assert app.window.page.badge.accessibleName().endswith(t("STATUS_LOCAL", p=60)) or app.window.page.progress.isVisible()
    env.queue._update("fail", job.id, state=JobState.FAILED)
    pump()
    assert badge_label(env, mid) == t("STATUS_FAILED")
    assert app.window.jobs_label.text() == t("LIB_JOBS_ATTENTION", n=1)
    assert app.tray.state == "error"
    env.queue.finish(job.id, fk.sample_transcript())
    app.ctx.changed()
    pump()
    assert badge_label(env, mid) == t("STATUS_READY")
    assert not app.window.jobs_box.isVisible()
    assert app.window.page.transcript.tmodel.segments()


def test_search_and_filters(app, env, pump):
    fk.add_meeting(env.repo, "Client call", transcript=True)
    fk.add_meeting(env.repo, "Secret", private=True, tags=("hr",))
    app.ctx.changed()
    pane = app.window.list_pane
    assert len(pane.model.rows()) == 2
    pane.filter_combo.setCurrentIndex(4)  # Private
    assert [r.title for r in pane.model.rows()] == ["Secret"]
    pane.filter_combo.setCurrentIndex(0)
    pane.search.setText("invoice")
    pane.reload()
    assert [r.title for r in pane.model.rows()] == ["Client call"]
    pane.search.setText("zzzz")
    pane.reload()
    assert pane.stack.currentWidget() is pane.empty_search
    pane.clear_search()
    assert len(pane.model.rows()) == 2


def test_meeting_page_edits_are_saved(app, env, pump):
    mid = fk.add_meeting(env.repo, "Weekly", transcript=True)
    open_meeting(app, pump, mid)
    page = app.window.page
    page.notes.setPlainText("send the quote")
    page.save_notes()
    assert env.repo.get_meeting(mid).notes == "send the quote"
    page.start_rename()
    page.title_edit.setText("Weekly team")
    page._commit_title()
    assert env.repo.get_meeting(mid).row.title == "Weekly team"


@pytest.mark.parametrize("tab", [0, 1, 2])
def test_shortcut_tabs_exist(app, env, pump, tab):
    mid = fk.add_meeting(env.repo, "Weekly", transcript=True)
    open_meeting(app, pump, mid)
    app.window.page.tabs.setCurrentIndex(tab)
    assert app.window.page.tabs.currentIndex() == tab


def test_jobs_window_lists_jobs(app, env, pump):
    mid = fk.add_meeting(env.repo, "Weekly")
    env.queue.enqueue(mid)
    app.show_jobs()
    pump()
    assert app.jobs_window.table.rowCount() == 1


def test_recovered_meeting_banner_and_tray_message(app, env, pump):
    mid = fk.add_meeting(env.repo, "Lost and found", recovered=True)
    app.ctx.changed()
    app._tell_recovered(mid)
    assert app.tray.messages[-1][1] == mid
    assert app.window.list_pane.banner_box.count() == 1


def test_first_run_saves_the_choices(app, env, pump):
    app.show_first_run()
    w = app.first_run
    w.name_edit.setText("Sam")
    w.autostart_box.setChecked(True)
    w.tone_button.click()
    w.start_button.click()
    pump()
    s = env.store.load()
    assert s.general.user_name == "Sam" and s.general.start_with_windows
    assert env.recorder.tones and env.run_key.values
    assert app.first_run is None
    assert (t("FIRST_TRAY_HINT"), "popup") in app.tray.messages
