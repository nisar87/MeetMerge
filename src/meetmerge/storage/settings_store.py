"""TomlSettingsStore: settings.toml in the data folder (CFG-1). OWNER: B.

- load(): missing file or keys give defaults. A file that is not valid TOML is RENAMED (never deleted) to
  settings.broken-<time>.toml, defaults are returned and `last_load_problem()` explains it. A single value
  of the wrong type is ignored (default used) and reported the same way, the file is left alone.
- save(): validates, then writes atomically. Keys this version does not know, and the user's comments,
  are kept (tomlkit).
"""
from __future__ import annotations

import copy
import dataclasses
import logging
import os
import threading
import time
import types
import typing
from pathlib import Path
from typing import Any, Callable

import tomlkit
from tomlkit.exceptions import TOMLKitError

from ..contracts.paths import AppPaths
from ..contracts.settings import (
    ENGINE_LOCAL,
    ENGINE_REMOTE,
    GPU_JOB_PRESET_CANCEL,
    GPU_JOB_PRESET_CANCEL_V1,
    REMOTE_REQUIRED_PLACEHOLDERS,
    SETTINGS_VERSION,
    DiarizationSettings,
    Settings,
)

log = logging.getLogger(__name__)

# Engines a setting may name. transcription/registry.py adds the ids it knows when it is imported.
KNOWN_ENGINES: set[str] = {ENGINE_LOCAL, ENGINE_REMOTE}

_HEADER = (
    "# MeetMerge settings. Change them in the app (Settings), or edit this file while the app is closed.\n"
    "# A missing key means: use the default. Secrets are never stored here.\n\n"
)


class SettingsError(ValueError):
    """Raised by save() for invalid values. `problems` is a list of (key, message); str() is readable text."""

    def __init__(self, problems: list[tuple[str, str]]) -> None:
        self.problems = list(problems)
        self.key = problems[0][0] if problems else ""
        super().__init__("; ".join(f"{k}: {m}" for k, m in problems))


# ------------------------------------------------------------------ dataclass <-> plain dict


def settings_to_dict(settings: Settings) -> dict[str, Any]:
    return dataclasses.asdict(settings)


def _coerce(value: Any, tp: Any, key: str, problems: list[str]) -> Any:
    """Return `value` as type `tp`, or raise ValueError."""
    origin = typing.get_origin(tp)
    if origin in (list, tuple):
        (inner,) = typing.get_args(tp)[:1] or (Any,)
        if not isinstance(value, (list, tuple)):
            raise ValueError("must be a list")
        return [_coerce(v, inner, key, problems) for v in value]
    if origin in (typing.Union, types.UnionType):
        for arg in typing.get_args(tp):
            if arg is type(None):
                continue
            return _coerce(value, arg, key, problems)
    if tp is bool:
        if isinstance(value, bool):
            return bool(value)
        raise ValueError("must be true or false")
    if tp is int:
        if isinstance(value, bool) or not isinstance(value, int):
            if isinstance(value, float) and value == int(value):
                return int(value)
            raise ValueError("must be a whole number")
        return int(value)
    if tp is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("must be a number")
        return float(value)
    if tp is str:
        if not isinstance(value, str):
            raise ValueError("must be text")
        return str(value)
    return value


def _fill(obj: Any, data: Any, prefix: str, problems: list[str]) -> None:
    hints = typing.get_type_hints(type(obj))
    for f in dataclasses.fields(obj):
        if not isinstance(data, dict) or f.name not in data:
            continue
        key = f"{prefix}{f.name}"
        current = getattr(obj, f.name)
        raw = data[f.name]
        if dataclasses.is_dataclass(current):
            if isinstance(raw, dict):
                _fill(current, raw, key + ".", problems)
            else:
                problems.append(f"{key}: must be a table; the defaults are used")
            continue
        try:
            setattr(obj, f.name, _coerce(raw, hints[f.name], key, problems))
        except ValueError as e:
            problems.append(f"{key}: {e}; the default is used")


