"""Keep the PC awake while a recording is in progress (REC-14).

`SetThreadExecutionState` belongs to the calling thread: `hold()` and `release()` must be called on the
same long-lived thread (the recorder's writer thread). The display may still switch off.
"""
from __future__ import annotations

import logging
import sys

log = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _set(flags: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags)))
    except Exception:  # noqa: BLE001
        log.exception("SetThreadExecutionState failed")
        return False


class KeepAwake:
    def __init__(self) -> None:
        self.active = False

    def hold(self) -> None:
        if not self.active:
            self.active = _set(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            if not self.active:
                log.warning("could not ask Windows to stay awake")

    def release(self) -> None:
        if self.active:
            _set(ES_CONTINUOUS)
            self.active = False
