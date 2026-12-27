"""While a job writes its progress, the views must not move. And the speaker corrections on the meeting page."""
from __future__ import annotations

import mr_fakes as fk
from PySide6.QtCore import Qt
from PySide6.QtGui import QFocusEvent

from meetmerge.contracts.recorder import RecorderErrorCode, RecorderProblem
from meetmerge.contracts.storage import MEETING_LANGUAGE_KEY
from meetmerge.contracts.types import JobStage
from meetmerge.ui import dialogs


def show(app, pump, mid):
    app.ctx.changed()
    app.window.show_meeting(mid)
    app.window.show()
    pump()


def test_the_list_stays_where_the_user_scrolled(app, env, pump):
    ids = [fk.add_meeting(env.repo, f"M{i}", started_at=f"2026-12-{1 + i // 4:02d}T{8 + i % 4:02d}:00:00Z") for i in range(60)]
    app.window.resize(1100, 700)
    show(app, pump, ids[-1])
    view = app.window.list_pane.view
    bar = view.verticalScrollBar()
    bar.setValue(bar.maximum() - 100)
    here = bar.value()
    job = env.queue.enqueue(ids[-1])
    for p in (0.1, 0.2, 0.3):
        env.queue.run(job.id, JobStage.TRANSCRIBING, p)
        app.ctx.changed()
        pump()
        assert here > 500 and abs(bar.value() - here) <= 30
    fk.add_meeting(env.repo, "New one", started_at="2026-12-30T08:00:00Z")
    app.ctx.changed()
    pump()
    assert bar.value() == here and app.window.page.meeting_id == ids[-1]


def test_a_meeting_that_leaves_the_search_stays_open(app, env, pump):
    mid = fk.add_meeting(env.repo, "Bugdet", transcript=True)
    show(app, pump, mid)
    pane = app.window.list_pane
    pane.search.setText("bugdet")
    pane.reload()
    env.repo.update_meeting(mid, title="Budget")
    app.ctx.changed()
    pump()
    assert pane.model.rows() == [] and app.window.page.meeting_id == mid


def test_a_summary_does_not_jump_to_the_top(app, env, pump):
    mid = fk.add_meeting(env.repo, "Weekly", transcript=True)
    env.repo.add_summary(mid, "\n\n".join(f"Point {i}" for i in range(300)), author="Claude", source="mcp")
    show(app, pump, mid)
    page = app.window.page
    page.tabs.setCurrentIndex(1)
    pump()
    bar = page.summaries.browser.verticalScrollBar()
    bar.setValue(500)
    app.ctx.changed()
    pump()
    assert bar.value() == 500


def test_the_language_is_for_one_meeting(app, env):
    mid = fk.add_meeting(env.repo, "Weekly")
    row = env.repo.get_meeting(mid).row
    assert app.actions.redo_with(row, "local", "small", "ur")
    assert env.services.settings().transcription.language == "auto"
    assert env.repo.get_state(MEETING_LANGUAGE_KEY.format(uid=row.uid)) == "ur"
    app.actions.redo_with(row, "local", "small", "auto")
    assert not env.repo.get_state(MEETING_LANGUAGE_KEY.format(uid=row.uid))


def test_lines_can_be_given_to_another_speaker_and_speakers_joined(app, env, pump, asked, monkeypatch):
    mid = fk.add_meeting(env.repo, "Weekly", transcript=True)
    show(app, pump, mid)
    view = app.window.page.transcript
    seg = view.tmodel.segments()[1]
    by = next(a.menu() for a in view.build_menu(seg, 1).actions() if a.menu())
    assert [a.text() for a in by.actions()] == ["Me", "Speaker 2", "Somebody else (new speaker)"]
    by.actions()[1].trigger()
    pump()
    assert env.repo.get_segments(mid)[1].speaker_key == "S2"
    seg = next(s for s in env.repo.get_segments(mid) if s.speaker_key == "S1")

    class Dialog:
        name = "speaker 2"

        def __init__(self, *a):
            pass

        def exec(self):
            return 1

    monkeypatch.setattr(dialogs, "RenameSpeakerDialog", Dialog)
    assert app.window.page.rename_speaker(seg) and "ask" in asked
    assert [s.key for s in env.repo.list_speakers(mid)] == ["me", "S2"]


def test_the_menu_of_the_line_editor_does_not_end_the_edit(app, env, pump):
    show(app, pump, fk.add_meeting(env.repo, "Weekly", transcript=True))
    view = app.window.page.transcript
    view.edit_row(1)
    view.editor().focusOutEvent(QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.PopupFocusReason))
    assert view.editor() is not None
    view.editor().focusOutEvent(QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.MouseFocusReason))
    pump()
    assert view.editor() is None


def test_a_problem_while_recording_is_shown(app, env, pump):
    env.services.start_meeting()
    pump()
    env.recorder.emit(RecorderProblem(RecorderErrorCode.INTERNAL, "Writing the recording failed", fatal=False))
    pump()
    assert app.ctx.recorder.trouble and app.ctx.recorder.needs_look
    env.services.stop_meeting()


def test_a_cancelled_sign_out_starts_the_app_again(app):
    done = []
    app.release_instance, app.relaunch, app.on_exit = (lambda: done.append("free")), (lambda: done.append("start")), (lambda: done.append("exit"))
    app.end_session(None)
    assert app.quitting and app._sign_out_timer.isActive() and done == []
    app._sign_out_timer.stop()
    app._sign_out_was_cancelled()
    assert done == ["free", "start", "exit"]