def settings_from_dict(data: dict[str, Any], problems: list[str] | None = None) -> Settings:
    """Build Settings from a plain dict (TOML document or JSON). Unknown keys are ignored, wrong types reported."""
    s = Settings()
    _fill(s, data, "", problems if problems is not None else [])
    return s


def _upgrade(s: Settings) -> None:
    """Bring settings saved by an older version up to date. A file holds every key, so an old default stands in it like a
    choice: only a value that is still exactly the old default is replaced. The file itself changes at the next save."""
    if s.version < 2 and s.diarization.cluster_threshold == 0.5:
        s.diarization.cluster_threshold = DiarizationSettings().cluster_threshold
    if s.version < 2 and s.engine.remote.cancel_command == GPU_JOB_PRESET_CANCEL_V1:
        s.engine.remote.cancel_command = GPU_JOB_PRESET_CANCEL
    s.version = max(s.version, SETTINGS_VERSION)


# ------------------------------------------------------------------ validation


def validate_settings(s: Settings) -> list[tuple[str, str]]:
    """All problems of a Settings object as (key, message). Empty list = valid."""
    p: list[tuple[str, str]] = []

    def rng(key: str, value: float, lo: float, hi: float) -> None:
        if not (lo <= value <= hi):
            p.append((key, f"must be between {lo:g} and {hi:g} (is {value:g})"))

    def one_of(key: str, value: Any, allowed: tuple) -> None:
        if value not in allowed:
            p.append((key, f"must be one of {', '.join(map(str, allowed))} (is {value!r})"))

    if not s.general.user_name.strip():
        p.append(("general.user_name", "cannot be empty"))
    one_of("general.theme", s.general.theme, ("light", "dark", "system"))
    one_of("recording.sample_rate", s.recording.sample_rate, (16000, 24000, 48000))
    rng("recording.align_tolerance_ms", s.recording.align_tolerance_ms, 10, 1000)
    rng("recording.flush_seconds", s.recording.flush_seconds, 0.1, 5.0)
    rng("recording.silence_warn_seconds", s.recording.silence_warn_seconds, 10, 600)
    rng("recording.silence_threshold_db", s.recording.silence_threshold_db, -120.0, 0.0)
    rng("recording.max_hours", s.recording.max_hours, 0.1, 48.0)
    rng("storage.retention_days", s.storage.retention_days, 0, 36500)
    if s.storage.backup_folder and not Path(s.storage.backup_folder).is_absolute():
        p.append(("storage.backup_folder", "must be a full path, or empty"))
    rng("storage.disk_warn_gb", s.storage.disk_warn_gb, 0.0, 10000.0)
    rng("storage.disk_stop_mb", s.storage.disk_stop_mb, 50, 1_000_000)

    t = s.transcription
    if t.default_engine not in KNOWN_ENGINES:
        p.append(("transcription.default_engine", f"unknown engine {t.default_engine!r}; known: {', '.join(sorted(KNOWN_ENGINES))}"))
    unknown = [e for e in t.fallback_order if e not in KNOWN_ENGINES]
    if unknown:
        p.append(("transcription.fallback_order", f"unknown engine {unknown[0]!r}"))
    rng("transcription.max_attempts", t.max_attempts, 1, 10)
    rng("transcription.retry_minutes", t.retry_minutes, 1, 240)
    one_of("transcription.after_retries", t.after_retries, ("fallback", "wait"))
    if not t.language.strip():
        p.append(("transcription.language", "cannot be empty; use 'auto' or a language code such as 'en'"))
    rng("transcription.max_speakers", t.max_speakers, 0, 50)

    loc = s.engine.local
    if not loc.model.strip():
        p.append(("engine.local.model", "cannot be empty"))
    one_of("engine.local.device", loc.device, ("auto", "cpu", "cuda"))
    one_of("engine.local.compute_type", loc.compute_type, ("auto", "int8", "int8_float16", "float16", "float32"))
    rng("engine.local.cpu_threads", loc.cpu_threads, 0, 256)
    rng("engine.local.beam_size", loc.beam_size, 1, 20)

    rem = s.engine.remote
    missing = [ph for ph in REMOTE_REQUIRED_PLACEHOLDERS if ph not in rem.command]
    if missing:
        p.append(("engine.remote.command", "must contain " + ", ".join(missing)))
    for key, flag in (("engine.remote.input_flag", rem.input_flag), ("engine.remote.pip_flag", rem.pip_flag)):
        if not flag.strip() or " " in flag.strip():
            p.append((key, "must be one word such as --in"))
    if any((not pk.strip()) or (" " in pk.strip()) for pk in rem.pip_packages):
        p.append(("engine.remote.pip_packages", "each package is one word without spaces"))
    if not rem.gpu.strip() or " " in rem.gpu.strip():
        p.append(("engine.remote.gpu", "must be one word such as L4"))
    rng("engine.remote.max_minutes", rem.max_minutes, 5, 600)
    rng("engine.remote.part_minutes", rem.part_minutes, 0, 600)
    if not rem.model.strip():
        p.append(("engine.remote.model", "cannot be empty"))
    one_of("engine.remote.compute_type", rem.compute_type, ("auto", "int8", "int8_float16", "float16", "float32"))
    rng("engine.remote.extra_wait_minutes", rem.extra_wait_minutes, 0, 1440)

    d = s.diarization
    for key, url in (("diarization.segmentation_url", d.segmentation_url), ("diarization.embedding_url", d.embedding_url)):
        if not url.startswith("https://"):
            p.append((key, "must be an https:// address"))
    rng("diarization.cluster_threshold", d.cluster_threshold, 0.05, 1.5)
    rng("diarization.min_duration_on", d.min_duration_on, 0.0, 10.0)
    rng("diarization.min_duration_off", d.min_duration_off, 0.0, 10.0)
    rng("diarization.threads", d.threads, 0, 256)

    rng("mcp.http.port", s.mcp.http.port, 1024, 65535)
    rng("mcp.transcript_page_chars", s.mcp.transcript_page_chars, 1000, 2_000_000)
    one_of("summary.provider", s.summary.provider, ("anthropic", "openai", "openai_compatible"))
    rng("copy_ai.large_chars", s.copy_ai.large_chars, 1000, 100_000_000)
    return p


