"""Keep-alive silence and the test tone (ARCHITECTURE 5.2).

Windows delivers no loopback packets while nothing plays. While recording, `KeepAlive` plays digital
silence to the output device so that the loopback stream never stops (verified in spike 02). The
user hears nothing and the zeros add nothing to the recording.

This module does not import PyAudio: it gets a blocking output stream from the backend.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable

import numpy as np

from .devices import OutputStream

log = logging.getLogger(__name__)

TONE_HZ = 440.0
TONE_AMPLITUDE = 0.05  # quiet: a person may be wearing the headset
TAIL_SECONDS = 0.2


def tone_pcm(rate: int, channels: int, seconds: float, *, hz: float = TONE_HZ, amplitude: float = TONE_AMPLITUDE) -> bytes:
    n = max(1, int(rate * seconds))
    t = np.arange(n, dtype=np.float64) / rate
    w = np.sin(2 * np.pi * hz * t) * amplitude
    ramp = min(n // 2, max(1, int(0.02 * rate)))
    w[:ramp] *= np.linspace(0.0, 1.0, ramp)
    w[-ramp:] *= np.linspace(1.0, 0.0, ramp)
    pcm = (w * 32767.0).astype("<i2")
    return np.repeat(pcm[:, None], channels, axis=1).tobytes()


class KeepAlive:
    """One thread that writes silence to an output stream until stopped or until the device fails."""

    def __init__(self, open_output: Callable[[str], OutputStream], device_id: str = "") -> None:
        self.device_id = device_id
        self._open_output = open_output
        self._stop = threading.Event()
        self._failed = False
        self._thread: threading.Thread | None = None
        self._stream: OutputStream | None = None

    def start(self) -> None:
        """Opens the stream on the caller's thread (so a failure is raised here), then plays in a thread."""
        self._stream = self._open_output(self.device_id)
        self._thread = threading.Thread(target=self._run, name="mr-keepalive", daemon=True)
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._failed

    def _run(self) -> None:
        stream = self._stream
        assert stream is not None
        block = bytes(max(1, stream.sample_rate // 10) * stream.channels * 2)  # 100 ms of zeros
        try:
            while not self._stop.is_set():
                stream.write(block)
        except Exception as e:  # noqa: BLE001 - the output device went away; the recorder restarts us
            self._failed = True
            log.warning("keep-alive stopped: %s: %s", type(e).__name__, e)
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                log.exception("closing the keep-alive stream")

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)
            if t.is_alive():
                log.warning("keep-alive thread did not stop within %.1f s", timeout)


def play_tone(open_output: Callable[[str], OutputStream], device_id: str = "", seconds: float = 2.0) -> threading.Thread:
    """Play a quiet tone in a background thread (Settings > Audio: 'the speaker meter should move')."""
    seconds = min(max(0.1, float(seconds)), 10.0)

    def run() -> None:
        try:
            stream = open_output(device_id)
        except Exception:  # noqa: BLE001
            log.exception("test tone: cannot open the output device")
            return
        try:
            stream.write(tone_pcm(stream.sample_rate, stream.channels, seconds))
            # a little silence after it: closing the stream can cut the last buffers (measured: 80 ms)
            stream.write(bytes(int(stream.sample_rate * TAIL_SECONDS) * stream.channels * 2))
        except Exception:  # noqa: BLE001
            log.exception("test tone failed")
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                log.exception("closing the tone stream")

    t = threading.Thread(target=run, name="mr-tone", daemon=True)
    t.start()
    return t
