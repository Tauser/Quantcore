"""SQLite ledger for trade identities, recoverable ID gaps and book generations."""

import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter

from quantcore.domain.microstructure import (
    AggregateTrade,
    BookDelta,
    BookSnapshot,
    BookState,
    Market,
    MicroInstrument,
    MicroObservation,
    Trade,
    TradeKind,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.sqlite import SQLiteCandleStore, _time_value

_STAMP = TypeAdapter(UTCTimestamp)
type _TradeKey = tuple[str, str, str, str]
type _ConflictKey = tuple[str, str, str, str, str]


def trade_id(data: Trade | AggregateTrade) -> int:
    return data.trade_id if isinstance(data, Trade) else data.aggregate_trade_id


@dataclass(frozen=True)
class BatchResult:
    inserted: int
    duplicates: int
    gaps: int
    late: int
    conflicts: int


@dataclass(frozen=True)
class TradeConflictStatus:
    effective: tuple[int, ...]
    legacy: tuple[int, ...]
    pending_at_read: tuple[int, ...]


class SQLiteMicroStore(SQLiteCandleStore):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.initialize_micro()

    def initialize_micro(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS micro_events_v1 (
                    id INTEGER PRIMARY KEY, market TEXT NOT NULL, symbol TEXT NOT NULL,
                    kind TEXT NOT NULL, event_key TEXT NOT NULL, quality TEXT NOT NULL,
                    received_at TEXT NOT NULL, committed_at TEXT, observation TEXT NOT NULL,
                    UNIQUE(market, symbol, kind, event_key, quality)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS micro_events_v1_series
                ON micro_events_v1 (market, symbol, kind, id)
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS micro_events_v1_time
                ON micro_events_v1 (market, symbol, received_at, id)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS micro_trade_progress_v1 (
                    market TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL,
                    high INTEGER NOT NULL, PRIMARY KEY(market, symbol, kind)
                ) WITHOUT ROWID
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS micro_trade_gaps_v1 (
                    market TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL,
                    first_id INTEGER NOT NULL, last_id INTEGER NOT NULL,
                    PRIMARY KEY(market, symbol, kind, first_id)
                ) WITHOUT ROWID
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS micro_trade_conflicts_v1 (
                    market TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL,
                    event_key TEXT NOT NULL, digest TEXT NOT NULL, observation TEXT NOT NULL,
                    PRIMARY KEY(market, symbol, kind, event_key, digest)
                ) WITHOUT ROWID
            """)
            # This ledger shares user_version=3 with the candle store. Existing
            # conflict rows have no post-commit receipt and must stay quarantined.
            columns = {row[1] for row in db.execute("PRAGMA table_info(micro_trade_conflicts_v1)")}
            if "legacy_quarantine" not in columns:
                db.execute("""
                    ALTER TABLE micro_trade_conflicts_v1 ADD COLUMN legacy_quarantine
                    INTEGER NOT NULL DEFAULT 1 CHECK (legacy_quarantine IN (0,1))
                """)
                db.execute(
                    "ALTER TABLE micro_trade_conflicts_v1 ADD COLUMN first_precommit_at TEXT"
                )
                db.execute("ALTER TABLE micro_trade_conflicts_v1 ADD COLUMN committed_at TEXT")

    def trade_progress(
        self,
        instrument: MicroInstrument,
        kind: TradeKind,
        *,
        after_gap: int = -1,
    ) -> tuple[int | None, tuple[int, int] | None]:
        series = (instrument.market, instrument.symbol, kind)
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            high = db.execute(
                """
                SELECT high FROM micro_trade_progress_v1
                WHERE market=? AND symbol=? AND kind=?
            """,
                series,
            ).fetchone()
            find_gap = """
                SELECT first_id, last_id FROM micro_trade_gaps_v1
                WHERE market=? AND symbol=? AND kind=? AND first_id>? ORDER BY first_id LIMIT 1
            """
            gap = db.execute(find_gap, (*series, after_gap)).fetchone()
            if gap is None and after_gap >= 0:
                gap = db.execute(find_gap, (*series, -1)).fetchone()
        return (int(high[0]) if high else None, (int(gap[0]), int(gap[1])) if gap else None)

    def write_micro(
        self, rows: Sequence[MicroObservation], *, release: Callable[[], datetime | None]
    ) -> BatchResult:
        inserted, duplicates, gaps, late, conflicts = 0, 0, 0, 0, 0
        eligible: list[tuple[int, str]] = []
        conflict_receipts: list[tuple[_ConflictKey, str]] = []
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            progress: dict[tuple[str, str, str], int] = {}
            for row in rows:
                data, provenance = row.data, row.provenance
                series = (row.instrument.market, row.instrument.symbol, data.kind)
                precommit = provenance.precommit_at
                identity = (*series, _event_key(row))
                storage_quality: str = provenance.quality
                if isinstance(data, (Trade, AggregateTrade)):
                    copies = db.execute(
                        """
                        SELECT id, quality, committed_at, observation FROM micro_events_v1
                        WHERE market=? AND symbol=? AND kind=? AND event_key=?
                    """,
                        identity,
                    ).fetchall()
                    if copies:
                        originals = [
                            MicroObservation.model_validate_json(copy[3]) for copy in copies
                        ]
                        if any(
                            not _compatible(old, row)
                            for old in originals
                            if old.provenance.quality == "qualified"
                        ):
                            duplicates += 1
                            conflicts += 1
                            receipt = _record_conflict(db, identity, row)
                            if receipt is not None:
                                conflict_receipts.append(receipt)
                            continue
                        matching = [
                            (copy, old)
                            for copy, old in zip(copies, originals, strict=True)
                            if old.provenance.quality == provenance.quality
                        ]
                        existing = next(
                            ((copy, old) for copy, old in matching if _same_trade(old, row)),
                            None,
                        )
                        if existing is not None:
                            duplicates += 1
                            copy, old = existing
                            if precommit is not None and copy[2] is None:
                                old_precommit = old.provenance.precommit_at
                                if old_precommit is not None:
                                    eligible.append(
                                        (copy[0], _time_value(max(old_precommit, precommit)))
                                    )
                            continue
                        if matching:
                            # Keep versions separately in the ledger while preserving the
                            # existing v3 allocator and pagination cursor. JSON carries
                            # the original domain quality.
                            storage_quality = _trade_variant_key(row)
                    else:
                        identifier = trade_id(data)
                        if series not in progress:
                            high = db.execute(
                                """
                                SELECT high FROM micro_trade_progress_v1
                                WHERE market=? AND symbol=? AND kind=?
                            """,
                                series,
                            ).fetchone()
                            progress[series] = int(high[0]) if high else identifier - 1
                        previous = progress[series]
                        if identifier > previous:
                            if identifier > previous + 1:
                                db.execute(
                                    "INSERT INTO micro_trade_gaps_v1 VALUES (?,?,?,?,?)",
                                    (*series, previous + 1, identifier - 1),
                                )
                                gaps += 1
                            progress[series] = identifier
                        elif identifier < previous:
                            late += 1
                            gap = db.execute(
                                """
                                SELECT first_id, last_id FROM micro_trade_gaps_v1
                                WHERE market=? AND symbol=? AND kind=? AND first_id<=?
                                ORDER BY first_id DESC LIMIT 1
                            """,
                                (*series, identifier),
                            ).fetchone()
                            if gap is not None and identifier <= gap[1]:
                                first, last = gap
                                db.execute(
                                    """
                                    DELETE FROM micro_trade_gaps_v1
                                    WHERE market=? AND symbol=? AND kind=? AND first_id=?
                                """,
                                    (*series, first),
                                )
                                db.executemany(
                                    "INSERT INTO micro_trade_gaps_v1 VALUES (?,?,?,?,?)",
                                    [
                                        (*series, a, b)
                                        for a, b in (
                                            (first, identifier - 1),
                                            (identifier + 1, last),
                                        )
                                        if a <= b
                                    ],
                                )
                cursor = db.execute(
                    """
                    INSERT INTO micro_events_v1 (
                        market, symbol, kind, event_key, quality, received_at, observation
                    ) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
                """,
                    (
                        *identity,
                        storage_quality,
                        _time_value(provenance.received_at),
                        row.model_dump_json(exclude={"provenance": {"committed_at"}}),
                    ),
                )
                if cursor.rowcount:
                    inserted += 1
                    if precommit is not None and cursor.lastrowid is not None:
                        eligible.append((cursor.lastrowid, _time_value(precommit)))
                elif not isinstance(data, (Trade, AggregateTrade)):
                    duplicates += 1
            db.executemany(
                """
                INSERT INTO micro_trade_progress_v1 VALUES (?,?,?,?)
                ON CONFLICT (market, symbol, kind) DO UPDATE SET high=excluded.high
            """,
                ((*series, high) for series, high in progress.items()),
            )
            db.commit()
            if (eligible or conflict_receipts) and (stamp := release()) is not None:
                durable = _time_value(stamp)
                db.executemany(
                    """
                    UPDATE micro_events_v1 SET committed_at=?
                    WHERE id=? AND committed_at IS NULL AND ?<=?
                """,
                    ((durable, identifier, earliest, durable) for identifier, earliest in eligible),
                )
                db.executemany(
                    """
                    UPDATE micro_trade_conflicts_v1 SET committed_at=?
                    WHERE market=? AND symbol=? AND kind=? AND event_key=? AND digest=?
                        AND legacy_quarantine=0 AND committed_at IS NULL AND ?<=?
                    """,
                    ((durable, *key, earliest, durable) for key, earliest in conflict_receipts),
                )
        return BatchResult(inserted, duplicates, gaps, late, conflicts)

    def trade_conflict_status(
        self, market: Market, symbol: str, kind: TradeKind, *, as_of: datetime
    ) -> TradeConflictStatus:
        """Expose quarantine behind the filtered reader and current ledger pendency."""
        cutoff = _time_value(as_of)
        effective, legacy, pending = set(), set(), set()
        with closing(self._connect()) as db:
            rows = db.execute(
                """
                SELECT event_key, legacy_quarantine, committed_at
                FROM micro_trade_conflicts_v1 WHERE market=? AND symbol=? AND kind=?
                """,
                (market, symbol, kind),
            )
            for identifier, unknown_legacy, receipt in rows:
                if unknown_legacy:
                    legacy.add(int(identifier))
                elif receipt is None:
                    pending.add(int(identifier))
                elif receipt <= cutoff:
                    effective.add(int(identifier))
        return TradeConflictStatus(
            tuple(sorted(effective)), tuple(sorted(legacy)), tuple(sorted(pending))
        )

    def read_micro(
        self,
        market: Market,
        symbol: str,
        *,
        kind: Literal["trade", "aggregate_trade", "book_snapshot", "book_delta", "book_state"]
        | None = None,
        as_of: datetime | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        after: int = 0,
        limit: int = 1000,
    ) -> tuple[tuple[int, MicroObservation], ...]:
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError("invalid microstructure page bounds")
        filters = ["market=?", "symbol=?", "id>?"]
        params: list[object] = [market, symbol, after]
        for expression, value in (
            ("kind=?", kind),
            ("committed_at<=?", _time_value(as_of) if as_of else None),
            ("received_at>=?", _time_value(start) if start else None),
            ("received_at<?", _time_value(end) if end else None),
        ):
            if value is not None:
                filters.append(expression)
                params.append(value)
        if as_of is not None:
            filters.append("""
                NOT EXISTS (
                    SELECT 1 FROM micro_trade_conflicts_v1 AS c
                    WHERE c.market=micro_events_v1.market AND c.symbol=micro_events_v1.symbol
                        AND c.kind=micro_events_v1.kind AND c.event_key=micro_events_v1.event_key
                        AND (c.legacy_quarantine=1 OR c.committed_at<=?)
                )
            """)
            params.append(_time_value(as_of))
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id, observation, committed_at FROM micro_events_v1 WHERE "
                + " AND ".join(filters)
                + " ORDER BY id LIMIT ?",
                (*params, limit),
            ).fetchall()
        observations = []
        for identifier, payload, stamp in rows:
            row = MicroObservation.model_validate_json(payload)
            if stamp is not None:
                row = row.model_copy(
                    update={
                        "provenance": row.provenance.model_copy(
                            update={"committed_at": _STAMP.validate_python(stamp)}
                        )
                    }
                )
            observations.append((identifier, row))
        return tuple(observations)

    def current_book(
        self, market: Market, symbol: str, now: datetime, max_age: timedelta
    ) -> BookState | None:
        now = _STAMP.validate_python(now)
        if max_age <= timedelta(0):
            raise ValueError("book maximum age must be positive")
        with closing(self._connect()) as db:
            result = db.execute(
                """
                SELECT observation, committed_at FROM micro_events_v1
                WHERE market=? AND symbol=? AND kind='book_state' ORDER BY id DESC LIMIT 1
            """,
                (market, symbol),
            ).fetchone()
        if result is None:
            return None
        observation = MicroObservation.model_validate_json(result[0])
        state = observation.data
        if not isinstance(state, BookState):
            raise ValueError("inconsistent stored book state")
        if state.state != "synchronized":
            return state
        committed = _STAMP.validate_python(result[1]) if result[1] is not None else None
        if (
            committed is None
            or not now - max_age <= observation.provenance.received_at <= committed <= now
        ):
            return BookState(
                generation=state.generation,
                state="invalid",
                update_id=state.update_id,
                reason="stale_or_unqualified",
            )
        return state


def _record_conflict(
    db: sqlite3.Connection, identity: _TradeKey, row: MicroObservation
) -> tuple[_ConflictKey, str] | None:
    precommit = row.provenance.precommit_at
    earliest = _time_value(precommit) if precommit is not None else None
    existing = db.execute(
        """
        SELECT digest, observation, legacy_quarantine, first_precommit_at, committed_at
        FROM micro_trade_conflicts_v1 WHERE market=? AND symbol=? AND kind=? AND event_key=?
        """,
        identity,
    )
    for digest, observation, legacy, first, committed in existing:
        old = MicroObservation.model_validate_json(observation)
        # Compare domain values: a retry can use a different transport, clock
        # or Decimal scale without changing the reported trade.
        if _same_trade(old, row):
            if legacy or committed is not None or earliest is None:
                return None
            if first is not None:
                return (*identity, digest), max(first, earliest)
    key: _ConflictKey = (*identity, _trade_variant_key(row))
    db.execute(
        """
        INSERT INTO micro_trade_conflicts_v1
            (market, symbol, kind, event_key, digest, observation, legacy_quarantine,
             first_precommit_at)
        VALUES (?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (*key, row.model_dump_json(exclude={"provenance": {"committed_at"}}), earliest),
    )
    return (key, earliest) if earliest is not None else None


def _trade_variant_key(row: MicroObservation) -> str:
    content = repr((row.instrument.model_dump(), row.provenance.event_at, row.data.model_dump()))
    return f"{row.provenance.quality}:{sha256(content.encode()).hexdigest()}"


def _same_trade(old: MicroObservation, new: MicroObservation) -> bool:
    return (
        old.instrument == new.instrument
        and old.provenance.event_at == new.provenance.event_at
        and old.data == new.data
    )


def _event_key(row: MicroObservation) -> str:
    data = row.data
    if isinstance(data, (Trade, AggregateTrade)):
        return str(trade_id(data))
    if isinstance(data, BookSnapshot):
        return f"{data.generation}:{data.update_id}"
    if isinstance(data, BookDelta):
        return f"{data.generation}:{data.last_update_id}"
    return f"{data.generation}:{data.state}:{data.update_id}"


def _compatible(old: MicroObservation, new: MicroObservation) -> bool:
    left = old.data.model_dump()
    right = new.data.model_dump()
    return (
        old.instrument == new.instrument
        and old.provenance.event_at == new.provenance.event_at
        and all(left[key] is None or right[key] is None or left[key] == right[key] for key in left)
    )
