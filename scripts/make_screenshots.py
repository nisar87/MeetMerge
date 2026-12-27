"""Draw every main screen with made-up meetings into docs/screenshots (dark) or docs/screenshots/light.

    uv run python scripts/make_screenshots.py [light]

Nothing real is shown: no audio device, meeting, folder or account of this PC.
"""
import os, shutil, sys, types
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
THEME = "light" if "light" in sys.argv[1:] else "dark"
HOME = ROOT / ".tmp" / f"screenshots-home-{THEME}"
os.environ.update(QT_QPA_PLATFORM="offscreen", MEETMERGE_HOME=str(HOME),
                  MEETMERGE_SECRET_BACKEND="file")
sys.path[:0] = [str(ROOT / "tests" / "app"), str(ROOT / "src")]
from PySide6.QtCore import QEvent
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit
qapp = QApplication([])
for f in ("CascadiaMono.ttf", "segoeui.ttf", "segoeuib.ttf", "seguisb.ttf", "segoeuii.ttf", "consola.ttf", "seguisym.ttf"):
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + f)
from PySide6.QtGui import QFont
qapp.setFont(QFont("Segoe UI", 10))
import importlib.util, mr_fakes as fk
spec = importlib.util.spec_from_file_location("appconf", ROOT / "tests" / "app" / "conftest.py")
c = importlib.util.module_from_spec(spec); sys.modules["appconf"] = c; spec.loader.exec_module(c)
from meetmerge.app import bridge
from meetmerge.app.main import Application
from meetmerge.connector.templates import DEFAULT_TEMPLATE_BODY
from meetmerge.contracts.recorder import CallDevice, Levels, SilenceWarning
from meetmerge.contracts.types import JobStage, JobState, MeetingEvent, StreamKind
from meetmerge.ui import theme

theme.apply_theme(qapp, THEME)
bridge.set_sync(True)
shutil.rmtree(HOME, ignore_errors=True)
out = ROOT / "docs" / "screenshots" / ("light" if THEME == "light" else ""); out.mkdir(parents=True, exist_ok=True)
env = c.make_env(HOME)
fk.DEFAULT_TEMPLATE_BODY = DEFAULT_TEMPLATE_BODY
env.connector.install_builtin_templates()

def pump():
    for _ in range(8):
        qapp.processEvents()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # remove what the app has replaced

def hide_paths(widget):
    """Show an example folder instead of the one this script runs in."""
    for kind in (QLineEdit, QLabel):
        for w in widget.findChildren(kind):
            text = w.text()
            for real in (str(HOME), HOME.as_posix()):
                text = text.replace(real, r"C:\Users\Sam\MeetMerge")
            if text != w.text():
                w.setText(text)

def shot(widget, name):
    pump()
    hide_paths(widget)
    widget.grab().save(str(out / f"{name}.png"))

def at(days, hour):
    d = datetime.now().astimezone().replace(hour=hour, minute=30, second=0) - timedelta(days=days)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

repo = env.repo
a = fk.add_meeting(repo, "Client call: pricing and support terms for the next contract year", started_at=at(0, 9), transcript=True, private=True, tags=("client", "sales"), audio_dir=env.paths.home / "a")
b = fk.add_meeting(repo, "Weekly team meeting", started_at=at(0, 8), duration_ms=31 * 60_000)
c_ = fk.add_meeting(repo, "Hiring interview", started_at=at(1, 16), duration_ms=72 * 60_000, recovered=True)
d = fk.add_meeting(repo, "Supplier review", started_at=at(1, 11), duration_ms=44 * 60_000)
e = fk.add_meeting(repo, "Planning", started_at=at(40, 11), duration_ms=45_000)
repo.update_meeting(a, notes="Send the quote before Friday.")
repo.add_summary(a, "## Decisions\n- Support is included for the first year [00:00:22].\n\n## Actions\n| Who | What |\n|---|---|\n| Me | Send a quote for 40 users [00:00:28] |\n| Speaker 2 | Send the support list |\n", author="Claude", source="mcp", template_slug="default")
j = env.queue.enqueue(b); env.queue.run(j.id, JobStage.TRANSCRIBING, 0.6)
j2 = env.queue.enqueue(c_); env.queue._update("x", j2.id, state=JobState.FAILED)
env.queue.enqueue(d, engine="remote")


