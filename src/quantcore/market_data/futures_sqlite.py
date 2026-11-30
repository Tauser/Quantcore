"""Versioned derivatives tables on the existing SQLite v3 container."""

from collections.abc import Iterable
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from json import dumps
from pathlib import Path

from quantcore.domain.futures import (
    FundingRate,
    FuturesCandle,
    FuturesObservation,
    Liquidation,
    LongShortRatio,
    OpenInterest,
)
from quantcore.market_data.sqlite import CandleStoreError, SQLiteCandleStore, _time_value

_TABLES = ("futures_series_v1", "futures_liquidations_v1")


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
    values = {name: _exact_key(value) for name, value in data.model_dump().items()}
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
    return series, key, fingerprint


class SQLiteFuturesStore(SQLiteCandleStore):
    """Persist immutable observations and expose causal, conflict-filtered reads."""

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

    def write_futures(self, observations: Iterable[FuturesObservation]) -> int:
        inserted = 0
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for row in observations:
                table = _TABLES[isinstance(row.data, Liquidation)]
                series, key, fingerprint = _identity(row)
                source = f"{row.transport}:{row.resource}"
                inserted += db.execute(
                    f"""
                    INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        row.instrument.symbol,
                        series,
                        key,
                        fingerprint,
                        source,
                        row.temporal_status,
                        _time_value(row.available_at) if row.available_at is not None else None,
                        row.model_dump_json(),
                    ),
                ).rowcount
        return inserted

    def confirmable_as_of(
        self, symbol: str, as_of: datetime, *, limit: int = 1000
    ) -> tuple[FuturesObservation, ...]:
        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        cutoff = _time_value(as_of)
        with closing(self._connect()) as db, db:
            rows = db.execute(
                """
                WITH eligible AS (
                    SELECT *, row_number() OVER (
                        PARTITION BY series, event_key, fingerprint
                        ORDER BY available_at, source
                    ) AS replay_rank
                    FROM futures_series_v1
                    WHERE symbol = ? AND available_at <= ? AND series <> 'instrument'
                ), conflicts AS (
                    SELECT series, event_key FROM eligible
                    GROUP BY series, event_key HAVING count(DISTINCT fingerprint) > 1
                )
                SELECT observation, available_at, series, event_key, fingerprint
                FROM eligible
                WHERE replay_rank = 1 AND NOT EXISTS (
                    SELECT 1 FROM conflicts
                    WHERE conflicts.series = eligible.series
                        AND conflicts.event_key = eligible.event_key
                )
                UNION ALL
                SELECT observation, available_at, series, event_key, fingerprint
                FROM futures_liquidations_v1
                WHERE symbol = ? AND available_at <= ?
                ORDER BY available_at, series, event_key, fingerprint LIMIT ?
                """,
                (symbol, cutoff, symbol, cutoff, limit),
            ).fetchall()
        return tuple(FuturesObservation.model_validate_json(row[0]) for row in rows)
