"""WASAPI capture through PyAudioWPatch. The only file that imports `pyaudiowpatch`.

`WasapiSource` is one capture stream in callback mode (loopback of an output device, or a microphone).
Its callback does nothing except hand the bytes to the recorder's queue.
`WasapiBackend` implements `devices.AudioBackend`: device lists, opening sources and output streams.

PortAudio reads the device list once, when it is initialised. `rescan()` shuts PortAudio down and starts
it again; that is only possible while no stream is open, so the recorder closes everything first.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import pyaudiowpatch as pyaudio

from ..contracts.recorder import AudioDevice, DeviceList, SourceFormat
from ..contracts.types import StreamKind
from . import devices
from .devices import OpenedSource

log = logging.getLogger(__name__)

_LOOPBACK_TAG = "[Loopback]"
_BUFFER_MS = 20


class _Host:
    """The process-wide PortAudio instance. Every open/close/terminate goes through `lock`."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._pa: pyaudio.PyAudio | None = None
        self._table: list[dict] = []
        self.open_streams = 0

    def pa(self) -> pyaudio.PyAudio:
        with self.lock:
            if self._pa is None:
                self._pa = pyaudio.PyAudio()
                self._table = self._read_table(self._pa)
            return self._pa

    @staticmethod
    def _read_table(pa: pyaudio.PyAudio) -> list[dict]:
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        except OSError:
            log.error("WASAPI is not available")
            return []
        table = []
        for i in range(pa.get_device_count()):
            try:
                d = pa.get_device_info_by_index(i)
            except OSError:
                continue
            if d.get("hostApi") == wasapi["index"]:
                table.append(d)
        return table

    def table(self) -> list[dict]:
        with self.lock:
            self.pa()
            return list(self._table)

    def rescan(self) -> bool:
        """Re-initialise PortAudio. Returns False (and does nothing) while a stream is open."""
        with self.lock:
            if self.open_streams > 0:
                return False
            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:  # noqa: BLE001
                    log.exception("PortAudio terminate failed")
                self._pa = None
                self._table = []
            self.pa()
            return True

    def close(self) -> None:
        with self.lock:
            if self._pa is not None and self.open_streams == 0:
                try:
                    self._pa.terminate()
                except Exception:  # noqa: BLE001
                    log.exception("PortAudio terminate failed")
                self._pa = None
                self._table = []


_HOST = _Host()


