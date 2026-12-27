"""Settings: every page saves and shows again what was saved; every schema key has a control."""
from __future__ import annotations

import dataclasses

import pytest

from meetmerge.contracts.settings import Settings
from meetmerge.ui.settings.base import NOT_USER_FACING, get_key
from meetmerge.ui.settings.window import SettingsWindow

# A value different from the default for every bound key that is not a plain on/off or number.
VALUES = {
    "general.user_name": "Sam",
    "recording.system_device_id": "out-2",
    "recording.mic_device_id": "in-2",
    "recording.system_device_name": "Speakers (Realtek Audio)",
    "recording.mic_device_name": "Microphone (USB headset)",
    "storage.retention_days": 90,
    "storage.disk_warn_gb": 5.0,
    "storage.backup_folder": "D:\\Backup",
    "transcription.default_engine": "remote",
    "transcription.fallback_order": ["remote", "local"],
    "transcription.upload_notice_accepted": True,
    "transcription.after_retries": "wait",
    "transcription.language": "de",
    "transcription.vocabulary": ["Acme", "Zürich"],
    "engine.local.model": "medium",
    "engine.local.device": "cpu",
    "engine.local.compute_type": "float32",
    "engine.remote.preset": "custom",
    "engine.remote.gpu": "T4",
    "engine.remote.model": "medium",
    "engine.remote.command": "run {inputs} --out {out} {job}",
    "engine.remote.pip_packages": ["one", "two"],
    "engine.remote.cancel_command": "stop-it",
    "engine.remote.input_flag": "--file",
    "engine.remote.pip_flag": "--package",
    "engine.remote.compute_type": "int8",
    "engine.remote.no_gpu_exit_codes": [70, 71],
    "engine.remote.timeout_exit_codes": [99],
    "general.theme": "light",
    "copy_ai.default_template_slug": None,  # filled from the templates in the test
}


def schema_keys(obj, prefix=""):
    for f in dataclasses.fields(obj):
        value = getattr(obj, f.name)
        if dataclasses.is_dataclass(value):
            yield from schema_keys(value, prefix + f.name + ".")
        else:
            yield prefix + f.name


def test_every_setting_has_a_control_or_is_listed(app):
    window = SettingsWindow(app.ctx)
    keys = set(schema_keys(Settings()))
    bound = window.bound_keys()
    assert bound <= keys
    assert keys - bound == set(NOT_USER_FACING), (sorted(keys - bound - set(NOT_USER_FACING)),
                                                  sorted(set(NOT_USER_FACING) & bound))


@pytest.mark.parametrize("page_id", ["general", "audio", "transcription", "assistants", "templates", "storage"])
def test_page_saves_and_shows_again(app, env, pump, page_id):
    other = next(t.slug for t in env.repo.list_templates() if t.slug != "default") if len(env.repo.list_templates()) > 1 else None
    if other is None:
        other = env.repo.save_template("short", "Short", "", "Summarise briefly.").slug
    window = SettingsWindow(app.ctx)
    window.show()
    page = window.page(page_id)
    assert page.bound_keys()
    expected = {}
    for key, (getter, setter) in page._bindings.items():
        old = getter()
        if key in VALUES:
            new = other if key == "copy_ai.default_template_slug" else VALUES[key]
        elif isinstance(old, bool):
            new = not old
        elif isinstance(old, (int, float)):
            new = old + 1
        else:
            pytest.fail(f"no test value for {key}")
        setter(new)
        page.touch()
        expected[key] = new
    assert window.is_dirty
    assert window.save(), window.status_text()
    pump()
    saved = env.store.load()
    for key, value in expected.items():
        assert get_key(saved, key) == value, key
    again = SettingsWindow(app.ctx)
    for key, (getter, _setter) in again.page(page_id)._bindings.items():
        assert getter() == expected[key], key
    window.hide()


def test_invalid_name_is_not_saved(app, env, pump):
    window = SettingsWindow(app.ctx)
    window.page("general").name_edit.setText("")
    assert not window.save()
    assert env.store.saves == 0


def test_discard_question_on_close(app, env, asked, pump):
    app.show_settings("general")
    window = app.settings_window
    window.page("general").name_edit.setText("Changed")
    asked.answer = False
    window.close()
    assert window.isVisible()
    asked.answer = True
    window.close()
    assert not window.isVisible() and env.store.load().general.user_name == "Me"
