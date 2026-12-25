"""Colour, type and spacing tokens (UI-SPEC section 2) and the one application stylesheet built from
them. Widgets never write a hex value: they call `tok('name')`. Version 1 ships the light theme
(D-12); the dark values are here so adding it later is only a switch. OWNER: D.
"""
from __future__ import annotations

LIGHT: dict[str, str] = {
    "bg.window": "#F3F5FA", "bg.side": "#FFFFFF", "bg.surface": "#FFFFFF", "bg.subtle": "#EAEEF6", "bg.selected": "#DCEBFA",
    "border": "#C9D1E0", "border.strong": "#74809A",
    "text.primary": "#111A2E", "text.secondary": "#46536E", "text.disabled": "#8A93A8",
    "accent": "#00687A", "accent.hover": "#005664", "accent.pressed": "#00444F", "accent.on": "#FFFFFF",
    "accent2": "#6B46C1",
    "rec": "#C42B1C", "rec.hover": "#A82417", "rec.on": "#FFFFFF",
    "ok.icon": "#1A7F37", "ok.bg": "#E3F4E6", "ok.text": "#0F5B23",
    "warn.icon": "#9A6700", "warn.bg": "#FFF4CE", "warn.text": "#6B4A00",
    "err.bg": "#FDE7E9", "err.text": "#8E1B13",
    "info.bg": "#E1F0FB", "info.text": "#0D4A73",
    "neutral.bg": "#EAEEF6", "neutral.text": "#46536E",
    "meter.track": "#DDE2EC",
}
# Sampled from the reference screen: near-black navy, lighter navy cards, cyan and purple accents.
DARK: dict[str, str] = {
    "bg.window": "#070B16", "bg.side": "#080F1D", "bg.surface": "#0D1526", "bg.subtle": "#131D32", "bg.selected": "#152742",
    "border": "#27324A", "border.strong": "#5C6D92",
    "text.primary": "#F0F4FC", "text.secondary": "#9AA8C3", "text.disabled": "#66738F",
    "accent": "#2FD3E6", "accent.hover": "#5FE0EF", "accent.pressed": "#8FEAF5", "accent.on": "#04141A",
    "accent2": "#A98BFF",
    "rec": "#FF6B6B", "rec.hover": "#FF8A8A", "rec.on": "#2A0607",
    "ok.icon": "#57E39A", "ok.bg": "#0F2D22", "ok.text": "#7DEBB1",
    "warn.icon": "#F5B942", "warn.bg": "#32260B", "warn.text": "#FFD479",
    "err.bg": "#371A23", "err.text": "#FFB0B0",
    "info.bg": "#0E2A45", "info.text": "#A8DCFF",
    "neutral.bg": "#18223A", "neutral.text": "#A9B6D0",
    "meter.track": "#1E2941",
}
SPEAKER_COLOURS = {
    "light": ("#1D5FD0", "#8A3FA0", "#0B6E6E", "#A0481A", "#5B5BB5", "#7A6200", "#A12C5D", "#3D6B1F"),
    "dark": ("#2FD3E6", "#C3A6FF", "#7DEBB1", "#F0A070", "#A9A9F5", "#D9BE4A", "#F291B8", "#9CD67A"),
}
# Tray icon colours are fixed (UI-SPEC 2.8): they sit on the taskbar, not on an app surface.
TRAY_REC = "#E5372B"
TRAY_WARN = "#F2B824"
TRAY_DARK = "#1B1F26"
TRAY_LIGHT = "#FFFFFF"

FONT_FAMILY = '"Segoe UI", "Segoe UI Variable", Arial, sans-serif'
MONO_FAMILY = '"Cascadia Mono", Consolas, monospace'
SIZE = {"timer": 24, "bigtimer": 44, "stat": 28, "page": 28, "title": 20, "subtitle": 16, "body": 14, "caption": 12, "mono": 13}
SPACE = {1: 4, 2: 8, 3: 12, 4: 16, 6: 24}
RADIUS_CONTROL = 8
RADIUS_CARD = 14
CONTROL_H = 32
MAIN_BUTTON_H = 40

_theme = "dark"


def set_theme(name: str) -> None:
    """'dark' | 'light' | 'system' (follows Windows). Anything unknown is the default, dark."""
    global _theme
    if name == "system":
        name = _system_theme()
    _theme = "light" if name == "light" else "dark"


