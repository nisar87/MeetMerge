"""`AudioPlayer`: plays both streams of a meeting together (UI-3) through a QAudioSink, from the
`MeetingAudio` reader of the audio package. Speed changes keep the pitch (a small WSOLA time
stretch). Playback is switched off while a recording is in progress (D-6), because the sound would
be recorded into the current meeting. OWNER: D.

The sink and the reader are injectable, so the logic is tested without an audio device.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Protocol

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

log = logging.getLogger("meetmerge.ui.playback")

SPEEDS = (0.75, 1.0, 1.25, 1.5, 2.0)
TICK_MS = 40
CHUNK_MS = 200


class AudioReader(Protocol):
    sample_rate: int
    duration_ms: int

    def read(self, start_ms: int, frames: int) -> "np.ndarray": ...

    def close(self) -> None: ...


class Sink(Protocol):
    def start(self, sample_rate: int) -> None: ...

    def write(self, pcm: bytes) -> None: ...

    def free_bytes(self) -> int: ...

    def buffered_bytes(self) -> int: ...

    def set_volume(self, volume: float) -> None: ...

    def suspend(self) -> None: ...

    def resume(self) -> None: ...

    def stop(self) -> None: ...


class QtSink:
    """16-bit mono output on the default Windows output device."""

    def __init__(self) -> None:
        self._sink = None
        self._device = None
        self._volume = 1.0
        self._size = 0

    def start(self, sample_rate: int) -> None:
        from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices

        fmt = QAudioFormat()
        fmt.setSampleRate(sample_rate)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            raise RuntimeError("no audio output device")
        self._sink = QAudioSink(device, fmt)
        self._sink.setBufferSize(sample_rate * 2 * 400 // 1000)  # 400 ms
        self._sink.setVolume(self._volume)
        self._device = self._sink.start()
        if self._device is None:
            raise RuntimeError("the audio output could not be opened")
        self._size = self._sink.bufferSize()

    def write(self, pcm: bytes) -> None:
        if self._device is not None:
            self._device.write(pcm)

    def free_bytes(self) -> int:
        return self._sink.bytesFree() if self._sink is not None else 0

    def buffered_bytes(self) -> int:
        return max(0, self._size - self._sink.bytesFree()) if self._sink is not None else 0

    def set_volume(self, volume: float) -> None:
        self._volume = volume
        if self._sink is not None:
            self._sink.setVolume(volume)

    def suspend(self) -> None:
        if self._sink is not None:
            self._sink.suspend()

    def resume(self) -> None:
        if self._sink is not None:
            self._sink.resume()

    def stop(self) -> None:
        if self._sink is not None:
            self._sink.stop()
            self._sink.deleteLater()
        self._sink = self._device = None


def _open_meeting_audio(folder: Path) -> AudioReader:
    from ..audio import MeetingAudio  # owner A; imported when the first meeting is played

    return MeetingAudio(folder)


class TimeStretcher:
    """WSOLA: plays faster or slower without changing the pitch. Frames of 30 ms overlap by half; each
    frame is taken where it fits the previous one best (search of +-5 ms), which avoids the rough
    sound of plain overlap-add."""

    def __init__(self, sample_rate: int) -> None:
        self.window = int(sample_rate * 0.030) // 2 * 2
        self.hop = self.window // 2
        self.search = int(sample_rate * 0.005)
        self._win = np.hanning(self.window + 1)[:-1].astype(np.float32)
        self.reset()

    def reset(self) -> None:
        self._tail = np.zeros(self.hop, dtype=np.float32)
        self._expected: np.ndarray | None = None  # the natural continuation of the last frame

    def source_needed(self, out_frames: int, speed: float) -> int:
        n = max(1, out_frames // self.hop)
        return int((n - 1) * self.hop * speed) + self.window + 2 * self.search

    def process(self, src: np.ndarray, speed: float) -> tuple[np.ndarray, int]:
        """Stretch `src` (int16). Returns (output int16, source frames consumed)."""
        x = src.astype(np.float32)
        step = self.hop * speed
        usable = len(x) - self.window - 2 * self.search
        if usable < 0:
            return np.zeros(0, dtype=np.int16), len(x)
        n = int(usable // step) + 1
        out = np.empty(n * self.hop, dtype=np.float32)
        for k in range(n):
            nominal = self.search + int(k * step)
            start = nominal
            if self._expected is not None:
                region = x[nominal - self.search: nominal + self.search + self.hop]
                corr = np.correlate(region, self._expected, mode="valid")
                start = nominal - self.search + int(np.argmax(corr))
            frame = x[start: start + self.window] * self._win
            out[k * self.hop: (k + 1) * self.hop] = frame[: self.hop] + self._tail
            self._tail = frame[self.hop:].copy()
            nxt = start + self.hop
            self._expected = x[nxt: nxt + self.hop].copy() if nxt + self.hop <= len(x) else None
        consumed = int(n * step)
        return np.clip(out, -32768, 32767).astype(np.int16), min(consumed, len(x))


class AudioPlayer(QObject):
    position_changed = Signal(int)  # ms in the meeting
    state_changed = Signal()  # playing / paused / loaded / enabled changed
    error = Signal(str)  # text id, e.g. 'PLAYER_ERR'

    def __init__(self, parent: QObject | None = None, open_audio: Callable[[Path], AudioReader] | None = None,
                 sink_factory: Callable[[], Sink] | None = None) -> None:
        super().__init__(parent)
        self._open = open_audio or _open_meeting_audio
        self._sink_factory = sink_factory or QtSink
        self._reader: AudioReader | None = None
        self._sink: Sink | None = None
        self._stretch: TimeStretcher | None = None
        self._folder: Path | None = None
        self._read_ms = 0.0  # how far the source has been read
        self._position_ms = 0
        self._speed = 1.0
        self._volume = 1.0
        self._playing = False
        self._recording = False
        self.duration_ms = 0
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._pump)

    # ---- state
    @property
    def has_audio(self) -> bool:
        return self._folder is not None

    @property
    def enabled(self) -> bool:
        """False while recording (D-6) or when the meeting has no audio."""
        return self.has_audio and not self._recording

    @property
    def recording_active(self) -> bool:
        return self._recording

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def position_ms(self) -> int:
        return self._position_ms

    @property
    def speed(self) -> float:
        return self._speed

    # ---- loading
    def load(self, folder: Path | None, duration_ms: int = 0) -> None:
        """Choose the meeting to play. None = this meeting has no audio. The file is opened at the first Play."""
        self.stop()
        self._folder = Path(folder) if folder else None
        self.duration_ms = duration_ms
        self._position_ms = 0
        self._read_ms = 0.0
        self.position_changed.emit(0)
        self.state_changed.emit()

    def _ensure_open(self) -> bool:
        if self._reader is not None:
            return True
        if self._folder is None:
            return False
        try:
            self._reader = self._open(self._folder)
            self.duration_ms = int(self._reader.duration_ms) or self.duration_ms
            self._stretch = TimeStretcher(self._reader.sample_rate)
        except Exception as e:  # noqa: BLE001
            log.warning("audio could not be opened: %r", e)
            self._reader = None
            self.error.emit("PLAYER_ERR")
            return False
        return True

    def set_recording_active(self, active: bool) -> None:
        """D-6: no playback while a recording is in progress."""
        if active == self._recording:
            return
        self._recording = active
        if active:
            self.pause()
        self.state_changed.emit()

    # ---- transport
    def play(self) -> bool:
        if not self.enabled or self._playing:
            return self._playing
        if not self._ensure_open():
            return False
        if self.duration_ms and self._position_ms >= self.duration_ms - 50:
            self._seek_internal(0)
        try:
            if self._sink is None:
                self._sink = self._sink_factory()
                self._sink.set_volume(self._volume)
                self._sink.start(self._reader.sample_rate)
            else:
                self._sink.resume()
        except Exception as e:  # noqa: BLE001
            log.warning("audio output failed: %r", e)
            self._sink = None
            self.error.emit("PLAYER_ERR")
            return False
        self._playing = True
        self._timer.start()
        self._pump()
        self.state_changed.emit()
        return True

    def pause(self) -> None:
        if not self._playing:
            return
        self._playing = False
        self._timer.stop()
        if self._sink is not None:
            try:
                self._sink.suspend()
            except Exception:  # noqa: BLE001
                pass
        self.state_changed.emit()

    def toggle(self) -> None:
        self.pause() if self._playing else self.play()

    def stop(self) -> None:
        self._playing = False
        self._timer.stop()
        self._drop_sink()
        if self._reader is not None:
            try:
                self._reader.close()
            except Exception:  # noqa: BLE001
                pass
        self._reader = None
        self._stretch = None

    def _drop_sink(self) -> None:
        if self._sink is not None:
            try:
                self._sink.stop()
            except Exception:  # noqa: BLE001
                pass
            self._sink = None

    def seek(self, ms: int) -> None:
        if not self.has_audio:
            return
        was_playing = self._playing
        self._seek_internal(ms)
        if was_playing:  # drop what is still in the output buffer, then go on from the new place
            self._playing = False
            self._timer.stop()
            self._drop_sink()
            self.play()

    def _seek_internal(self, ms: int) -> None:
        ms = max(0, min(int(ms), self.duration_ms)) if self.duration_ms else max(0, int(ms))
        self._position_ms = ms
        self._read_ms = float(ms)
        if self._stretch is not None:
            self._stretch.reset()
        self.position_changed.emit(ms)

    def skip(self, delta_ms: int) -> None:
        self.seek(self._position_ms + delta_ms)

    def play_from(self, ms: int) -> bool:
        """Click on a transcript line or a citation: jump there and play."""
        if not self.enabled:
            return False
        self._seek_internal(ms)
        if self._playing:
            self._playing = False
            self._timer.stop()
            self._drop_sink()
        return self.play()

    def set_speed(self, speed: float) -> None:
        self._speed = max(0.5, min(2.0, float(speed)))
        if self._stretch is not None:
            self._stretch.reset()

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, float(volume)))
        if self._sink is not None:
            self._sink.set_volume(self._volume)

    # ---- feeding the sink
    def _pump(self) -> None:
        if not self._playing or self._reader is None or self._sink is None:
            return
        rate = self._reader.sample_rate
        chunk = rate * CHUNK_MS // 1000
        try:
            while self._sink.free_bytes() >= chunk * 2:
                if self.duration_ms and self._read_ms >= self.duration_ms:
                    break
                if self._speed == 1.0:
                    data = np.asarray(self._reader.read(int(self._read_ms), chunk), dtype=np.int16)
                    consumed = len(data)
                else:
                    need = self._stretch.source_needed(chunk, self._speed)
                    src = np.asarray(self._reader.read(int(self._read_ms), need), dtype=np.int16)
                    data, consumed = self._stretch.process(src, self._speed)
                if consumed <= 0 or len(data) == 0:
                    self._read_ms = float(self.duration_ms or self._read_ms)
                    break
                self._sink.write(data.tobytes())
                self._read_ms += consumed * 1000.0 / rate
            buffered_ms = self._sink.buffered_bytes() / 2 * 1000.0 / rate * self._speed
        except Exception as e:  # noqa: BLE001
            log.warning("playback stopped: %r", e)
            self.pause()
            self.error.emit("PLAYER_ERR")
            return
        end = float(self.duration_ms) if self.duration_ms else self._read_ms
        position = int(max(0.0, min(end, self._read_ms - buffered_ms)))
        if position != self._position_ms:
            self._position_ms = position
            self.position_changed.emit(position)
        if self._read_ms >= end and buffered_ms <= 1:  # reached the end
            self._position_ms = int(end)
            self.position_changed.emit(self._position_ms)
            self._playing = False
            self._timer.stop()
            self._drop_sink()
            self.state_changed.emit()
