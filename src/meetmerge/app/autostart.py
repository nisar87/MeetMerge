"""'Start with Windows' (UI-7): one value under HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run.
The registry access is behind a small class so tests can use a fake and never touch the real registry.
OWNER: D.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol

from ..updates import stable_path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "MeetMerge"


class RunKey(Protocol):
    def read(self, name: str) -> str | None: ...

    def write(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


class WindowsRunKey:
    """The real per-user Run key."""

    def read(self, name: str) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, name)
                return str(value)
        except OSError:
            return None

    def write(self, name: str, value: str) -> None:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    def delete(self, name: str) -> None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
        except OSError:
            pass


class MemoryRunKey:
    """For tests."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def read(self, name: str) -> str | None:
        return self.values.get(name)

    def write(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


def launch_command(executable: str | None = None) -> str:
    """The command Windows runs at sign-in: the windowless Python of this install, starting in the tray."""
    exe = Path(executable or sys.executable)
    gui = exe.with_name("meetmerge-gui.exe")
    if gui.exists():
        return f'"{stable_path(gui)}" --tray'
    pythonw = exe.with_name("pythonw.exe")
    return f'"{pythonw if pythonw.exists() else exe}" -m meetmerge.app --tray'


class Autostart:
    def __init__(self, run_key: RunKey | None = None, command: str | None = None) -> None:
        self._key = run_key if run_key is not None else WindowsRunKey()
        self._command = command or launch_command()

    def is_enabled(self) -> bool:
        return self._key.read(VALUE_NAME) is not None

    def set_enabled(self, on: bool) -> None:
        """Write or remove the entry. Does nothing when it is already right."""
        current = self._key.read(VALUE_NAME)
        if on and current != self._command:
            self._key.write(VALUE_NAME, self._command)
        elif not on and current is not None:
            self._key.delete(VALUE_NAME)
