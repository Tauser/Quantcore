"""Durable, hash-chained journal and atomic checkpoint of a paper account (F7.1).

The store keeps the *account's* own history: decisions, orders, fills, ledger entries,
funding, halts. It never keeps market data: a processed candle is recorded by its
identity and content hash only. One call to ``commit`` writes the events of one unit of
work and the checkpoint that follows them in a single SQLite transaction, so a crash at
any point leaves either the state before the unit or the state after it. A unit that was
not committed is reprocessed from the same input; one that was committed is recognised
by its event ids and skipped, which is what makes redelivery safe.

Event ids are idempotency keys: the same id with the same payload is a no-op, the same id
with other content is an error. Events are chained by hash, so an edited or removed event
is found by ``verify_chain``.
"""

import hashlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

GENESIS = "0" * 64
SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    at TEXT NOT NULL,
    payload TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    event_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoint (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    event_seq INTEGER NOT NULL,
    state TEXT NOT NULL,
    state_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class StoreError(RuntimeError):
    """The journal was asked to break its own rules, or it is corrupt."""


class SimulatedCrash(BaseException):  # noqa: N818 - models a process death, not an error
    """Raised by a fault hook to stop a unit of work at a named point (tests only)."""


@dataclass(frozen=True, slots=True)
class NewEvent:
    event_id: str
    kind: str
    at: datetime
    payload: dict[str, object]


@dataclass(frozen=True, slots=True)
class StoredEvent:
    seq: int
    event_id: str
    kind: str
    at: str
    payload: dict[str, object]
    event_hash: str


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _event_hash(previous: str, event_id: str, kind: str, at: str, payload_hash: str) -> str:
    return _sha(f"{previous}|{event_id}|{kind}|{at}|{payload_hash}")


class PaperStore:
    """SQLite file with an append-only journal and a single atomic checkpoint."""

    def __init__(self, path: Path, fault: Callable[[str], None] | None = None) -> None:
        self.path = path
        self._fault = fault or (lambda _point: None)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None, timeout=30)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    # ------------------------------------------------------------------- queries

    def meta(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def checkpoint(self) -> tuple[int, str] | None:
        row = self._db.execute(
            "SELECT event_seq, state, state_hash FROM checkpoint WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        if _sha(row[1]) != row[2]:
            raise StoreError("the checkpoint does not match its hash")
        return int(row[0]), str(row[1])

    def events(self, kind: str | None = None) -> tuple[StoredEvent, ...]:
        query = "SELECT seq, event_id, kind, at, payload, event_hash FROM events"
        args: tuple[str, ...] = ()
        if kind is not None:
            query += " WHERE kind = ?"
            args = (kind,)
        rows = self._db.execute(query + " ORDER BY seq", args).fetchall()
        return tuple(StoredEvent(int(r[0]), r[1], r[2], r[3], json.loads(r[4]), r[5]) for r in rows)

    def count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM events").fetchone()[0])

    def tip(self) -> str:
        row = self._db.execute("SELECT event_hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return GENESIS if row is None else str(row[0])

    def verify_chain(self) -> int:
        """Recompute every hash; return the number of events or raise on any difference."""

        previous = GENESIS
        count = 0
        for row in self._db.execute(
            "SELECT seq, event_id, kind, at, payload, payload_hash, previous_hash, event_hash "
            "FROM events ORDER BY seq"
        ):
            seq, event_id, kind, at, payload, payload_hash, linked, stored = row
            if _sha(payload) != payload_hash:
                raise StoreError(f"event {event_id}: payload differs from its hash")
            if (
                linked != previous
                or _event_hash(previous, event_id, kind, at, payload_hash) != stored
            ):
                raise StoreError(f"event {event_id}: the chain is broken")
            previous = stored
            count += 1
        return count

    # ------------------------------------------------------------------- writing

    def set_meta(self, key: str, value: str) -> None:
        with closing(self._db.cursor()) as cursor:
            cursor.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def commit(self, events: Sequence[NewEvent], state: str | None) -> tuple[int, int]:
        """Write one unit atomically; return (events written, events skipped as repeats).

        Fault points, in order: ``begin``, ``after_events``, ``before_commit`` and
        ``after_commit``. A crash before the last one leaves nothing of the unit.
        """

        self._fault("begin")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            previous = self.tip()
            written = skipped = 0
            for event in events:
                at = event.at.isoformat()
                body = canonical(event.payload)
                payload_hash = _sha(body)
                row = self._db.execute(
                    "SELECT payload_hash FROM events WHERE event_id = ?", (event.event_id,)
                ).fetchone()
                if row is not None:
                    if row[0] != payload_hash:
                        raise StoreError(f"event {event.event_id} exists with other content")
                    skipped += 1
                    continue
                digest = _event_hash(previous, event.event_id, event.kind, at, payload_hash)
                self._db.execute(
                    "INSERT INTO events(event_id, kind, at, payload, payload_hash, "
                    "previous_hash, event_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (event.event_id, event.kind, at, body, payload_hash, previous, digest),
                )
                previous = digest
                written += 1
            self._fault("after_events")
            if state is not None:
                seq = int(
                    self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
                )
                self._db.execute(
                    "INSERT INTO checkpoint(id, event_seq, state, state_hash) VALUES (1, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET event_seq = excluded.event_seq, "
                    "state = excluded.state, state_hash = excluded.state_hash",
                    (seq, state, _sha(state)),
                )
            self._fault("before_commit")
            self._db.execute("COMMIT")
        except BaseException:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
        self._fault("after_commit")
        return written, skipped
