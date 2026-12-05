"""Versioned derivatives tables on the existing SQLite v3 container."""

from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from json import dumps
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter

from quantcore.domain.futures import (
    FundingRate,
    FuturesCandle,
    FuturesObservation,
    Liquidation,
    LongShortRatio,
    OpenInterest,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.sqlite import CandleStoreError, SQLiteCandleStore, _time_value

_TABLES = ("futures_series_v1", "futures_liquidations_v1")
_STAMP = TypeAdapter(UTCTimestamp)
type FuturesReadPurpose = Literal["research", "confirmatory"]


class FuturesUTCVisibilityError(ValueError):
    """The requested USD-M view has no proof of historical UTC visibility."""

    def __init__(self) -> None:
        super().__init__("historical UTC visibility has not been proven for USD-M data")


def _require_research(purpose: FuturesReadPurpose) -> None:
    if purpose == "research":
        return
    if purpose == "confirmatory":
        raise FuturesUTCVisibilityError()
    raise ValueError("unsupported USD-M read purpose")


def _exact_key(value: object) -> object:
    # Decimal.normalize() rounds according to the active context.
    if isinstance(value, Decimal):
        sign, digits, exponent = value.as_tuple()
        if not isinstance(exponent, int):
            raise ValueError("expected a finite decimal")
        if not value:
            return "0"
        end = len(digits)
        while digits[end - 1] == 0:
            end -= 1
        return f"{sign}:{''.join(map(str, digits[:end]))}:{exponent + len(digits) - end}"
    if isinstance(value, datetime):
        return _time_value(value)
    return value


def _identity(row: FuturesObservation) -> tuple[str, str, str]:
    data = row.data
    kind: str = data.kind
    series = kind
    event = row.event_at
    if isinstance(data, FuturesCandle):
        series = f"{kind}:{data.interval}:{'final' if data.final else 'partial'}"
        event = data.open_at if data.final else row.published_at
    elif isinstance(data, OpenInterest):
        series = f"{kind}:{data.period or 'snapshot'}"
    elif isinstance(data, FundingRate):
        series = f"{kind}:{data.state}:{data.rate_type or 'unspecified'}"
    elif isinstance(data, LongShortRatio):
        series = f"{kind}:{data.population}:{data.period}"
    key = _time_value(event) if event is not None else ""
    values = {
        name: _exact_key(value)
        for name, value in data.model_dump(exclude={"schema_version", "statistics"}).items()
    }
    fingerprint = sha256(
        dumps(
            {
                "instrument": row.instrument.model_dump(),
                "data": values,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    if isinstance(data, FuturesCandle) and data.statistics is not None:
        stats = {name: _exact_key(value) for name, value in data.statistics.model_dump().items()}
        fingerprint += "." + sha256(dumps(stats, sort_keys=True).encode()).hexdigest()
    return series, key, fingerprint


class SQLiteFuturesStore(SQLiteCandleStore):
    """Persist immutable observations and expose conflict-filtered research reads."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS futures_schema (
                    version INTEGER PRIMARY KEY CHECK (version > 0)
                )
                """)
            versions = db.execute("SELECT version FROM futures_schema").fetchall()
            if versions == []:
                for table in _TABLES:
                    db.execute(f"""
                        CREATE TABLE {table} (
                            symbol TEXT NOT NULL, series TEXT NOT NULL, event_key TEXT NOT NULL,
                            fingerprint TEXT NOT NULL, source TEXT NOT NULL,
                            temporal_status TEXT NOT NULL, available_at TEXT,
                            observation TEXT NOT NULL,
                            PRIMARY KEY (
                                symbol, series, event_key, fingerprint, source, temporal_status
                            )
                        ) WITHOUT ROWID
                        """)
                    db.execute(f"""
                        CREATE INDEX {table}_available
                        ON {table} (symbol, available_at) WHERE available_at IS NOT NULL
                        """)
                db.execute("INSERT INTO futures_schema VALUES (1)")
            elif (
                versions != [(1,)]
                or db.execute("""
                SELECT count(*) FROM sqlite_schema WHERE type = 'table'
                AND name IN ('futures_series_v1', 'futures_liquidations_v1')
                """).fetchone()[0]
                != 2
            ):
                raise CandleStoreError("unsupported derivatives database schema")
            for table in _TABLES:
                columns = db.execute(f"PRAGMA table_info({table})").fetchall()
                if not any(column[1] == "committed_at" for column in columns):
                    db.execute(f"ALTER TABLE {table} ADD COLUMN committed_at TEXT")
                    db.execute(f"""
                        CREATE INDEX {table}_committed ON {table} (symbol, committed_at)
                        WHERE committed_at IS NOT NULL
                    """)

    def write_futures(
        self,
        observations: Iterable[FuturesObservation],
        *,
        release: Callable[[], datetime | None] = lambda: datetime.now(UTC),
    ) -> int:
        inserted = 0
        eligible: dict[str, list[tuple[str, ...]]] = {table: [] for table in _TABLES}
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for row in observations:
                table = _TABLES[isinstance(row.data, Liquidation)]
                series, key, fingerprint = _identity(row)
                source = f"{row.transport}:{row.resource}"
                identity = (
                    row.instrument.symbol,
                    series,
                    key,
                    fingerprint,
                    source,
                    row.temporal_status,
                )
                precommit = _time_value(row.available_at) if row.available_at is not None else None
                if precommit is not None:
                    eligible[table].append((*identity, precommit))
                inserted += db.execute(
                    f"""
                    INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        *identity,
                        precommit,
                        row.model_dump_json(exclude={"committed_at"}),
                    ),
                ).rowcount
            db.commit()
            if any(eligible.values()) and (stamp := release()) is not None:
                durable = _time_value(stamp)
                db.execute("BEGIN IMMEDIATE")
                for table, identities in eligible.items():
                    db.executemany(
                        f"""
                        UPDATE {table} SET committed_at = ? WHERE committed_at IS NULL
                            AND symbol = ? AND series = ? AND event_key = ? AND fingerprint = ?
                            AND source = ? AND temporal_status = ?
                            AND available_at <= ? AND ? <= ?
                        """,
                        (
                            (durable, *identity[:-1], durable, identity[-1], durable)
                            for identity in identities
                        ),
                    )
        return inserted

    def latest_futures_final(self, symbol: str, interval: str) -> datetime | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT max(event_key) FROM futures_series_v1 WHERE symbol = ? AND series = ?",
                (symbol, f"ohlcv:{interval}:final"),
            ).fetchone()
        return _STAMP.validate_python(row[0]) if row[0] is not None else None

    def audit_series_as_of(
        self, symbol: str, series: str, as_of: datetime
    ) -> tuple[FuturesObservation, ...]:
        """Return research variants filtered by the stored legacy certificate timestamp."""
        cutoff = _time_value(as_of)
        if not symbol or not series:
            raise ValueError("symbol and series are required")
        with closing(self._connect()) as db:
            table = "futures_liquidations_v1" if series == "liquidation" else "futures_series_v1"
            rows = db.execute(
                f"SELECT observation, committed_at FROM {table} "
                "WHERE symbol=? AND series=? AND committed_at<=? "
                "ORDER BY event_key, committed_at, fingerprint, source",
                (symbol, series, cutoff),
            ).fetchall()
        return tuple(
            FuturesObservation.model_validate_json(raw).model_copy(
                update={"committed_at": _STAMP.validate_python(stamp)}
            )
            for raw, stamp in rows
        )

    def confirmable_as_of(
        self, symbol: str, as_of: datetime, *, limit: int = 1000
    ) -> tuple[FuturesObservation, ...]:
        """Reject confirmatory reads until historical UTC visibility can be verified."""
        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        _time_value(as_of)
        raise FuturesUTCVisibilityError()

    def research_as_of(
        self, symbol: str, as_of: datetime, *, limit: int = 1000
    ) -> tuple[FuturesObservation, ...]:
        """Replay stored certificates and resolve conflicts for research only."""
        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        cutoff = _time_value(as_of)
        with closing(self._connect()) as db, db:
            rows = db.execute(
                """
                WITH eligible AS (
                    SELECT *, row_number() OVER (
                        PARTITION BY series, event_key, substr(fingerprint, 1, 64)
                        ORDER BY length(fingerprint) DESC, committed_at, source
                    ) AS replay_rank
                    FROM futures_series_v1
                    WHERE symbol = ? AND committed_at <= ? AND series <> 'instrument'
                ), conflicts AS (
                    SELECT series, event_key FROM eligible
                    GROUP BY series, event_key
                    HAVING count(DISTINCT substr(fingerprint, 1, 64)) > 1
                        OR count(DISTINCT CASE WHEN length(fingerprint) > 64
                            THEN fingerprint END) > 1
                )
                SELECT observation, committed_at, series, event_key, fingerprint
                FROM eligible
                WHERE replay_rank = 1 AND NOT EXISTS (
                    SELECT 1 FROM conflicts
                    WHERE conflicts.series = eligible.series
                        AND conflicts.event_key = eligible.event_key
                )
                UNION ALL
                SELECT observation, committed_at, series, event_key, fingerprint
                FROM futures_liquidations_v1
                WHERE symbol = ? AND committed_at <= ?
                ORDER BY committed_at, series, event_key, fingerprint LIMIT ?
                """,
                (symbol, cutoff, symbol, cutoff, limit),
            ).fetchall()
        return tuple(
            FuturesObservation.model_validate_json(raw).model_copy(
                update={"committed_at": _STAMP.validate_python(stamp)}
            )
            for raw, stamp, *_ in rows
        )