from meetmerge.ui import dialogs
app = Application(env.services, show_tray=False)
app.on_exit = lambda: None
app.ctx.refresh_devices(); app.show_main(); w = app.window; w.resize(1240, 800); app.ctx.changed(); pump()
def levels(*a):
    env.recorder.emit(Levels(*a)); pump()
levels(-18, -28, -30, -40, 0)
shot(w, "01_overview_idle")
w.show_meeting(a); shot(w, "02_meetings_transcript")
w.page.tabs.setCurrentIndex(1); shot(w, "03_meetings_summaries")
w.page.tabs.setCurrentIndex(0); app.show_jobs(); shot(w, "04_jobs")
popup = app.tray.popup; popup.show(); popup.adjustSize(); levels(-18, -28, -30, -40, 0); shot(popup, "05_tray_idle"); popup.hide()
w.show_page("overview"); w.panel.start_stop.click(); pump()
levels(-14, -24, -26, -34, 2_537_000); shot(w, "06_overview_recording")
env.recorder.emit(SilenceWarning(StreamKind.SYSTEM, True, 75)); levels(-90, -120, -22, -30, 2_537_000); shot(w, "07_overview_silence")
popup.show(); popup.adjustSize(); levels(-90, -120, -22, -30, 2_537_000); shot(popup, "08_tray_recording"); popup.hide()
w.show_meeting(a); shot(w, "09_meetings_while_recording")
w.show_page("overview"); w.resize(1040, 640); shot(w, "10_min_overview_recording")
w.show_meeting(a); shot(w, "11_min_meetings_recording")
w.panel.start_stop.click(); env.services.wait_background(5); pump()
w.show_page("overview"); shot(w, "12_min_overview_idle")
w.resize(1240, 800)
app.show_settings("general")
s_ = app.settings_window
for i, p in enumerate(s_.pages, 1):
    s_.open_page(p.page_id)
    if p.page_id == "transcription":
        from PySide6.QtWidgets import QTabWidget
        tabs = p.findChild(QTabWidget)
        for k in range(tabs.count()):
            tabs.setCurrentIndex(k); w.resize(1240, 900); shot(w, f"2{i}_settings_{p.page_id}_{k}")
        continue
    w.resize(1240, 1150 if p.page_id == "assistants" else 800)
    shot(w, f"2{i}_settings_{p.page_id}")
w.resize(1040, 640); s_.open_page("audio"); shot(w, "28_min_settings")
app.show_jobs(); shot(w, "29_min_jobs")
d = dialogs.DiskDialog(w, 3*1024**3, env.paths.home, 1024**3, False); d.show(); shot(d, "30_dialog_disk"); d.hide()
app.show_first_run(); shot(app.first_run, "31_first_run"); app.first_run.hide()
# The Update button: a new version is out, and the restart after it was installed.
from meetmerge.app import update_model as upd
from meetmerge.updates.release import Asset, Release
u, x = app.ctx.updates, Asset("x", "", 1, "")
u.install_, u.release = types.SimpleNamespace(previous=lambda _v: None), Release("0.4.0", "", "", x, x)
w.resize(1240, 800); w.show_page("overview"); u._set(upd.AVAILABLE); shot(w, "40_update_available")
app.show_settings("about"); u._set(upd.READY); shot(w, "41_update_restart")
# What the app says when something was not recorded as expected.
m = fk.add_meeting(repo, "Project kickoff", started_at=at(2, 10), transcript=True, audio_dir=env.paths.home / "m")
repo.add_events(m, [MeetingEvent(0, "title_changed", None, {"old": "Meeting, 24 December, 10:30", "new": "Project kickoff"}),
                    MeetingEvent(18_000, "slept", None, {"seconds": 840}), MeetingEvent(60_000, "silent_stream", StreamKind.MIC, {"had_device": True})])
u._set(upd.IDLE); w.show_meeting(m); app.ctx.changed(); shot(w, "42_meeting_notices")
w.show_page("overview"); w.panel.start_stop.click(); pump()
env.recorder.emit(CallDevice(StreamKind.SYSTEM, "Headphones (Jabra Evolve)", "Speakers (Realtek Audio)")); levels(-90, -120, -22, -30, 12_000)
shot(w, "43_other_call_device"); w.panel.start_stop.click(); env.services.wait_background(5)
app.close(); env.services.wait_background(5)
print(sorted(x.name for x in out.glob("*.png")))
