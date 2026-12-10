"""Local SQLite store of news items with versions and corrections (F8.3).

Items are keyed by source and canonical URL; a changed body is a new version that
supersedes the previous one, never an overwrite. Reads are point-in-time: a version is
visible only from its ``available_at``, so a correction collected later cannot rewrite what
was known earlier. The store keeps excerpts only, capped by each source's reproduction limit.
"""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from quantcore.news.contracts import Item, SourceSpec
from quantcore.news.dedup import is_correction
from quantcore.storage import apply_durability, connect_read_only

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    item_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    available_at TEXT NOT NULL,
    correction INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (item_id, version)
);
CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    status TEXT NOT NULL,
    reasons TEXT NOT NULL,
    checked_at TEXT NOT NULL
);
"""
type Outcome = Literal["new", "duplicate", "version", "correction"]


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


class NewsStore:
    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        if read_only:
            self._db = connect_read_only(path)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None, timeout=30)
        apply_durability(self._db)
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def set_source(self, spec: SourceSpec, status: str, reasons: list[str], at: datetime) -> None:
        self._db.execute(
            "INSERT INTO sources VALUES (?, ?, ?, ?, ?) ON CONFLICT(source_id) DO UPDATE SET "
            "body = excluded.body, status = excluded.status, reasons = excluded.reasons, "
            "checked_at = excluded.checked_at",
            (spec.source_id, spec.model_dump_json(), status, "; ".join(reasons), _iso(at)),
        )

    def source_status(self, source_id: str) -> tuple[str, str] | None:
        row = self._db.execute(
            "SELECT status, reasons FROM sources WHERE source_id = ?", (source_id,)
        ).fetchone()
        return None if row is None else (row[0], row[1])

    def add(self, item: Item) -> Outcome:
        """Store an item; the same content is a no-op, changed content a new version."""

        row = self._db.execute(
            "SELECT version, body FROM items WHERE item_id = ? ORDER BY version DESC LIMIT 1",
            (item.item_id,),
        ).fetchone()
        if row is None:
            self._insert(item, False)
            return "new"
        latest = Item.model_validate_json(row[1])
        if latest.content_hash == item.content_hash:
            return "duplicate"
        correction = is_correction(latest, item)
        update = {"version": latest.version + 1, "supersedes": latest.content_hash}
        self._insert(item.model_copy(update=update), correction)
        return "correction" if correction else "version"

    def _insert(self, item: Item, correction: bool) -> None:
        self._db.execute(
            "INSERT INTO items VALUES (?, ?, ?, ?, ?)",
            (
                item.item_id,
                item.version,
                _iso(item.available_at),
                int(correction),
                item.model_dump_json(),
            ),
        )

    def as_of(self, cutoff: datetime) -> list[Item]:
        """Latest version of every item that was available at ``cutoff`` (never later)."""

        rows = self._db.execute(
            "SELECT body FROM items i WHERE available_at <= ? AND version = "
            "(SELECT MAX(version) FROM items WHERE item_id = i.item_id AND available_at <= ?) "
            "ORDER BY available_at, item_id",
            (_iso(cutoff), _iso(cutoff)),
        ).fetchall()
        return [Item.model_validate_json(r[0]) for r in rows]

    def history(self, item_id: str) -> list[tuple[Item, bool]]:
        rows = self._db.execute(
            "SELECT body, correction FROM items WHERE item_id = ? ORDER BY version", (item_id,)
        ).fetchall()
        return [(Item.model_validate_json(b), bool(c)) for b, c in rows]