def _system_theme() -> str:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    return "light" if QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Light else "dark"


def theme_name() -> str:
    return _theme


def tok(name: str) -> str:
    return (DARK if _theme == "dark" else LIGHT)[name]


def speaker_colour(index: int) -> str:
    colours = SPEAKER_COLOURS[_theme]
    return colours[index % len(colours)]


def build_qss() -> str:
    """The application stylesheet. Selectors use dynamic properties: kind= on buttons, role= on labels."""
    c = DARK if _theme == "dark" else LIGHT
    q = f"""
* {{ font-family: {FONT_FAMILY}; font-size: {SIZE['body']}px; color: {c['text.primary']}; }}
QWidget {{ background: transparent; }}
QMainWindow, QDialog, QWidget[role="window"] {{ background: {c['bg.window']}; }}
QWidget[role="surface"], QFrame[role="card"] {{ background: {c['bg.surface']}; }}
QFrame[role="card"] {{ border: 1px solid {c['border']}; border-radius: {RADIUS_CARD}px; }}
QFrame[role="divider"] {{ background: {c['border']}; max-height: 1px; min-height: 1px; border: none; }}
QToolTip {{ background: {c['bg.surface']}; color: {c['text.primary']}; border: 1px solid {c['border.strong']}; padding: 4px; }}

QLabel[role="timer"] {{ font-family: {MONO_FAMILY}; font-size: {SIZE['timer']}px; font-weight: 600; }}
QLabel[role="bigtimer"] {{ font-family: {MONO_FAMILY}; font-size: {SIZE['bigtimer']}px; font-weight: 600; }}
QLabel[role="stat"] {{ font-family: {MONO_FAMILY}; font-size: {SIZE['stat']}px; font-weight: 600; }}
QLabel[role="page"] {{ font-size: {SIZE['page']}px; font-weight: 700; }}
QLabel[role="kicker"] {{ font-size: 11px; font-weight: 700; color: {c['accent']}; letter-spacing: 2px; }}
QLabel[role="brand"] {{ font-size: 15px; font-weight: 700; }}
QLabel[role="title"] {{ font-size: {SIZE['title']}px; font-weight: 600; }}
QLabel[role="subtitle"] {{ font-size: {SIZE['subtitle']}px; font-weight: 600; }}
QLabel[role="strong"] {{ font-weight: 600; }}
QLabel[role="caption"], QLabel[role="hint"] {{ font-size: {SIZE['caption']}px; color: {c['text.secondary']}; }}
QLabel[role="secondary"] {{ color: {c['text.secondary']}; }}
QLabel[role="error"] {{ font-size: {SIZE['caption']}px; color: {c['err.text']}; }}
QLabel[role="warnhint"] {{ font-size: {SIZE['caption']}px; color: {c['warn.text']}; background: {c['warn.bg']}; padding: 4px 6px; border-radius: {RADIUS_CONTROL}px; }}
QLabel[role="mono"] {{ font-family: {MONO_FAMILY}; font-size: {SIZE['mono']}px; }}
QLabel[state="rec"] {{ color: {c['rec']}; font-weight: 600; }}
QLabel[state="quiet"] {{ color: {c['text.secondary']}; font-weight: 600; }}
QLabel[state="normal"] {{ color: {c['text.primary']}; font-weight: 600; }}
QLabel[role="ok"] {{ color: {c['ok.text']}; }}

QPushButton, QToolButton {{ min-height: {CONTROL_H - 2}px; padding: 0 12px; border-radius: {RADIUS_CONTROL}px;
    background: {c['bg.surface']}; border: 1px solid {c['border.strong']}; font-weight: 600; }}
QPushButton:hover, QToolButton:hover {{ background: {c['bg.subtle']}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {c['border']}; }}
QPushButton:focus, QToolButton:focus {{ border: 2px solid {c['accent']}; padding: 0 11px; }}
QPushButton:disabled, QToolButton:disabled {{ background: {c['bg.subtle']}; color: {c['text.disabled']}; border: 1px solid {c['border']}; }}
QPushButton[kind="primary"], QToolButton[kind="primary"] {{ background: {c['accent']}; color: {c['accent.on']}; border: 1px solid {c['accent']}; }}
QPushButton[kind="primary"]:hover, QToolButton[kind="primary"]:hover {{ background: {c['accent.hover']}; }}
QPushButton[kind="primary"]:pressed, QToolButton[kind="primary"]:pressed {{ background: {c['accent.pressed']}; }}
QPushButton[kind="primary"]:focus, QToolButton[kind="primary"]:focus {{ border: 2px solid {c['text.primary']}; }}
QPushButton[kind="record"] {{ background: {c['rec']}; color: {c['rec.on']}; border: 1px solid {c['rec']};
    min-height: {MAIN_BUTTON_H - 2}px; min-width: 120px; padding: 0 16px; }}
QPushButton[kind="record"]:hover {{ background: {c['rec.hover']}; }}
QPushButton[kind="record"]:focus {{ border: 2px solid {c['text.primary']}; padding: 0 15px; }}
QPushButton[kind="danger"] {{ color: {c['err.text']}; }}
QPushButton[kind="dangerfill"] {{ background: {c['rec']}; color: {c['rec.on']}; border: 1px solid {c['rec']}; }}
QPushButton[kind="dangerfill"]:hover {{ background: {c['rec.hover']}; }}
QPushButton[kind="primary"]:disabled, QToolButton[kind="primary"]:disabled, QPushButton[kind="record"]:disabled,
QPushButton[kind="dangerfill"]:disabled {{ background: {c['bg.subtle']}; color: {c['text.disabled']}; border: 1px solid {c['border']}; }}
QPushButton[kind="quiet"], QToolButton[kind="quiet"] {{ background: transparent; border: 1px solid transparent; font-weight: 400; padding: 0 6px; }}
QPushButton[kind="quiet"]:hover, QToolButton[kind="quiet"]:hover {{ background: {c['bg.subtle']}; }}
QPushButton[kind="quiet"]:focus, QToolButton[kind="quiet"]:focus {{ border: 2px solid {c['accent']}; padding: 0 5px; }}
QPushButton[kind="quiet"]:disabled, QToolButton[kind="quiet"]:disabled {{ background: transparent; border: 1px solid transparent; }}
QPushButton[kind="icon"], QToolButton[kind="icon"] {{ background: transparent; border: 1px solid transparent; padding: 0;
    min-width: {CONTROL_H - 2}px; max-width: {CONTROL_H - 2}px; }}
QPushButton[kind="icon"]:hover, QToolButton[kind="icon"]:hover {{ background: {c['bg.subtle']}; }}
QPushButton[kind="icon"]:focus, QToolButton[kind="icon"]:focus {{ border: 2px solid {c['accent']}; }}
QPushButton[kind="icon"]:disabled, QToolButton[kind="icon"]:disabled {{ background: transparent; border: 1px solid transparent; }}
QPushButton[kind="link"] {{ background: transparent; border: 1px solid transparent; color: {c['accent']}; font-weight: 400; padding: 0 2px; min-height: 22px; }}
QPushButton[kind="link"]:hover, QPushButton[kind="link"]:focus {{ text-decoration: underline; }}
QPushButton[kind="link"]:focus {{ border: 2px solid {c['accent']}; padding: 0 1px; }}
QPushButton[kind="chip"] {{ background: {c['neutral.bg']}; color: {c['neutral.text']}; border: 1px solid transparent; font-weight: 400;
    font-size: {SIZE['caption']}px; min-height: 22px; padding: 0 6px; }}
QPushButton[kind="chip"]:focus {{ border: 2px solid {c['accent']}; padding: 0 5px; }}
QToolButton::menu-indicator {{ image: none; }}
QToolButton[popupMode="1"] {{ padding-right: 22px; }}
QToolButton::menu-button {{ border-left: 1px solid {c['accent.on']}; width: 20px; }}

QLineEdit, QPlainTextEdit, QTextEdit, QTextBrowser, QSpinBox, QDoubleSpinBox, QComboBox, QKeySequenceEdit {{
    background: {c['bg.surface']}; border: 1px solid {c['border.strong']}; border-radius: {RADIUS_CONTROL}px;
    selection-background-color: {c['accent']}; selection-color: {c['accent.on']}; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ min-height: {CONTROL_H - 2}px; padding: 0 8px; }}
QPlainTextEdit, QTextEdit, QTextBrowser {{ padding: 6px; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QTextBrowser:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border: 2px solid {c['accent']}; }}
QLineEdit:disabled, QPlainTextEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
    background: {c['bg.subtle']}; color: {c['text.disabled']}; border: 1px solid {c['border']}; }}
QLineEdit:read-only, QPlainTextEdit[readOnly="true"] {{ background: {c['bg.subtle']}; }}
QLineEdit[invalid="true"], QPlainTextEdit[invalid="true"], QSpinBox[invalid="true"] {{ border: 1px solid {c['rec']}; }}
QLineEdit[role="mono"], QPlainTextEdit[role="mono"] {{ font-family: {MONO_FAMILY}; font-size: {SIZE['mono']}px; }}
QTextBrowser[role="plain"] {{ border: none; background: {c['bg.surface']}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ image: url(ARROW_DOWN); width: 12px; height: 12px; }}
QSpinBox, QDoubleSpinBox {{ padding-right: 24px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right; width: 22px; border: none; background: transparent; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right; width: 22px; border: none; background: transparent; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url(ARROW_UP); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url(ARROW_DOWN); width: 10px; height: 10px; }}
QLineEdit QToolButton, QLineEdit QToolButton:hover {{ min-height: 0; min-width: 0; padding: 0; border: none; background: transparent; }}
QComboBox QAbstractItemView {{ background: {c['bg.surface']}; border: 1px solid {c['border.strong']}; selection-background-color: {c['bg.selected']};
    selection-color: {c['text.primary']}; outline: none; }}
QCheckBox, QRadioButton {{ spacing: 8px; min-height: 24px; border: 1px solid transparent; border-radius: 6px; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {c['text.disabled']}; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid {c['border.strong']}; background: {c['bg.surface']}; }}
QCheckBox::indicator {{ border-radius: 3px; }}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border: 1px solid {c['accent']}; image: url(CHECK_MARK); }}
QRadioButton::indicator:checked {{ width: 8px; height: 8px; background: {c['bg.surface']}; border: 5px solid {c['accent']}; border-radius: 9px; }}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{ border: 1px solid {c['border']}; background: {c['bg.subtle']}; }}
QCheckBox:focus, QRadioButton:focus {{ border: 1px solid {c['accent']}; }}
QCheckBox[switch="true"]::indicator {{ width: 36px; height: 20px; border: none; background: transparent; image: url(SWITCH_OFF); }}
QCheckBox[switch="true"]::indicator:checked {{ image: url(SWITCH_ON); }}
QCheckBox[switch="true"]::indicator:disabled {{ image: url(SWITCH_OFF_DIS); }}
QCheckBox[switch="true"]::indicator:checked:disabled {{ image: url(SWITCH_ON_DIS); }}

QListView, QListWidget, QTableView, QTableWidget, QTreeView {{ background: {c['bg.surface']}; border: 1px solid {c['border']};
    border-radius: {RADIUS_CONTROL}px; outline: none; }}
QListView:focus, QListWidget:focus, QTableView:focus, QTableWidget:focus {{ border: 2px solid {c['accent']}; }}
QListWidget::indicator {{ width: 16px; height: 16px; border: 1px solid {c['border.strong']}; border-radius: 3px; background: {c['bg.surface']}; }}
QListWidget::indicator:checked {{ background: {c['accent']}; border: 1px solid {c['accent']}; image: url(CHECK_MARK); }}
QListView[role="plainlist"] {{ border: none; background: transparent; border-radius: 0; }}
QListView[role="plainlist"]:focus {{ border: none; }}
QListWidget::item {{ padding: 6px 8px; min-height: 22px; }}
QListWidget::item:hover {{ background: {c['bg.subtle']}; }}
QListWidget::item:selected {{ background: {c['bg.selected']}; color: {c['text.primary']}; }}
QHeaderView::section {{ background: {c['bg.subtle']}; border: none; border-bottom: 1px solid {c['border']}; padding: 6px 8px;
    font-size: {SIZE['caption']}px; color: {c['text.secondary']}; font-weight: 600; }}
QTableView, QTableWidget {{ gridline-color: {c['border']}; }}
QTableWidget::item {{ padding: 4px 8px; }}
QTableWidget::item:selected {{ background: {c['bg.selected']}; color: {c['text.primary']}; }}

QTabWidget::pane {{ border: none; border-top: 1px solid {c['border']}; }}
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{ background: transparent; padding: 8px 14px; border: none; border-bottom: 3px solid transparent; color: {c['text.secondary']}; font-weight: 600; }}
QTabBar::tab:selected {{ color: {c['text.primary']}; border-bottom: 3px solid {c['accent']}; }}
QTabBar::tab:hover {{ background: {c['bg.subtle']}; }}
QTabBar::tab:focus {{ border: 2px solid {c['accent']}; }}

QProgressBar {{ background: {c['meter.track']}; border: none; border-radius: 3px; min-height: 6px; max-height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 3px; }}
QSlider::groove:horizontal {{ height: 4px; background: {c['meter.track']}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {c['accent']}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -6px 0; border-radius: 8px; background: {c['accent']}; border: 1px solid {c['bg.surface']}; }}
QSlider::handle:horizontal:disabled {{ background: {c['text.disabled']}; }}
QSlider::sub-page:horizontal:disabled {{ background: {c['text.disabled']}; }}
QSlider:focus {{ border: 2px solid {c['accent']}; border-radius: {RADIUS_CONTROL}px; }}
QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c['border.strong']}; border-radius: 4px; min-height: 28px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {c['border.strong']}; border-radius: 4px; min-width: 28px; margin: 2px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QStatusBar {{ background: {c['bg.side']}; border-top: 1px solid {c['border']}; }}
QStatusBar::item {{ border: none; }}
QMenu {{ background: {c['bg.surface']}; border: 1px solid {c['border.strong']}; padding: 4px; }}
QMenu::item {{ padding: 6px 24px 6px 12px; border-radius: 3px; }}
QMenu::item:selected {{ background: {c['bg.selected']}; color: {c['text.primary']}; }}
QMenu::item:disabled {{ color: {c['text.disabled']}; }}
QMenu::separator {{ height: 1px; background: {c['border']}; margin: 4px 0; }}

QFrame[banner="info"] {{ background: {c['info.bg']}; border: 1px solid {c['accent']}; border-radius: {RADIUS_CONTROL}px; }}
QFrame[banner="warn"] {{ background: {c['warn.bg']}; border: 1px solid {c['warn.icon']}; border-radius: {RADIUS_CONTROL}px; }}
QFrame[banner="error"] {{ background: {c['err.bg']}; border: 1px solid {c['rec']}; border-radius: {RADIUS_CONTROL}px; }}
QFrame[banner="ok"] {{ background: {c['ok.bg']}; border: 1px solid {c['ok.icon']}; border-radius: {RADIUS_CONTROL}px; }}
QFrame[banner="info"] QLabel {{ color: {c['info.text']}; }}
QFrame[banner="warn"] QLabel {{ color: {c['warn.text']}; }}
QFrame[banner="error"] QLabel {{ color: {c['err.text']}; }}
QFrame[banner="ok"] QLabel {{ color: {c['ok.text']}; }}
QFrame[role="panel"] {{ background: {c['bg.surface']}; border: 1px solid {c['border']}; border-radius: {RADIUS_CARD}px; }}
QFrame[role="strip"] {{ background: {c['bg.surface']}; border: none; border-bottom: 1px solid {c['border']}; }}
QFrame[role="hero"] {{ background: {c['bg.surface']}; border: 1px solid {c['border']}; border-radius: {RADIUS_CARD}px; }}
QFrame[role="sidebar"] {{ background: {c['bg.side']}; border: none; border-right: 1px solid {c['border']}; }}
QFrame[role="statusbox"] {{ background: {c['bg.surface']}; border: 1px solid {c['border']}; border-radius: 10px; }}
QPushButton[kind="nav"] {{ text-align: left; padding: 0 10px; min-height: 40px; background: transparent; border: 1px solid transparent;
    border-left: 3px solid transparent; border-radius: 10px; color: {c['text.secondary']}; font-weight: 600; }}
QPushButton[kind="nav"]:hover {{ background: {c['bg.subtle']}; color: {c['text.primary']}; }}
QPushButton[kind="nav"]:checked {{ background: {c['bg.selected']}; color: {c['accent']}; border: 1px solid {c['border']}; border-left: 3px solid {c['accent']}; }}
QPushButton[kind="nav"]:focus {{ border: 2px solid {c['accent']}; padding: 0 9px; }}
QLabel[role="count"] {{ background: {c['info.bg']}; color: {c['info.text']}; border-radius: 9px; font-size: 11px; font-weight: 700; padding: 1px 7px; }}
QPushButton[kind="card"] {{ background: {c['bg.surface']}; border: 1px solid {c['border']}; border-radius: {RADIUS_CARD}px; padding: 0; min-height: 90px; }}
QPushButton[kind="card"]:hover {{ background: {c['bg.subtle']}; border: 1px solid {c['border.strong']}; }}
QPushButton[kind="card"]:focus {{ border: 2px solid {c['accent']}; padding: 0; min-height: 88px; }}
QFrame[role="pill"] {{ background: {c['neutral.bg']}; border: 1px solid {c['border']}; border-radius: 14px; }}
QFrame[tone="ok"] {{ background: {c['ok.bg']}; }} QFrame[tone="ok"] QLabel {{ color: {c['ok.text']}; }}
QFrame[tone="rec"] {{ background: {c['err.bg']}; }} QFrame[tone="rec"] QLabel {{ color: {c['err.text']}; }}
QFrame[tone="warn"] {{ background: {c['warn.bg']}; }} QFrame[tone="warn"] QLabel {{ color: {c['warn.text']}; }}
QFrame[role="card"] QFrame[role="strip"] {{ background: transparent; border: none; border-top: 1px solid {c['border']}; }}
QFrame[role="codebox"] {{ background: {c['bg.subtle']}; border: 1px solid {c['border']}; border-radius: {RADIUS_CONTROL}px; }}
"""
    return q


