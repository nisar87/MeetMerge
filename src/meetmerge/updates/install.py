"""The installed copy on disk, and how a new version gets into it.

    <root>\\uv.exe                 installs Python and packages
    <root>\\python, <root>\\cache   uv's Python and package cache (packages are shared between versions)
    <root>\\versions\\0.2.0         one complete environment per version; `.ready` is written last
    <root>\\current                a junction to the version in use. Shortcuts, "Start with Windows" and the
                                  assistants' settings point here, so an update never changes them.

A new version is built beside the running one and tried out before `current` moves. Files in use are
never overwritten, and when anything fails the version in use stays exactly as it was.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from .release import Release, UpdateError, download, is_newer, parse_version

log = logging.getLogger("meetmerge.updates")
READY = ".ready"
GUI_EXE = "meetmerge-gui.exe"
STEP_SECONDS = 1800.0
NEEDED_BYTES = 2 * 1024**3
Progress = Callable[[str, int], None]  # step ('download' | 'packages' | 'test'), percent of the whole update


class InstallError(UpdateError):
    pass


class Install:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.versions = self.root / "versions"
        self.current = self.root / "current"
        self.uv = self.root / "uv.exe"

    # ---- what is there
    def current_dir(self) -> Path | None:
        try:
            return self.current.resolve(strict=True)
        except OSError:
            return None

    def is_ready(self, version: str) -> bool:
        return (self.versions / version / READY).is_file()

    # ---- a new version
    def install(self, release: Release, progress: Progress = lambda _s, _p: None) -> Path:
        """Build, try out and switch to `release`. Raises UpdateError and changes nothing in use on a failure."""
        target = self.versions / release.version
        if not self.is_ready(release.version):
            self.versions.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.root).free < NEEDED_BYTES:
                raise InstallError("disk", "less than 2 GB free")
            if target.exists():
                self._discard(target)  # a try that did not finish
                if target.exists():
                    raise InstallError("install", f"{target.name} is in use")
            try:
                self._build(release, target, progress)
            except BaseException:
                self._discard(target)
                raise
        self.switch_to(release.version)
        progress("test", 100)
        return target

    def _build(self, release: Release, target: Path, progress: Progress) -> None:
        with tempfile.TemporaryDirectory(prefix="meetmerge-", ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            total = release.wheel.size + release.requirements.size
            progress("download", 1)
            requirements = download(release.requirements, folder, lambda n: progress("download", 1 + 14 * n // total))
            wheel = download(release.wheel, folder,
                             lambda n: progress("download", 1 + 14 * (n + release.requirements.size) // total))
            progress("packages", 20)
            self._uv("venv", "--python", python_version(requirements), "--python-preference", "only-managed", str(target))
            python = target / "Scripts" / "python.exe"
            progress("packages", 30)
            # --require-hashes: every package must match the checksum fixed when the release was made.
            self._uv("pip", "install", "--python", str(python), "--require-hashes", "--no-deps", "-r", str(requirements))
            progress("packages", 80)
            self._uv("pip", "install", "--python", str(python), "--no-deps", str(wheel))
        progress("test", 85)
        found = self._run([str(python), "-m", "meetmerge.updates", "self-test"]).strip().splitlines()
        if not found or found[-1] != release.version:
            raise InstallError("install", f"the new version did not start correctly: {found[-1:]!r}")
        (target / READY).write_text(json.dumps({"version": release.version}), encoding="utf-8")

    def _uv(self, *args: str) -> str:
        return self._run([str(self.uv), "--no-config", "--no-progress", *args])

    def _run(self, command: list[str]) -> str:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("UV_", "PYTHON")) and k.upper() != "VIRTUAL_ENV"}
        env |= {"UV_CACHE_DIR": str(self.root / "cache"), "UV_PYTHON_INSTALL_DIR": str(self.root / "python"),
                "PYTHONIOENCODING": "utf-8"}
        try:
            done = subprocess.run(command, env=env, cwd=self.root, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=STEP_SECONDS, stdin=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as e:
            raise InstallError("install", str(e)) from e
        if done.returncode:
            log.error("update step failed (%s): %s", done.returncode, done.stderr.strip()[-2000:])
            raise InstallError("install", done.stderr.strip()[-500:] or f"exit code {done.returncode}")
        return done.stdout

    # ---- which version is in use
    def switch_to(self, version: str) -> None:
        target = self.versions / version
        if not self.is_ready(version):
            raise InstallError("install", f"version {version} is not complete")
        new, old = self.root / "current.new", self.root / "current.old"
        try:
            for link in (new, old):
                _remove_junction(link)
            _make_junction(new, target)
            moved = _is_junction(self.current)
            if moved:
                os.rename(self.current, old)
            try:
                os.rename(new, self.current)
            except OSError:
                if moved:
                    os.rename(old, self.current)
                raise
            _remove_junction(old)
        except OSError as e:
            raise InstallError("install", f"could not switch versions: {e}") from e

    def previous(self, running: str) -> str | None:
        """The newest complete version older than `running` that is still on the disk."""
        names = [d.name for d in self.versions.glob("*") if re.fullmatch(r"\d+(\.\d+){1,3}", d.name) and self.is_ready(d.name)]
        older = [n for n in names if is_newer(running, n)]
        return max(older, key=parse_version, default=None)

    def data_support(self, version: str) -> tuple[int, bool]:
        """(newest database version that `version` can open, whether it knows the recycle bin)."""
        out = self._run([str(self.versions / version / "Scripts" / "python.exe"), "-c",
                         "from meetmerge.contracts import storage as s; print(s.SCHEMA_VERSION, int(hasattr(s, 'BIN_DAYS')))"]).split()
        try:
            return int(out[-2]), out[-1] == "1"
        except (IndexError, ValueError) as e:
            raise InstallError("back", f"version {version} did not answer: {out!r}") from e

    def repair(self) -> None:
        """The PC went off in the middle of `switch_to`: put `current` back."""
        old = self.root / "current.old"
        if not _is_junction(self.current) and _is_junction(old):
            os.rename(old, self.current)

    def clean_up(self) -> list[str]:
        """Remove old versions. The one in use, the one running now and the newest older one are kept."""
        in_use = {p for p in (self.current_dir(), Path(sys.prefix).resolve()) if p is not None}
        names = [d.name for d in self.versions.glob("*") if d.is_dir() and re.fullmatch(r"\d+(\.\d+){1,3}", d.name)]
        others = sorted((n for n in names if (self.versions / n).resolve() not in in_use), key=parse_version, reverse=True)
        keep_one = next((n for n in others if self.is_ready(n)), None)
        removed = []
        for name in others:
            if name != keep_one and self._discard(self.versions / name):
                removed.append(name)
        for left in self.versions.glob(".old-*"):
            shutil.rmtree(left, ignore_errors=True)
        return removed

    def _discard(self, folder: Path) -> bool:
        """Delete a version folder as a whole or not at all: Windows refuses the rename while a program in it runs."""
        if not folder.exists():
            return True
        trash = Path(tempfile.mkdtemp(prefix=".old-", dir=self.versions))
        try:
            os.rename(folder, trash / folder.name)
        except OSError:
            trash.rmdir()
            return False
        shutil.rmtree(trash, ignore_errors=True)
        return True


def python_version(requirements: Path) -> str:
    """The Python a release needs: the line '# python: 3.12' that the release build writes on top."""
    found = re.match(r"# python: (3\.\d+)\s", requirements.read_text(encoding="utf-8"))
    if not found:
        raise InstallError("bad_release", "requirements.txt does not name a Python version")
    return found.group(1)


def find_install(prefix: str | None = None) -> Install | None:
    """The installed copy this process runs from, or None when it runs from the source code."""
    here = Path(prefix or sys.prefix).resolve()
    if here.parent.name != "versions" or not (here / READY).is_file():
        return None
    install = Install(here.parent.parent)
    return install if install.uv.is_file() else None


def stable_path(path: Path) -> Path:
    """`versions\\0.2.0\\Scripts\\x.exe` -> `current\\Scripts\\x.exe`: the address that survives an update."""
    install = find_install(str(path.parent.parent))
    if install is None:
        return path
    stable = install.current / path.parent.name / path.name
    return stable if stable.exists() else path


def _is_junction(path: Path) -> bool:
    return path.is_junction()


def _make_junction(link: Path, target: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


def _remove_junction(link: Path) -> None:
    if _is_junction(link):
        os.rmdir(link)  # removes the link, never what it points to


__all__ = ["Install", "InstallError", "find_install", "is_newer", "python_version", "stable_path"]
