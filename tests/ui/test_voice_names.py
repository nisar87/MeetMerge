"""The question on the meeting page, the setting and the list of saved voices."""
from __future__ import annotations

import json

import mr_fakes as fk

from meetmerge.app.voices import HINTS_KEY, VOICES_KEY
from meetmerge.ui.saved_voices import SavedVoicesDialog


def prepare(app, env, pump):
    s = env.services.settings()
    s.transcription.remember_voices = True
    env.store.save(s)
    voices = env.services.voices
    voices.look = lambda mid: None
    learned = []
    voices.learn = lambda *a: learned.append(a)
    env.repo.set_state(VOICES_KEY, json.dumps({"revision": 1, "people": [{"name": n, "samples": [{"vector": [1.0]}]} for n in ("Sara", "Omar")]}))
    mid = fk.add_meeting(env.repo, "Weekly", transcript=True)
    row, info = env.repo.get_meeting(mid).row, env.repo.get_transcript_info(mid)
    env.repo.set_state(HINTS_KEY.format(uid=row.uid), json.dumps({"transcript": info.id, "revision": 1, "found": {"S1": "Sara", "S2": "Omar"}, "refused": []}))
    app.ctx.changed()
    app.window.show_meeting(mid)
    pump()
    return mid, learned


def names(env, mid):
    return [s.name for s in env.repo.list_speakers(mid)]


def test_yes_renames_and_no_leaves_the_name(app, env, pump):
    mid, learned = prepare(app, env, pump)
    page = app.window.page
    assert page.banner_keys() == ["voice_S1", "voice_S2"] and names(env, mid) == ["Me", "Speaker 1", "Speaker 2"]
    assert page.banners[0].text().startswith("Speaker 1 sounds like Sara.")
    page.banners[0].buttons[0].click()
    pump()
    assert names(env, mid) == ["Me", "Sara", "Speaker 2"] and learned == [(mid, "S1", "Sara")] and page.banner_keys() == ["voice_S2"]
    page.banners[0].buttons[1].click()
    pump()
    assert names(env, mid) == ["Me", "Sara", "Speaker 2"] and page.banner_keys() == []


def test_saved_voices_can_be_deleted(app, env, pump, asked):
    prepare(app, env, pump)
    app.show_settings("transcription")
    page = app.settings_window.page("transcription")
    assert page.voices_box.isChecked() and page.voices_button.text() == "Saved voices (2)"
    dlg = SavedVoicesDialog(env.services.voices, app.window)
    assert dlg.names() == ["Omar", "Sara"] and not dlg.buttons["delete"].isEnabled()
    dlg.list.setCurrentRow(1)
    dlg.buttons["delete"].click()
    assert dlg.names() == ["Omar"] and "ask" in asked
    dlg.buttons["all"].click()
    assert dlg.names() == [] and not dlg.empty_label.isHidden() and env.services.voices.names() == []
    app.ctx.changed()
    pump()
    assert page.voices_button.text() == "Saved voices (0)"
