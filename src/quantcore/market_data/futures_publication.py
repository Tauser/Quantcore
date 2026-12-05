"""Observe new USD-M rows after their insertion transaction is visible."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from quantcore.domain.futures import FuturesObservation, Liquidation
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.futures_sqlite import _TABLES, SQLiteFuturesStore, _identity
from quantcore.market_data.futures_witness import _STAMP, _digest
from quantcore.market_data.sqlite import _time_value

_MAX_SEQUENCE = 2**63 - 1
_KEY = ("symbol", "series", "event_key", "fingerprint", "source", "temporal_status")
_TRIGGERS = {
    f"futures_publication_insert_{partition}_v1": table for partition, table in enumerate(_TABLES)
}
_SCHEMA = {
    "futures_publication_lineage_v1": ("table", "futures_publication_lineage_v1"),
    "futures_publication_entries_v1": ("table", "futures_publication_entries_v1"),
    **{name: ("trigger", table) for name, table in _TRIGGERS.items()},
}
type _Sequence = Annotated[int, Field(ge=1, le=_MAX_SEQUENCE)]
type _Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type _SourceId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
type _IndexedEntry = tuple[int, int, str, str, str, str, str, str, str, str | None, str | None]


class FuturesPublicationIntegrityError(ValueError):
    """The publication ledger, market data or receipt failed verification."""


def _installed(db: sqlite3.Connection, *, allow_fresh: bool = False) -> bool:
    rows: list[tuple[str, str, str]] = db.execute("""
        SELECT name, type, tbl_name FROM sqlite_schema
        WHERE name GLOB 'futures_publication_*'
        """).fetchall()
    if not rows and allow_fresh:
        return False
    if {name: (kind, table) for name, kind, table in rows} != _SCHEMA:
        raise FuturesPublicationIntegrityError("publication ledger schema is incomplete or invalid")
    return True


class _Contract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        revalidate_instances="always",
        hide_input_in_errors=True,
    )


class FuturesPublicationEntry(_Contract):
    sequence: _Sequence
    observation: FuturesObservation

    @model_validator(mode="after")
    def unmodified_observation(self) -> Self:
        if self.observation.committed_at is not None:
            raise ValueError("publication entries cannot carry a legacy commit timestamp")
        return self


class FuturesPublicationReceipt(_Contract):
    """Portable research evidence for an explicit page of newly committed rows."""

    version: Literal[1] = 1
    eligibility: Literal["research_only"] = "research_only"
    source_id: _SourceId
    observed_at: UTCTimestamp
    entries: Annotated[tuple[FuturesPublicationEntry, ...], Field(min_length=1)]
    sha256: _Sha256

    @model_validator(mode="after")
    def consistent(self) -> Self:
        sequences = range(self.entries[0].sequence, self.entries[0].sequence + len(self.entries))
        if any(entry.sequence != seq for entry, seq in zip(self.entries, sequences, strict=True)):
            raise ValueError("publication receipt entries must have consecutive sequences")
        if self.sha256 != _digest(self.model_dump(mode="json", exclude={"sha256"})):
            raise ValueError("publication receipt digest does not match its contents")
        return self


class ConditionalFuturesPublicationBound(_Contract):
    """Caller-declared UTC upper bound for observing a specific receipt's entries.

    The declaration carries no authentication or claim about data completeness.
    """

    version: Literal[1] = 1
    eligibility: Literal["research_only"] = "research_only"
    receipt_sha256: _Sha256
    utc_latest: UTCTimestamp


def _entry(indexed: _IndexedEntry) -> FuturesPublicationEntry:
    sequence, partition, *key, recorded, raw, available = indexed
    if raw != recorded:
        raise FuturesPublicationIntegrityError("publication row differs from the market row")
    try:
        observation = FuturesObservation.model_validate_json(recorded)
        entry = FuturesPublicationEntry(sequence=sequence, observation=observation)
    except ValidationError as exc:
        raise FuturesPublicationIntegrityError("invalid stored publication observation") from exc
    series, event, fingerprint = _identity(observation)
    source = f"{observation.transport}:{observation.resource}"
    available_at = observation.available_at
    if (
        key
        != [
            observation.instrument.symbol,
            series,
            event,
            fingerprint,
            source,
            observation.temporal_status,
        ]
        or partition != int(isinstance(observation.data, Liquidation))
        or available != (_time_value(available_at) if available_at is not None else None)
    ):
        raise FuturesPublicationIntegrityError("publication index differs from the market row")
    return entry


def _read_entries(
    db: sqlite3.Connection, *, after_sequence: int, limit: int
) -> tuple[FuturesPublicationEntry, ...]:
    fields = ", ".join(f"entries.{name}" for name in _KEY)
    joins = []
    for partition, table in enumerate(_TABLES):
        match = " AND ".join(f"market{partition}.{name} = entries.{name}" for name in _KEY)
        joins.append(
            f"LEFT JOIN {table} AS market{partition} ON entries.partition = {partition} AND {match}"
        )
    rows: list[_IndexedEntry] = db.execute(
        f"""
        SELECT entries.sequence, entries.partition, {fields}, entries.observation,
               coalesce(market0.observation, market1.observation),
               coalesce(market0.available_at, market1.available_at)
        FROM (
            SELECT * FROM futures_publication_entries_v1
            WHERE sequence > ? ORDER BY sequence LIMIT ?
        ) AS entries
        {" ".join(joins)}
        ORDER BY entries.sequence
        """,
        (after_sequence, limit),
    ).fetchall()
    entries = tuple(_entry(row) for row in rows)
    if entries and entries[0].sequence != after_sequence + 1:
        raise FuturesPublicationIntegrityError("publication ledger has a sequence gap")
    return entries


class SQLiteFuturesPublicationStore:
    """Opt in to atomic insertion tracking and separate-connection observation.

    Existing rows are excluded. The ledger describes local insertion order, and
    a database copy retains its lineage. The legacy release certificate plays
    no role in these receipts.
    """

    def __init__(self, source: SQLiteFuturesStore) -> None:
        self._source = source
        with closing(self._source._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if _installed(db, allow_fresh=True):
                self._source_id(db)
                return
            db.execute("""
                CREATE TABLE futures_publication_lineage_v1 (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    source_id TEXT NOT NULL CHECK (length(source_id) = 32)
                )
                """)
            db.execute("""
                CREATE TABLE futures_publication_entries_v1 (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    partition INTEGER NOT NULL CHECK (partition IN (0, 1)),
                    symbol TEXT NOT NULL, series TEXT NOT NULL, event_key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, source TEXT NOT NULL, temporal_status TEXT NOT NULL,
                    observation TEXT NOT NULL,
                    UNIQUE (partition, symbol, series, event_key, fingerprint, source,
                            temporal_status)
                )
                """)
            db.execute("INSERT INTO futures_publication_lineage_v1 VALUES (1, ?)", (uuid4().hex,))
            fields = ", ".join((*_KEY, "observation"))
            values = ", ".join(f"new.{field}" for field in (*_KEY, "observation"))
            for partition, (name, table) in enumerate(_TRIGGERS.items()):
                db.execute(f"""
                    CREATE TRIGGER {name}
                    AFTER INSERT ON {table}
                    BEGIN
                        INSERT INTO futures_publication_entries_v1 (partition, {fields})
                        VALUES ({partition}, {values});
                    END
                    """)

    @staticmethod
    def _source_id(db: sqlite3.Connection) -> str:
        row = db.execute(
            "SELECT source_id FROM futures_publication_lineage_v1 WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise FuturesPublicationIntegrityError("publication ledger lineage is missing")
        source_id: str = row[0]
        return source_id

    def observe(
        self,
        *,
        after_sequence: int = 0,
        limit: int = 1000,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> FuturesPublicationReceipt | None:
        """Read one committed page, then sample the local clock within that snapshot."""
        if type(after_sequence) is not int or not 0 <= after_sequence <= _MAX_SEQUENCE:
            raise ValueError("after_sequence must be a nonnegative SQLite integer")
        if type(limit) is not int or not 1 <= limit <= _MAX_SEQUENCE:
            raise ValueError("limit must be a positive SQLite integer")
        with closing(self._source._connect()) as db, db:
            db.execute("BEGIN")
            _installed(db)
            source_id = self._source_id(db)
            entries = _read_entries(db, after_sequence=after_sequence, limit=limit)
            if not entries:
                return None
            observed = _time_value(now())
        payload = {
            "version": 1,
            "eligibility": "research_only",
            "source_id": source_id,
            "observed_at": _STAMP.dump_python(_STAMP.validate_python(observed), mode="json"),
            "entries": [entry.model_dump(mode="json") for entry in entries],
        }
        return FuturesPublicationReceipt.model_validate_json(
            json.dumps(payload | {"sha256": _digest(payload)})
        )

    def replay(self, receipt: FuturesPublicationReceipt) -> FuturesPublicationReceipt:
        """Verify an explicit receipt against the same lineage and exact rows."""
        receipt = FuturesPublicationReceipt.model_validate(receipt.model_dump())
        with closing(self._source._connect()) as db, db:
            db.execute("BEGIN")
            _installed(db)
            if receipt.source_id != self._source_id(db):
                raise FuturesPublicationIntegrityError("receipt belongs to a different lineage")
            entries = _read_entries(
                db, after_sequence=receipt.entries[0].sequence - 1, limit=len(receipt.entries)
            )
        stored_payload = tuple(entry.model_dump(mode="json") for entry in entries)
        supplied_payload = tuple(entry.model_dump(mode="json") for entry in receipt.entries)
        if stored_payload != supplied_payload:
            raise FuturesPublicationIntegrityError("receipt differs from the publication ledger")
        return receipt

    def conditional_at(
        self,
        receipt: FuturesPublicationReceipt,
        bound: ConditionalFuturesPublicationBound,
        *,
        as_of: datetime,
    ) -> FuturesPublicationReceipt:
        """Replay observed entries conditional on a declared upper bound at or before a cut."""
        receipt = self.replay(receipt)
        bound = ConditionalFuturesPublicationBound.model_validate(bound.model_dump())
        cutoff = _STAMP.validate_python(as_of)
        if bound.receipt_sha256 != receipt.sha256 or bound.utc_latest > cutoff:
            raise ValueError("declared publication bound does not apply at this UTC cut")
        return receipt
