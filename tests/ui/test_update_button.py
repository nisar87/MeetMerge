"""The Update button in the sidebar and in Settings > About."""
from __future__ import annotations

import pytest

from meetmerge import updates
from meetmerge.app import update_model as upd
from meetmerge.ui.texts import has
from meetmerge.updates.release import Asset, Release


def release(version="9.9.0"):
    a = Asset("x", "https://example.com/x", 1, "0" * 64)
    return Release(version, "", "", a, a)


class FakeInstall:
    def __init__(self, error=None):
        self.error, self.done = error, []
        self.old, self.support, self.switched = None, (1, True), []

    def previous(self, running):
        return self.old

    def data_support(self, version):
        return self.support

    def switch_to(self, version):
        self.switched.append(version)

    def install(self, rel, progress):
        progress("packages", 40)
        if self.error:
            raise self.error
        self.done.append(rel.version)


@pytest.fixture
def model(app):
    m = app.ctx.updates
    m.install_, m._fetch = FakeInstall(), release
    return m


def about(app):
    app.show_settings("about")
    return app.settings_window.page("about")


def test_nothing_is_shown_without_an_update(app, model):
    model._fetch = lambda: release(model.version)
    page = about(app)
    page.update_button.click()
    assert model.state == upd.UP_TO_DATE and not app.window.sidebar.update_button.isVisible()
    assert page.update_label.text() == "You have the newest version."


def test_update_from_the_sidebar_and_restart(app, model, pump):
    model.check(quiet=True)
    btn = app.window.sidebar.update_button
    assert btn.isVisible() and btn.text() == "Update to 9.9.0"
    btn.click()
    assert model.install_.done == ["9.9.0"] and btn.text() == "Restart to update"
    btn.click()
    pump()
    assert app.exits == ["relaunch", True]


def test_no_restart_while_recording(app, model, pump):
    model.check()
    model.install()
    app.window.panel.start_stop.click()
    pump()
    app.window.sidebar.update_button.click()
    pump()
    assert app.exits == [] and app.ctx.recorder.is_recording


def test_failed_update_can_be_tried_again(app, model):
    page = about(app)
    model.install_ = FakeInstall(updates.UpdateError("download"))
    model.check()
    page.update_button.click()
    assert model.state == upd.FAILED and "damaged" in page.update_label.text()
    assert page.update_button.text() == "Try again"
    model.install_ = FakeInstall()
    page.update_button.click()
    assert model.state == upd.READY


def test_quiet_check_says_nothing_when_offline(app, model):
    def offline():
        raise updates.UpdateError("offline")

    model._fetch = offline
    model.check(quiet=True)
    assert model.state == upd.IDLE
    model.check()
    assert model.state == upd.FAILED and "GitHub could not be reached" in about(app).update_label.text()


def test_source_copy_offers_no_install(app, model):
    model.install_ = None
    model.check()
    page = about(app)
    assert "source code" in page.update_label.text()
    app.window.sidebar.update_button.click()
    assert model.state == upd.AVAILABLE


def test_automatic_check_follows_the_setting(app, model):
    calls = []
    model._fetch = lambda: calls.append(1)
    model.set_automatic(True)
    model.set_automatic(True)  # saving other settings does not ask again
    assert calls == [1]
    model.set_automatic(False)
    assert not model._timer.isActive()


@pytest.mark.parametrize("code", ["offline", "bad_release", "download", "disk", "install", "back", "too_old"])
def test_every_error_has_a_text(code):
    assert has("UPD_ERR_" + code.upper())


def test_go_back_restarts_as_the_older_version(app, env, model, pump):
    page = about(app)
    assert page.back_button.isHidden()
    model.install_.old, model.install_.support = "0.1.0", (1, False)
    mid = env.repo.create_meeting("20260101-100000-aaaaaa", "Old", "2026-01-01T10:00:00Z")
    env.repo.bin_meeting(mid)
    model.changed.emit()
    assert not page.back_button.isHidden() and page.back_button.text() == "Go back to version 0.1.0"
    page.back_button.click()
    pump()
    assert model.install_.switched == ["0.1.0"] and app.exits == ["relaunch", True]
    assert env.repo.list_bin() == []  # that version has no bin: nothing may vanish later


def test_go_back_is_refused_when_the_older_version_cannot_read_the_data(app, model):
    page = about(app)
    model.install_.old, model.install_.support = "0.1.0", (0, True)
    model.go_back(app.services.repo)
    assert model.state == upd.FAILED and model.error == "too_old"
    assert model.install_.switched == [] and app.exits == [] and "cannot open your meetings" in page.update_label.text()


@pytest.mark.parametrize("click_back", [True, False])
def test_app_that_cannot_start_offers_the_older_version(app, env, monkeypatch, click_back):
    from meetmerge.app import main as m

    install = FakeInstall()
    install.old = "0.1.0"
    monkeypatch.setattr(m.updates, "find_install", lambda: install)
    monkeypatch.setattr(m.QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(m.QMessageBox, "clickedButton", lambda self: next(
        b for b in self.buttons() if b.text().startswith("Go back") == click_back))
    assert m.start_failed(env.services.paths) is click_back
    assert install.switched == (["0.1.0"] if click_back else [])
