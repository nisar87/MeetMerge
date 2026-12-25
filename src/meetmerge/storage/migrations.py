"""Schema creation and upgrades (PRAGMA user_version). OWNER: B.

Version 1 is created from `contracts/schema.sql`. Later versions add numbered steps to `MIGRATIONS`.
Everything runs inside one BEGIN IMMEDIATE transaction, so two processes that open a new data folder
at the same moment cannot both create the tables.
"""
from __future__ import annotations

import sqlite3
from typing import Callable

from ..contracts.storage import SCHEMA_VERSION, StorageError, schema_sql

# MIGRATIONS[n] upgrades a database from user_version n to n + 1. Version 1 has no steps.
MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {}


def split_statements(sql: str) -> list[str]:
    """Split a DDL script into single statements (triggers contain ';' so a plain split is wrong)."""
    out: list[str] = []
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            text = "\n".join(ln for ln in buf.splitlines() if not ln.strip().startswith("--")).strip()
            if text:
                out.append(buf.strip())
            buf = ""
    rest = "\n".join(ln for ln in buf.splitlines() if not ln.strip().startswith("--")).strip()
    if rest:
        out.append(rest)
    return out


def user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the schema on an empty database, or upgrade an older one. `conn` is in autocommit mode."""
    v = user_version(conn)
    if v == SCHEMA_VERSION:
        return
    if v > SCHEMA_VERSION:
        raise StorageError(
            f"The database was made by a newer version of the app (schema {v}, this app knows {SCHEMA_VERSION})."
        )
    conn.execute("BEGIN IMMEDIATE")
    try:
        v = user_version(conn)  # another process may have done the work while we waited for the lock
        if v == 0:
            has_tables = conn.execute("SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = 'meetings'").fetchone()[0]
            if has_tables:
                raise StorageError("The database has tables but no schema version; it was not made by this app.")
            for stmt in split_statements(schema_sql()):
                conn.execute(stmt)
            v = user_version(conn)
        while v < SCHEMA_VERSION:
            step = MIGRATIONS.get(v)
            if step is None:
                raise StorageError(f"No upgrade step from schema version {v}.")
            step(conn)
            v += 1
            conn.execute(f"PRAGMA user_version = {v}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