def normalize_settings(s: Settings) -> None:
    """Fixes that are not errors: the default engine is always first in the fallback order, no duplicates."""
    order: list[str] = [s.transcription.default_engine]
    for e in s.transcription.fallback_order:
        if e not in order:
            order.append(e)
    s.transcription.fallback_order = order


# ------------------------------------------------------------------ the store


def _update_table(table: Any, values: dict[str, Any]) -> None:
    """Write `values` into a tomlkit table. Unchanged keys are not touched, so their comments and layout stay."""
    for key, value in values.items():
        if isinstance(value, dict):
            sub = table.get(key)
            if not isinstance(sub, dict):
                sub = tomlkit.table()
                table[key] = sub
            _update_table(table[key], value)
            continue
        if key in table:
            old = table[key]
            try:
                same = old.unwrap() == value and type(old.unwrap()) is type(value)
            except AttributeError:
                same = old == value and type(old) is type(value)
            if same:
                continue
        table[key] = value


class TomlSettingsStore:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._problem: str | None = None
        self._subscribers: list[Callable[[Settings], None]] = []
        self._cache_key: tuple[int, int] | None = None
        self._cache: Settings | None = None

    @property
    def path(self) -> Path:
        return self._path

    def last_load_problem(self) -> str | None:
        return self._problem

    def _stat_key(self) -> tuple[int, int] | None:
        try:
            st = self._path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def load(self) -> Settings:
        with self._lock:
            key = self._stat_key()
            if key is None:
                self._cache_key, self._cache = None, None
                # keep a problem from an earlier broken file visible until a save succeeds
                return Settings()
            if self._cache is not None and key == self._cache_key:
                return copy.deepcopy(self._cache)
            try:
                text = self._path.read_text(encoding="utf-8-sig")
                doc = tomlkit.parse(text)
                data = doc.unwrap()
            except (TOMLKitError, UnicodeDecodeError, OSError) as e:
                return self._handle_broken(e)
            problems: list[str] = []
            s = settings_from_dict(data, problems)
            if "version" not in data:
                s.version = 1
            _upgrade(s)
            invalid = validate_settings(s)
            if invalid:
                # A value outside its range: use the default for that one key, keep the rest.
                defaults = Settings()
                for bad_key, msg in invalid:
                    problems.append(f"{bad_key}: {msg}; the default is used")
                    _reset_key(s, defaults, bad_key)
            normalize_settings(s)
            self._problem = (
                f"Some values in {self._path.name} could not be used: " + "; ".join(problems) if problems else None
            )
            if problems:
                log.warning("settings: %d value(s) ignored", len(problems))
            self._cache_key, self._cache = key, copy.deepcopy(s)
            return s

    def _handle_broken(self, error: Exception) -> Settings:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = self._path.with_name(f"settings.broken-{stamp}.toml")
        n = 1
        while target.exists():
            n += 1
            target = self._path.with_name(f"settings.broken-{stamp}-{n}.toml")
        short = " ".join(str(error).split())[:200]
        try:
            os.replace(self._path, target)
            self._problem = (
                f"The settings file could not be read ({short}). It was kept as {target.name} and the default "
                "settings are used. Open Settings to set things up again, or repair that file and rename it back to "
                f"{self._path.name} while the app is closed."
            )
        except OSError as e:
            self._problem = (
                f"The settings file could not be read ({short}) and could not be set aside ({e}). The default settings "
                "are used and nothing will be saved over the file until it is repaired or removed."
            )
        log.error("settings file is broken: %s", short)
        self._cache_key, self._cache = None, None
        return Settings()

    def save(self, settings: Settings) -> None:
        with self._lock:
            normalize_settings(settings)
            problems = validate_settings(settings)
            if problems:
                raise SettingsError(problems)
            doc = None
            if self._path.exists():
                try:
                    doc = tomlkit.parse(self._path.read_text(encoding="utf-8-sig"))
                except (TOMLKitError, UnicodeDecodeError):
                    # Never write over a file we cannot read: set it aside first.
                    self._handle_broken(ValueError("not valid TOML"))
                    if self._path.exists():
                        raise SettingsError([("settings.toml", self._problem or "the file is broken and could not be set aside")])
                    doc = None
            new_file = doc is None
            if doc is None:
                doc = tomlkit.parse(_HEADER)
            _update_table(doc, settings_to_dict(settings))
            text = tomlkit.dumps(doc)
            tomlkit.parse(text)  # what we write must be readable
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
            try:
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self._path)
            except OSError as e:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise SettingsError([("settings.toml", f"could not be written: {e}")]) from e
            if new_file or self._problem:
                self._problem = None
            self._cache_key, self._cache = self._stat_key(), copy.deepcopy(settings)
            subscribers = list(self._subscribers)
        snapshot = copy.deepcopy(settings)
        for cb in subscribers:
            try:
                cb(copy.deepcopy(snapshot))
            except Exception:  # a listener must not break saving
                log.exception("settings subscriber failed")

    def subscribe(self, callback: Callable[[Settings], None]) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)

        return unsubscribe


def _reset_key(s: Settings, defaults: Settings, dotted: str) -> None:
    obj, dobj = s, defaults
    parts = dotted.split(".")
    for part in parts[:-1]:
        if not hasattr(obj, part):
            return
        obj, dobj = getattr(obj, part), getattr(dobj, part)
    if hasattr(obj, parts[-1]):
        setattr(obj, parts[-1], copy.deepcopy(getattr(dobj, parts[-1])))


def open_settings_store(paths: AppPaths) -> TomlSettingsStore:
    return TomlSettingsStore(paths.settings_file)
