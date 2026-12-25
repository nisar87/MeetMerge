"""Audio devices: Windows endpoint ids and names (Core Audio through pycaw/comtypes), and the small
`AudioBackend` interface the recorder uses to reach devices. The real backend is in `wasapi.py`; tests
use `testing.FakeBackend`. Nothing here opens a stream.

Endpoint ids are stable across restarts ('{0.0.0.00000000}.{guid}' for outputs, '{0.0.1.00000000}.{guid}'
for inputs). PortAudio does not know these ids, so a device is matched to PortAudio by its friendly name
(verified on the target PC: the names are identical; a loopback device is '<output name> [Loopback]').
"""
from __future__ import annotations

import logging
import threading
import warnings
from dataclasses import dataclass
from typing import Callable, Protocol

from ..contracts.recorder import AudioSource, DeviceList
from ..contracts.types import StreamKind

log = logging.getLogger(__name__)

_RENDER = 0  # EDataFlow.eRender
_CAPTURE = 1  # EDataFlow.eCapture
_ROLE_CONSOLE = 0
_ROLE_COMMUNICATIONS = 2
_STATE_ACTIVE = 1


@dataclass(frozen=True, slots=True)
class Endpoint:
    id: str
    name: str
    kind: StreamKind  # SYSTEM = output device, MIC = input device


@dataclass(slots=True)
class OpenedSource:
    """A capture source for one stream, not opened yet (the recorder calls `source.open(callback)`)."""

    source: AudioSource
    device_id: str
    device_name: str


class OutputStream(Protocol):
    """A blocking playback stream, used for the keep-alive silence and the test tone."""

    sample_rate: int
    channels: int

    def write(self, pcm16: bytes) -> None: ...

    def close(self) -> None: ...


class AudioBackend(Protocol):
    """Everything the recorder needs from the audio system."""

    def list_devices(self) -> DeviceList: ...

    def default_id(self, kind: StreamKind) -> str:
        """Endpoint id of the Windows default device, '' when there is none."""
        ...

    def call_default(self, kind: StreamKind) -> tuple[str, str]:
        """(endpoint id, name) of the device Windows uses for calls (its "default communications device"), ('', '') when none."""
        ...

    def is_present(self, kind: StreamKind, device_id: str) -> bool:
        """Is this endpoint connected and enabled right now?"""
        ...

    def can_open(self, kind: StreamKind, device_id: str) -> bool:
        """Can `open_source` reach this device without `rescan()`?"""
        ...

    def open_source(self, kind: StreamKind, device_id: str = "") -> OpenedSource:
        """'' = the Windows default. Raises LookupError when there is no such device, OSError when it cannot be opened."""
        ...

    def open_output(self, device_id: str = "") -> OutputStream: ...

    def rescan(self) -> None:
        """Look for new devices. Every source and output stream must be closed first."""
        ...

    def close(self) -> None: ...


# --------------------------------------------------------------------------- Core Audio (pycaw)

_tls = threading.local()


def _enumerator():
    """One IMMDeviceEnumerator per thread (COM is initialised once per thread and kept)."""
    enum = getattr(_tls, "enumerator", None)
    if enum is None:
        import comtypes
        from pycaw.constants import CLSID_MMDeviceEnumerator
        from pycaw.pycaw import IMMDeviceEnumerator

        try:
            comtypes.CoInitialize()
        except OSError:
            pass  # already initialised with another threading model: usable as it is
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
        _tls.enumerator = enum
    return enum


def _flow(kind: StreamKind) -> int:
    return _RENDER if kind is StreamKind.SYSTEM else _CAPTURE


def _friendly_name(dev) -> str:
    """PKEY_Device_FriendlyName of an IMMDevice. Read directly (0.3 ms); pycaw's own helper reads every
    property of the device (40 ms each, measured)."""
    try:
        import comtypes
        from pycaw.api.mmdeviceapi import PROPERTYKEY

        key = PROPERTYKEY()
        key.fmtid = comtypes.GUID("{a45c254e-df1c-4efd-8020-67d146a850e0}")
        key.pid = 14
        value = dev.OpenPropertyStore(0).GetValue(key)  # 0 = STGM_READ
        try:
            name = value.GetValue()
        finally:
            value.clear()
        if isinstance(name, str) and name:
            return name
    except Exception:  # noqa: BLE001 - fall back to the slow, proven way
        pass
    from pycaw.pycaw import AudioUtilities

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return AudioUtilities.CreateDevice(dev).FriendlyName or ""


def default_endpoint_id(kind: StreamKind, *, for_calls: bool = False) -> str:
    """'' when Windows has no default device of this kind (or Core Audio cannot be asked)."""
    try:
        return _enumerator().GetDefaultAudioEndpoint(_flow(kind), _ROLE_COMMUNICATIONS if for_calls else _ROLE_CONSOLE).GetId() or ""
    except Exception:  # noqa: BLE001 - COMError E_NOTFOUND when there is no device
        return ""


def endpoint_present(device_id: str) -> bool:
    if not device_id:
        return False
    try:
        return int(_enumerator().GetDevice(device_id).GetState()) == _STATE_ACTIVE
    except Exception:  # noqa: BLE001
        return False


def endpoint_name(device_id: str) -> str:
    if not device_id:
        return ""
    try:
        return _friendly_name(_enumerator().GetDevice(device_id))
    except Exception:  # noqa: BLE001
        return ""


def list_endpoints(kind: StreamKind) -> list[Endpoint]:
    """Connected, enabled endpoints of one kind. Empty when Core Audio cannot be asked."""
    out: list[Endpoint] = []
    try:
        collection = _enumerator().EnumAudioEndpoints(_flow(kind), _STATE_ACTIVE)
        for i in range(collection.GetCount()):
            dev = collection.Item(i)
            try:
                out.append(Endpoint(dev.GetId(), _friendly_name(dev), kind))
            except Exception:  # noqa: BLE001 - a device that vanished while we looked
                continue
    except Exception:  # noqa: BLE001
        log.exception("could not list audio endpoints")
    return out


# --------------------------------------------------------------------------- helpers shared by backends


def resolve_wanted(backend: AudioBackend, kind: StreamKind, fixed_id: str) -> str:
    """Which endpoint a stream should use now: the device chosen in settings while it is connected,
    otherwise the Windows default (REC-6, REC-8). '' = there is no device at all."""
    if fixed_id and backend.is_present(kind, fixed_id):
        return fixed_id
    return backend.default_id(kind)


Unsubscribe = Callable[[], None]
