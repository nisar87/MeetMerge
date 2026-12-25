"""UI tests run offscreen against a real AppServices on the fakes of tests/app."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest  # noqa: E402
from PySide6.QtCore import QEvent  # noqa: E402

APP_TESTS = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_TESTS))
_spec = importlib.util.spec_from_file_location("mr_app_conftest", APP_TESTS / "conftest.py")
app_conftest = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = app_conftest
_spec.loader.exec_module(app_conftest)

from meetmerge.app import bridge  # noqa: E402
from meetmerge.app.main import Application  # noqa: E402
from meetmerge.ui import dialogs, theme  # noqa: E402


@pytest.fixture
def env(mr_home: Path, qapp):
    e = app_conftest.make_env(mr_home)
    e.connector.install_builtin_templates()
    yield e
    e.services.wait_background(5)


@pytest.fixture
def pump(qapp):
    def run() -> None:
        for _ in range(5):
            qapp.processEvents()

    return run


@pytest.fixture
def asked(monkeypatch):
    """No modal dialog ever blocks a test. Every question is recorded and answered 'yes' unless the test
    changes `asked.answer`."""

    class Asked(list):
        answer = True

    log = Asked()

    def record(name, result):
        def fn(*args, **kwargs):
            log.append(name)
            return result() if callable(result) else result

        return fn

    monkeypatch.setattr(dialogs, "confirm_quit", record("quit", lambda: log.answer))
    monkeypatch.setattr(dialogs, "ask_text", record("ask", lambda: log.answer))
    monkeypatch.setattr(dialogs, "upload_notice", record("upload", lambda: (log.answer, False)))
    monkeypatch.setattr(dialogs, "tell", record("tell", None))
    return log


@pytest.fixture
def app(env, qtbot, qapp, asked, pump):
    if not qapp.styleSheet():  # once: restyling every live widget in every test is very slow
        theme.apply_theme(qapp)
    bridge.set_sync(True)
    a = Application(env.services, show_tray=False)
    a.exits = []
    a.on_exit = lambda: a.exits.append(True)
    a.relaunch = lambda: a.exits.append("relaunch")
    a.ctx.refresh_devices()
    a.show_main()
    pump()
    yield a
    for w in (a.settings_window, a.jobs_window):
        if w is not None:
            w._dirty = False
            w.hide()
    a.window.really_close = True
    a.window.close()
    a.window.deleteLater()
    a.tray.popup.deleteLater()
    a.close()
    # Destroy every window of this test now, so that the next one starts clean (and stays fast).
    for w in qapp.topLevelWidgets():
        w.hide()
        w.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    bridge.set_sync(False)
