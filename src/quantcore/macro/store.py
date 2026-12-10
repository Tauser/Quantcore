"""Local SQLite store of vintaged macro observations and release dates (F8.1).

Macro series are small public data kept on the machine (decision of the Product Owner,
2026-12-09); the market-data rule of no storage does not extend to them. Every write is
idempotent: the same (series, period, vintage) with the same value is a no-op, and the
same key with another value is an error, because a source does not rewrite a vintage. Each
batch carries its collection time so a later reader can tell what was knowable when.
"""

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from quantcore.macro.contracts import Observation
from quantcore.storage import apply_durability, connect_read_only

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    series_id TEXT NOT NULL,
    period TEXT NOT NULL,
    realtime_start TEXT NOT NULL,
    realtime_end TEXT NOT NULL,
    value TEXT,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (series_id, period, realtime_start)
);
CREATE INDEX IF NOT EXISTS observations_by_vintage ON observations(series_id, realtime_start);
CREATE TABLE IF NOT EXISTS release_dates (
    release_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (release_id, day)
);
"""


class MacroStoreError(RuntimeError):
    """A write that would rewrite a vintage the store already holds."""


def _utc(moment: datetime) -> str:
    if moment.utcoffset() is None:
        raise ValueError("collection time must be timezone aware")
    return moment.astimezone(UTC).isoformat()


class MacroStore:
    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        self.path = path
        if read_only:
            self._db = connect_read_only(path)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None, timeout=30)
        apply_durability(self._db)
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def add(self, rows: Iterable[Observation], collected_at: datetime) -> tuple[int, int]:
        """Store observations; return (written, repeated). A rewritten vintage raises."""

        stamp = _utc(collected_at)
        written = repeated = 0
        self._db.execute("BEGIN IMMEDIATE")
        try:
            for row in rows:
                value = None if row.value is None else str(row.value)
                found = self._db.execute(
                    "SELECT value, realtime_end FROM observations "
                    "WHERE series_id = ? AND period = ? AND realtime_start = ?",
                    (row.series_id, row.period.isoformat(), row.realtime_start.isoformat()),
                ).fetchone()
                if found is None:
                    self._db.execute(
                        "INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            row.series_id,
                            row.period.isoformat(),
                            row.realtime_start.isoformat(),
                            row.realtime_end.isoformat(),
                            value,
                            stamp,
                        ),
                    )
                    written += 1
                elif found[0] != value:
                    raise MacroStoreError(
                        f"{row.series_id} {row.period} vintage {row.realtime_start} "
                        "was stored with another value"
                    )
                else:
                    if found[1] != row.realtime_end.isoformat():
                        # The same vintage later learned its end: the end only moves forward.
                        self._db.execute(
                            "UPDATE observations SET realtime_end = ? WHERE series_id = ? "
                            "AND period = ? AND realtime_start = ? AND realtime_end < ?",
                            (
                                row.realtime_end.isoformat(),
                                row.series_id,
                                row.period.isoformat(),
                                row.realtime_start.isoformat(),
                                row.realtime_end.isoformat(),
                            ),
                        )
                    repeated += 1
            self._db.execute("COMMIT")
        except BaseException:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
        return written, repeated

    def vintages(self, series_id: str, since: date | None = None) -> list[Observation]:
        """Every stored (period, vintage) of a series, ordered by period then vintage.

        ``since`` bounds the periods read, so a reader of recent values pays only for them.
        """

        query = (
            "SELECT period, value, realtime_start, realtime_end FROM observations "
            "WHERE series_id = ?"
        )
        args: list[str] = [series_id]
        if since is not None:
            query += " AND period >= ?"
            args.append(since.isoformat())
        with closing(self._db.cursor()) as cursor:
            rows = cursor.execute(query + " ORDER BY period, realtime_start", args).fetchall()
        return [
            Observation(
                series_id=series_id,
                period=date.fromisoformat(p),
                value=None if v is None else Decimal(v),
                realtime_start=date.fromisoformat(s),
                realtime_end=date.fromisoformat(e),
            )
            for p, v, s, e in rows
        ]

    def collected_at(self, series_id: str) -> datetime | None:
        row = self._db.execute(
            "SELECT MIN(collected_at) FROM observations WHERE series_id = ?", (series_id,)
        ).fetchone()
        return None if row[0] is None else datetime.fromisoformat(row[0])

    def add_release_dates(
        self, release_id: int, days: Iterable[date], collected_at: datetime
    ) -> int:
        stamp = _utc(collected_at)
        written = 0
        for day in days:
            cursor = self._db.execute(
                "INSERT OR IGNORE INTO release_dates VALUES (?, ?, ?)",
                (release_id, day.isoformat(), stamp),
            )
            written += cursor.rowcount
        return written

    def release_dates(self, release_id: int) -> list[tuple[date, datetime]]:
        """Each release date with the collection time that first listed it."""

        rows = self._db.execute(
            "SELECT day, collected_at FROM release_dates WHERE release_id = ? ORDER BY day",
            (release_id,),
        ).fetchall()
        return [(date.fromisoformat(d), datetime.fromisoformat(c)) for d, c in rows]
