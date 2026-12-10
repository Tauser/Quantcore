"""SQLite durability settings shared by every store (ADR 0004).

WAL is used only on SQLite releases that carry the WAL-reset fix (3.51.3+, 3.50.7+,
3.44.6+); on any other runtime a database uses the rollback journal with ``synchronous =
EXTRA``. The choice depends on the running library, so a store opened on a corrected
runtime upgrades itself and one on an affected runtime never turns WAL on.
"""

import sqlite3
from contextlib import suppress
from pathlib import Path


def wal_safe(version: tuple[int, int, int] | None = None) -> bool:
    info = version or sqlite3.sqlite_version_info
    return (
        info >= (3, 51, 3)
        or (info[:2] == (3, 50) and info[2] >= 7)
        or (info[:2] == (3, 44) and info[2] >= 6)
    )


def journal_settings() -> tuple[str, str]:
    """(journal mode, synchronous level) this runtime may use."""

    return ("wal", "FULL") if wal_safe() else ("delete", "EXTRA")


def apply_durability(db: sqlite3.Connection) -> str:
    """Set journal mode and synchronous on a connection; return the mode in effect."""

    mode, synchronous = journal_settings()
    effective = str(db.execute("PRAGMA journal_mode").fetchone()[0])
    if effective != mode and effective != "memory":
        # Changing mode needs the database to itself and ignores the busy timeout: a
        # concurrent user keeps the old mode for now and a later open switches it.
        with suppress(sqlite3.OperationalError):
            effective = str(db.execute(f"PRAGMA journal_mode = {mode}").fetchone()[0])
    db.execute(f"PRAGMA synchronous = {synchronous}")
    return effective


def connect_read_only(path: Path) -> sqlite3.Connection:
    """A connection that cannot write: no schema, no journal-mode change."""

    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None, timeout=30
    )
