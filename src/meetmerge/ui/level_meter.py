"""The level meter of UI-SPEC 3.2: a bar from -60 dBFS to 0 dBFS in the colour of its source (amber and red when high), a peak-hold
tick, and a level word ('Sound detected' / 'No sound' / 'Too loud' / 'Paused') so nothing depends on
colour. OWNER: D.
"""
from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme
from .texts import t

FLOOR_DB = -60.0
QUIET_DB = -50.0  # under this for 2 s: 'No sound'
LOUD_DB = -3.0  # above this in the last 2 s: 'Too loud'
WARN_DB = -12.0
HOLD_S = 1.5
WORD_S = 2.0


def db_fraction(db: float) -> float:
    return max(0.0, min(1.0, (db - FLOOR_DB) / -FLOOR_DB))


class LevelMeter(QWidget):
    word_changed = Signal(str)  # text id: REC_LEVEL_OK / REC_LEVEL_NONE / REC_LEVEL_LOUD / REC_LEVEL_PAUSED

    def __init__(self, accessible_name: str, parent: QWidget | None = None, clock: Callable[[], float] = time.monotonic,
                 token: str = "accent") -> None:
        super().__init__(parent)
        self._clock = clock
        self._token = token  # the colour of this source: headphones cyan, microphone purple
        self._db = -120.0
        self._peak_db = -120.0
        self._peak_at = 0.0
        self._last_sound = None  # time of the last level above QUIET_DB
        self._last_loud = None
        self._first_at = None
        self._paused = False
        self._word = "REC_LEVEL_NONE"
        self.setAccessibleName(accessible_name)
        self.setAccessibleDescription(t(self._word))
        self.setMinimumSize(160, 12)
        self.setFixedHeight(12)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._timer = QTimer(self)  # 20 repaints a second while visible, for the peak tick and the word
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._refresh)

    def sizeHint(self) -> QSize:
        return QSize(200, 12)

    def showEvent(self, event) -> None:
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    # ---- input
    def set_level(self, peak_db: float) -> None:
        now = self._clock()
        self._db = peak_db
        if self._first_at is None:
            self._first_at = now
        if peak_db >= self._peak_db or now - self._peak_at > HOLD_S:
            self._peak_db, self._peak_at = peak_db, now
        if peak_db > QUIET_DB:
            self._last_sound = now
        if peak_db > LOUD_DB:
            self._last_loud = now
        self._update_word()
        self.update()

    def set_paused(self, paused: bool) -> None:
        if paused != self._paused:
            self._paused = paused
            self._update_word()
            self.update()

    def reset(self) -> None:
        self._db = self._peak_db = -120.0
        self._last_sound = self._last_loud = self._first_at = None
        self._update_word()
        self.update()

    # ---- output
    def word(self) -> str:
        """The id of the current level word."""
        return self._word

    def level_db(self) -> float:
        return self._db

    def _compute_word(self) -> str:
        if self._paused:
            return "REC_LEVEL_PAUSED"
        now = self._clock()
        if self._last_loud is not None and now - self._last_loud <= WORD_S:
            return "REC_LEVEL_LOUD"
        if self._last_sound is not None and now - self._last_sound <= WORD_S:
            return "REC_LEVEL_OK"
        return "REC_LEVEL_NONE"

    def _update_word(self) -> None:
        word = self._compute_word()
        if word != self._word:
            self._word = word
            self.setAccessibleDescription(t(word))
            self.word_changed.emit(word)

    def _refresh(self) -> None:
        if self._clock() - self._peak_at > HOLD_S and self._peak_db > self._db:
            self._peak_db, self._peak_at = self._db, self._clock()
        self._update_word()
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.tok("meter.track")))
        p.drawRoundedRect(r, 5, 5)
        frac = db_fraction(self._db)
        if frac > 0:
            if self._paused or not self.isEnabled():
                colour = theme.tok("text.disabled")
            elif self._db > LOUD_DB:
                colour = theme.tok("rec")
            elif self._db > WARN_DB:
                colour = theme.tok("warn.icon")
            else:
                colour = theme.tok(self._token)
            p.setBrush(QColor(colour))
            p.drawRoundedRect(QRectF(r.x(), r.y(), max(3.0, r.width() * frac), r.height()), 5, 5)
        peak = db_fraction(self._peak_db)
        if peak > 0 and not self._paused:
            p.setBrush(QColor(theme.tok("text.primary")))
            p.drawRect(QRectF(min(r.width() - 2, r.width() * peak), r.y(), 2, r.height()))
        p.end()
