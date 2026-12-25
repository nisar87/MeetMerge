"""Contracts: the types and interfaces shared by all modules.

OWNER: architect. Developers import from here and do not edit these files. If a contract is wrong or
missing something, tell the supervisor; the change is made once, here, for everybody.

    from meetmerge.contracts import types, settings, paths, recorder, engines, storage, jobs, connector
"""
from . import connector, engines, jobs, paths, recorder, settings, storage, types

__all__ = ["connector", "engines", "jobs", "paths", "recorder", "settings", "storage", "types"]
