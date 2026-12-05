"""Selective, immutable SQLite storage for completed feature snapshots."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.feature_engine import FeatureSnapshot

MAX_PAGE_SIZE = 1000


class FeatureSnapshotConflictError(ValueError):
    """The existing snapshot identity refers to different content."""


@dataclass(frozen=True, slots=True)
class FeatureSnapshotPage:
    snapshots: tuple[FeatureSnapshot, ...]
    next_cursor: str | None


class SQLiteFeatureStore:
    """Store explicitly selected snapshots and resume reads by insertion order."""

    def __init__(self, path: Path) -> None:
        self._path = path.resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS feature_snapshots_v1 (
                    sequence INTEGER PRIMARY KEY,
                    identity TEXT NOT NULL UNIQUE,
                    series TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
                """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS feature_snapshots_v1_series_sequence
                ON feature_snapshots_v1 (series, sequence)
                """)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=5.0, autocommit=False)

    def save(self, snapshot: FeatureSnapshot) -> bool:
        """Persist a snapshot atomically. Return False on an equivalent retry."""
        payload = snapshot.model_dump_json()
        with closing(self._connect()) as db, db:
            result = db.execute(
                "INSERT INTO feature_snapshots_v1 (identity, series, payload) VALUES (?, ?, ?) "
                "ON CONFLICT (identity) DO NOTHING",
                (snapshot.identity, snapshot.series.model_dump_json(), payload),
            )
            if result.rowcount == 1:
                return True
            (existing,) = db.execute(
                "SELECT payload FROM feature_snapshots_v1 WHERE identity = ?",
                (snapshot.identity,),
            ).fetchone()
            if existing != payload and FeatureSnapshot.model_validate_json(existing) != snapshot:
                raise FeatureSnapshotConflictError("snapshot identity has divergent content")
            return False

    def get(self, identity: str) -> FeatureSnapshot | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT payload FROM feature_snapshots_v1 WHERE identity = ?", (identity,)
            ).fetchone()
        return FeatureSnapshot.model_validate_json(row[0]) if row is not None else None

    def page(
        self, series: SeriesId, *, limit: int = 100, after: str | None = None
    ) -> FeatureSnapshotPage:
        """Read a bounded page scoped to a full series identity and durable cursor."""
        if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be an integer between 1 and {MAX_PAGE_SIZE}")
        key = series.model_dump_json()
        with closing(self._connect()) as db:
            start = 0
            if after is not None:
                row = db.execute(
                    "SELECT sequence FROM feature_snapshots_v1 WHERE identity = ? AND series = ?",
                    (after, key),
                ).fetchone()
                if row is None:
                    raise ValueError("cursor does not identify a snapshot in this series")
                start = row[0]
            rows = db.execute(
                "SELECT identity, payload FROM feature_snapshots_v1 "
                "WHERE series = ? AND sequence > ? ORDER BY sequence LIMIT ?",
                (key, start, limit + 1),
            ).fetchall()
        snapshots = tuple(
            FeatureSnapshot.model_validate_json(payload) for _, payload in rows[:limit]
        )
        return FeatureSnapshotPage(snapshots, rows[limit - 1][0] if len(rows) > limit else None)