def apply_theme(app, name: str = "dark") -> None:
    """Fusion base style + the stylesheet (UI-SPEC section 8). In Windows high-contrast mode the custom
    colours are dropped and the system palette is used (6.3)."""
    from . import icons

    set_theme(name)
    app.setStyle("Fusion")
    if _windows_high_contrast():
        app.setStyleSheet("")
        return
    app.setPalette(_palette())  # for what the stylesheet cannot reach: links in summaries, placeholders
    app.setStyleSheet(build_qss().replace("CHECK_MARK", icons.check_mark_file())
                      .replace("SWITCH_OFF_DIS", icons.switch_file(False, False)).replace("SWITCH_ON_DIS", icons.switch_file(True, False))
                      .replace("SWITCH_OFF", icons.switch_file(False, True)).replace("SWITCH_ON", icons.switch_file(True, True))
                      .replace("ARROW_DOWN", icons.arrow_file("chevron-down")).replace("ARROW_UP", icons.arrow_file("chevron-up")))


def _palette():
    from PySide6.QtGui import QColor, QPalette

    pal = QPalette()
    roles = QPalette.ColorRole
    for role, token in ((roles.Window, "bg.window"), (roles.WindowText, "text.primary"), (roles.Base, "bg.surface"),
                        (roles.AlternateBase, "bg.subtle"), (roles.Text, "text.primary"), (roles.Button, "bg.surface"),
                        (roles.ButtonText, "text.primary"), (roles.ToolTipBase, "bg.surface"), (roles.ToolTipText, "text.primary"),
                        (roles.Highlight, "accent"), (roles.HighlightedText, "accent.on"), (roles.Link, "accent"),
                        (roles.LinkVisited, "accent"), (roles.PlaceholderText, "text.secondary")):
        pal.setColor(role, QColor(tok(token)))
    return pal


def _windows_high_contrast() -> bool:
    import sys

    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class HIGHCONTRAST(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD), ("lpszDefaultScheme", wintypes.LPWSTR)]

        hc = HIGHCONTRAST()
        hc.cbSize = ctypes.sizeof(hc)
        if ctypes.windll.user32.SystemParametersInfoW(0x0042, hc.cbSize, ctypes.byref(hc), 0):  # SPI_GETHIGHCONTRAST
            return bool(hc.dwFlags & 0x1)  # HCF_HIGHCONTRASTON
    except Exception:
        pass
    return False
