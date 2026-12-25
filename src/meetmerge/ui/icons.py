"""Line icons, drawn for this app in the style UI-SPEC 2.6 asks for (24px grid, 2px round stroke,
`currentColor`), using the Lucide names of the spec so real Lucide files can replace them later.
They are rendered through QSvgRenderer in a token colour and cached. OWNER: D.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import theme

_C = '<circle cx="{}" cy="{}" r="{}"/>'
ICONS: dict[str, str] = {
    "grid": '<rect x="3" y="3" width="8" height="10" rx="1.5"/><rect x="13" y="3" width="8" height="6" rx="1.5"/><rect x="3" y="15" width="8" height="6" rx="1.5"/><rect x="13" y="11" width="8" height="10" rx="1.5"/>',
    "mic": '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v4"/>',
    "headphones": '<path d="M4 14v-2a8 8 0 0 1 16 0v2"/><rect x="3" y="14" width="4" height="6" rx="1"/><rect x="17" y="14" width="4" height="6" rx="1"/>',
    "pause": '<rect x="6" y="4" width="4" height="16" rx="1" fill="currentColor"/><rect x="14" y="4" width="4" height="16" rx="1" fill="currentColor"/>',
    "play": '<path d="M7 4l12 8-12 8z" fill="currentColor"/>',
    "square": '<rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor"/>',
    "record": '<circle cx="12" cy="12" r="7" fill="currentColor"/>',
    "triangle-alert": '<path d="M12 3l10 17H2zM12 10v4M12 17h.01"/>',
    "circle-alert": '<circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5h.01"/>',
    "circle-check": '<circle cx="12" cy="12" r="9"/><path d="M8 12.5l3 3 5-6"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.5h.01"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    "lock-open": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 7.6-1.8"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.6-4.6"/>',
    "x": '<path d="M6 6l12 12M18 6L6 18"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><circle cx="12" cy="12" r="7"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.2 2.2M16.9 16.9l2.2 2.2M4.9 19.1l2.2-2.2M16.9 7.1l2.2-2.2"/>',
    "pencil": '<path d="M4 20l1-4L16 5l3 3L8 19zM14 7l3 3"/>',
    "trash-2": '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>',
    "copy": '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a1 1 0 0 1 1-1h9"/>',
    "download": '<path d="M12 4v11M7 11l5 5 5-5M5 20h14"/>',
    "refresh-cw": '<path d="M20 4v5h-5M4 20v-5h5M19.5 9A8 8 0 0 0 5.6 7M4.5 15a8 8 0 0 0 13.9 2"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "monitor": '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
    "cloud-upload": '<path d="M7 18a4 4 0 0 1-.5-8A6 6 0 0 1 18 9.5a4.3 4.3 0 0 1-.5 8.5M12 20v-8M9 15l3-3 3 3"/>',
    "tag": '<path d="M3 12V4h8l10 10-8 8z"/><circle cx="7.5" cy="8.5" r="1"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    "folder-open": '<path d="M3 19V6a1 1 0 0 1 1-1h5l2 3h8a1 1 0 0 1 1 1v2M3 19l3-8h16l-3 8z"/>',
    "external-link": '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    "ellipsis": '<circle cx="5" cy="12" r="1.2" fill="currentColor"/><circle cx="12" cy="12" r="1.2" fill="currentColor"/><circle cx="19" cy="12" r="1.2" fill="currentColor"/>',
    "chevron-down": '<path d="M6 9l6 6 6-6"/>',
    "chevron-up": '<path d="M6 15l6-6 6 6"/>',
    "chevron-right": '<path d="M9 6l6 6-6 6"/>',
    "arrow-up": '<path d="M12 19V5M6 11l6-6 6 6"/>',
    "arrow-down": '<path d="M12 5v14M6 13l6 6 6-6"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7"/>',
    "eye": '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "eye-off": '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/><path d="M3 3l18 18"/>',
    "rotate-ccw": '<path d="M4 4v5h5M4.6 14.5A8 8 0 1 0 6 6.5L4 9"/>',
    "rotate-cw": '<path d="M20 4v5h-5M19.4 14.5A8 8 0 1 1 18 6.5L20 9"/>',
    "volume-2": '<path d="M4 9h4l5-4v14l-5-4H4zM16 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11"/>',
    "plug": '<path d="M9 2v5M15 2v5M6 7h12v4a6 6 0 0 1-12 0zM12 17v5"/>',
    "file-text": '<path d="M6 3h8l5 5v13H6zM14 3v5h5M9 13h6M9 17h6"/>',
    "notebook-pen": '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6M3 7h3M3 12h3M3 17h3"/>',
    "life-buoy": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M5.6 5.6l3.6 3.6M14.8 14.8l3.6 3.6M18.4 5.6l-3.6 3.6M9.2 14.8l-3.6 3.6"/>',
    "list-checks": '<path d="M3 6l1.5 1.5L7 5M3 13l1.5 1.5L7 12M3 19h4M11 6h10M11 13h10M11 19h10"/>',
    "star": '<path d="M12 3l2.7 5.6 6.1.8-4.5 4.3 1.1 6.1L12 16.9 6.6 19.8l1.1-6.1L3.2 9.4l6.1-.8z" fill="currentColor"/>',
}

_cache: dict[tuple, QPixmap] = {}


def _svg(name: str, colour: str) -> bytes:
    body = ICONS[name].replace("currentColor", colour)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{colour}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    ).encode()


def pixmap(name: str, colour: str, size: int = 16) -> QPixmap:
    """One icon in a hex colour. Rendered at twice the size so it stays sharp on high-DPI screens."""
    key = (name, colour, size)
    pm = _cache.get(key)
    if pm is None:
        scale = 2
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        QSvgRenderer(QByteArray(_svg(name, colour))).render(p, QRectF(0, 0, size * scale, size * scale))
        p.end()
        pm.setDevicePixelRatio(scale)
        _cache[key] = pm
    return pm


def icon(name: str, token: str = "text.primary", size: int = 16) -> QIcon:
    """A QIcon in a token colour, with a disabled variant."""
    ic = QIcon()
    ic.addPixmap(pixmap(name, theme.tok(token), size), QIcon.Mode.Normal)
    ic.addPixmap(pixmap(name, theme.tok("text.disabled"), size), QIcon.Mode.Disabled)
    return ic


def token_pixmap(name: str, token: str, size: int = 16) -> QPixmap:
    return pixmap(name, theme.tok(token), size)


def mark_pixmap(shape: str, colour: str, size: int = 16) -> QPixmap:
    """The recording marks beside the state label: 'dot' (solid circle), 'ring' (hollow), 'bars' (paused), 'none'."""
    key = ("mark", shape, colour, size)
    pm = _cache.get(key)
    if pm is None:
        scale = 2
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.GlobalColor.transparent)
        if shape != "none":
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(scale, scale)
            col = QColor(colour)
            m = size * 0.19
            if shape == "dot":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawEllipse(QRectF(m, m, size - 2 * m, size - 2 * m))
            elif shape == "ring":
                p.setPen(QPen(col, 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QRectF(m + 1, m + 1, size - 2 * m - 2, size - 2 * m - 2))
            elif shape == "bars":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                w = size * 0.2
                p.drawRoundedRect(QRectF(size * 0.24, m, w, size - 2 * m), 1, 1)
                p.drawRoundedRect(QRectF(size * 0.56, m, w, size - 2 * m), 1, 1)
            p.end()
        pm.setDevicePixelRatio(scale)
        _cache[key] = pm
    return pm


def check_mark_file() -> str:
    """Path (forward slashes) of a small PNG tick for ticked checkboxes; QSS can only take images from files."""
    folder = Path(tempfile.gettempdir()) / "meetmerge-ui"
    path = folder / f"check-{theme.theme_name()}.png"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        pixmap("check", theme.tok("accent.on"), 14).save(str(path), "PNG")
    return path.as_posix()


def arrow_file(name: str) -> str:
    """Like check_mark_file: the arrows of combo boxes and spin boxes."""
    folder = Path(tempfile.gettempdir()) / "meetmerge-ui"
    path = folder / f"{name}-{theme.theme_name()}.png"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        pixmap(name, theme.tok("text.primary"), 12).save(str(path), "PNG")
    return path.as_posix()


def switch_file(on: bool, enabled: bool) -> str:
    """The picture of a switch (36 x 20, drawn at twice the size); the knob's side shows the state."""
    folder = Path(tempfile.gettempdir()) / "meetmerge-ui"
    path = folder / f"switch-{theme.theme_name()}-{int(on)}{int(enabled)}.png"
    folder.mkdir(parents=True, exist_ok=True)
    pm = QPixmap(72, 40)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if not enabled:
        p.setOpacity(0.45)
    p.setPen(Qt.PenStyle.NoPen if on else QPen(QColor(theme.tok("border.strong")), 2))
    p.setBrush(QColor(theme.tok("accent" if on else "bg.subtle")))
    p.drawRoundedRect(QRectF(1, 1, 70, 38), 19, 19)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(theme.tok("accent.on" if on else "text.secondary")))
    p.drawEllipse(QRectF(37 if on else 7, 6, 28, 28))
    p.end()
    pm.save(str(path), "PNG")
    return path.as_posix()


def clear_cache() -> None:
    _cache.clear()