class WasapiSource:
    """contracts.recorder.AudioSource for one PortAudio input device (a microphone or a loopback device)."""

    def __init__(self, host: _Host, index: int, rate: int, channels: int, name: str) -> None:
        self._host = host
        self._index = index
        self._rate = rate
        self._channels = channels
        self.name = name
        self._stream = None
        self._closed = False

    def open(self, on_chunk: Callable[[bytes, int, float], None]) -> SourceFormat:
        monotonic = time.monotonic

        def callback(in_data, frame_count, time_info, status):  # PortAudio thread: no files, no locks, no logging
            try:
                if in_data:
                    on_chunk(in_data, frame_count, monotonic())
            except Exception:  # noqa: BLE001 - never let an exception reach PortAudio
                pass
            return (None, pyaudio.paContinue)

        with self._host.lock:
            self._stream = self._host.pa().open(
                format=pyaudio.paInt16,
                channels=self._channels,
                rate=self._rate,
                input=True,
                input_device_index=self._index,
                frames_per_buffer=max(1, self._rate * _BUFFER_MS // 1000),
                stream_callback=callback,
            )
            self._host.open_streams += 1
        return SourceFormat(self._rate, self._channels)

    def is_alive(self) -> bool:
        s = self._stream
        if s is None or self._closed:
            return False
        try:
            return bool(s.is_active())
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        with self._host.lock:
            s, self._stream = self._stream, None
            if s is None or self._closed:
                self._closed = True
                return
            self._closed = True
            self._host.open_streams -= 1
            try:
                s.stop_stream()
            except Exception as e:  # noqa: BLE001 - normal when the device was unplugged
                log.info("stop_stream on %s: %s", self.name, e)
            try:
                s.close()
            except Exception as e:  # noqa: BLE001
                log.info("close on %s: %s", self.name, e)


class _Output:
    """devices.OutputStream: a blocking PortAudio playback stream."""

    def __init__(self, host: _Host, index: int, rate: int, channels: int) -> None:
        self._host = host
        self.sample_rate = rate
        self.channels = channels
        with host.lock:
            self._stream = host.pa().open(
                format=pyaudio.paInt16, channels=channels, rate=rate, output=True, output_device_index=index
            )
            host.open_streams += 1

    def write(self, pcm16: bytes) -> None:
        self._stream.write(pcm16)

    def close(self) -> None:
        with self._host.lock:
            s, self._stream = self._stream, None
            if s is None:
                return
            self._host.open_streams -= 1
            try:
                s.stop_stream()
            except Exception as e:  # noqa: BLE001
                log.info("stop_stream on output: %s", e)
            try:
                s.close()
            except Exception as e:  # noqa: BLE001
                log.info("close on output: %s", e)


class WasapiBackend:
    """The real `devices.AudioBackend`."""

    def __init__(self) -> None:
        self._host = _HOST

    # ------------------------------------------------------------------ PortAudio table lookups

    def _pa_output(self, name: str) -> dict | None:
        for d in self._host.table():
            if d["maxOutputChannels"] > 0 and not d.get("isLoopbackDevice") and d["name"] == name:
                return d
        return None

    def _pa_loopback(self, name: str) -> dict | None:
        loopbacks = [d for d in self._host.table() if d.get("isLoopbackDevice") and d["maxInputChannels"] > 0]
        for d in loopbacks:
            if d["name"] == f"{name} {_LOOPBACK_TAG}":
                return d
        for d in loopbacks:
            if name and name in d["name"]:
                return d
        return None

    def _pa_input(self, name: str) -> dict | None:
        for d in self._host.table():
            if d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice") and d["name"] == name:
                return d
        return None

    def _pa_capture(self, kind: StreamKind, name: str) -> dict | None:
        return self._pa_loopback(name) if kind is StreamKind.SYSTEM else self._pa_input(name)

    def _pa_default(self, kind: StreamKind) -> dict | None:
        """PortAudio's own idea of the default device (used when Core Audio gives no answer)."""
        try:
            with self._host.lock:
                pa = self._host.pa()
                if kind is StreamKind.SYSTEM:
                    return pa.get_default_wasapi_loopback()
                return pa.get_default_wasapi_device(d_in=True)
        except Exception:  # noqa: BLE001 - OSError / LookupError when there is none
            return None

    # ------------------------------------------------------------------ AudioBackend

    def list_devices(self) -> DeviceList:
        endpoints = {kind: devices.list_endpoints(kind) for kind in (StreamKind.SYSTEM, StreamKind.MIC)}
        # Windows knows the devices of this moment; PortAudio's list is from its start. Restart PortAudio
        # (about 0.3 s, only possible while nothing is open) only when Windows names a device it lacks.
        if any(self._pa_output(e.name) is None for e in endpoints[StreamKind.SYSTEM]) or any(
            self._pa_input(e.name) is None for e in endpoints[StreamKind.MIC]
        ):
            self._host.rescan()
        result: dict[StreamKind, list[AudioDevice]] = {StreamKind.SYSTEM: [], StreamKind.MIC: []}
        for kind in (StreamKind.SYSTEM, StreamKind.MIC):
            default = devices.default_endpoint_id(kind)
            for ep in endpoints[kind]:
                d = self._pa_output(ep.name) if kind is StreamKind.SYSTEM else self._pa_input(ep.name)
                if kind is StreamKind.SYSTEM:
                    lb = self._pa_loopback(ep.name)
                    channels = int(lb["maxInputChannels"]) if lb else int(d["maxOutputChannels"]) if d else 2
                else:
                    channels = int(d["maxInputChannels"]) if d else 1
                rate = int(d["defaultSampleRate"]) if d else 48000
                result[kind].append(AudioDevice(ep.id, ep.name, kind, ep.id == default, rate, channels))
        return DeviceList(outputs=tuple(result[StreamKind.SYSTEM]), inputs=tuple(result[StreamKind.MIC]))

    def default_id(self, kind: StreamKind) -> str:
        return devices.default_endpoint_id(kind)

    def call_default(self, kind: StreamKind) -> tuple[str, str]:
        device_id = devices.default_endpoint_id(kind, for_calls=True)
        return device_id, devices.endpoint_name(device_id)

    def is_present(self, kind: StreamKind, device_id: str) -> bool:
        return devices.endpoint_present(device_id)

    def can_open(self, kind: StreamKind, device_id: str) -> bool:
        name = devices.endpoint_name(device_id)
        return bool(name) and self._pa_capture(kind, name) is not None

    def open_source(self, kind: StreamKind, device_id: str = "") -> OpenedSource:
        wanted = device_id or devices.default_endpoint_id(kind)
        name = devices.endpoint_name(wanted) if wanted else ""
        d = self._pa_capture(kind, name) if name else None
        if d is None and not device_id:
            # Core Audio gave no default, or its name is unknown to PortAudio: take PortAudio's default
            d = self._pa_default(kind)
            if d is not None:
                name = d["name"].replace(f" {_LOOPBACK_TAG}", "")
                wanted = next((e.id for e in devices.list_endpoints(kind) if e.name == name), wanted)
        if d is None:
            raise LookupError(f"no {kind.value} device" + (f" named {name!r}" if name else ""))
        source = WasapiSource(self._host, int(d["index"]), int(d["defaultSampleRate"]), int(d["maxInputChannels"]), name)
        return OpenedSource(source=source, device_id=wanted, device_name=name)

    def open_output(self, device_id: str = "") -> _Output:
        wanted = device_id or devices.default_endpoint_id(StreamKind.SYSTEM)
        name = devices.endpoint_name(wanted) if wanted else ""
        d = self._pa_output(name) if name else None
        if d is None and not device_id:
            try:
                with self._host.lock:
                    d = self._host.pa().get_default_wasapi_device(d_out=True)
            except Exception:  # noqa: BLE001
                d = None
        if d is None:
            raise LookupError("no output device" + (f" named {name!r}" if name else ""))
        return _Output(self._host, int(d["index"]), int(d["defaultSampleRate"]), min(2, int(d["maxOutputChannels"])))

    def rescan(self) -> None:
        if not self._host.rescan():
            log.warning("rescan skipped: %d stream(s) still open", self._host.open_streams)

    def close(self) -> None:
        self._host.close()
