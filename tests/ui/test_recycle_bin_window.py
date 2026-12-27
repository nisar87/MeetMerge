"""The way into the recycle bin and what its buttons do."""
from __future__ import annotations

import mr_fakes as fk
from meetmerge.ui import dialogs
from meetmerge.ui.recycle_bin import RecycleBinDialog


def test_delete_restore_and_delete_for_good(app, env, pump, monkeypatch):
    asked = []
    monkeypatch.setattr(dialogs, "ask", lambda _p, title, body, yes, no, **_k: asked.append(body) or True)
    pane = app.window.list_pane
    a, b = fk.add_meeting(env.repo, "Budget"), fk.add_meeting(env.repo, "Plans")
    app.ctx.changed()
    assert pane.bin_button.isHidden()
    app.actions.delete([env.repo.get_meeting(a).row, env.repo.get_meeting(b).row])
    pump()
    assert "30 days" in asked[0] and pane.model.rows() == []
    assert not pane.bin_button.isHidden() and pane.bin_button.text() == "Recycle bin (2)"

    dlg = RecycleBinDialog(app.ctx, app.window)
    assert dlg.list.count() == 2 and "Plans" in dlg.list.item(0).text() and "30 day" in dlg.list.item(0).text()
    dlg.buttons["restore"].click()
    pump()
    assert [r.title for r in pane.model.rows()] == ["Plans"] and pane.bin_button.text() == "Recycle bin (1)"
    dlg.buttons["empty"].click()
    pump()
    assert "cannot undo" in asked[1] and list(env.repo.meetings) == [b]
    assert dlg.list.count() == 0 and not dlg.empty_label.isHidden() and pane.bin_button.isHidden()
    assert not any(dlg.buttons[k].isEnabled() for k in ("restore", "forever", "empty"))
