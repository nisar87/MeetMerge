"""Engine registry (TR-2). Adding an engine = one module plus one line in `_FACTORIES`. OWNER: B."""
from __future__ import annotations

import json
import os
from typing import Callable

from ..contracts.engines import TranscriptionEngine
from ..contracts.paths import AppPaths
from ..contracts.settings import ENGINE_LOCAL, ENGINE_REMOTE, Settings
from ..storage import settings_store as _settings_store

ENV_FAKE_ENGINES = "MEETMERGE_FAKE_ENGINES"  # tests only: a JSON file that describes fake engines for a worker process


def _local(settings: Settings, paths: AppPaths) -> TranscriptionEngine:
    from .local_engine import LocalEngine

    return LocalEngine(settings, paths)


def _remote(settings: Settings, paths: AppPaths) -> TranscriptionEngine:
    from .remote_engine import RemoteJobEngine

    return RemoteJobEngine(settings, paths)


_FACTORIES: dict[str, Callable[[Settings, AppPaths], TranscriptionEngine]] = {
    ENGINE_LOCAL: _local,
    ENGINE_REMOTE: _remote,
}
_settings_store.KNOWN_ENGINES.update(_FACTORIES)

# Test doubles installed by transcription.testing.use_fake_engines (this process only).
_OVERRIDES: dict[str, TranscriptionEngine] = {}


class UnknownEngine(KeyError):
    pass


def engine_ids() -> tuple[str, ...]:
    return tuple(_FACTORIES)


def is_overridden(engine_id: str) -> bool:
    return engine_id in _OVERRIDES


def get_engine(engine_id: str, settings: Settings, paths: AppPaths) -> TranscriptionEngine:
    if engine_id in _OVERRIDES:
        return _OVERRIDES[engine_id]
    spec_file = os.environ.get(ENV_FAKE_ENGINES)
    if spec_file:  # a worker process started by a test
        try:
            with open(spec_file, "r", encoding="utf-8") as f:
                spec = json.load(f)
        except (OSError, ValueError):
            spec = {}
        if engine_id in spec:
            from .testing import FakeEngine

            return FakeEngine.from_spec_file(spec_file, engine_id)
    factory = _FACTORIES.get(engine_id)
    if factory is None:
        raise UnknownEngine(engine_id)
    return factory(settings, paths)
