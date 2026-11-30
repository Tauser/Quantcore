"""Transactional SQLite storage for the current version of each OHLCV candle."""

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from quantcore.domain.ohlcv import CandleKey, OHLCVCandle

_SCHEMA_VERSION = 1
_CREATE_CANDLES = """
    CREATE TABLE candles (
        venue TEXT NOT NULL,
        market TEXT NOT NULL,
        symbol TEXT NOT NULL,
        timeframe TEXT NOT NULL,
        open_time TEXT NOT NULL,
        observation TEXT NOT NULL,
        PRIMARY KEY (venue, market, symbol, timeframe, open_time)
    ) WITHOUT ROWID
"""
_BY_KEY = "venue = ? AND market = ? AND symbol = ? AND timeframe = ? AND open_time = ?"


class CandleStoreError(Exception):
    """Stored observations or database schema are incompatible."""


class CandleConflictError(CandleStoreError):
    """Two observations disagree and neither is entitled to replace the other."""


@dataclass(frozen=True)
class StoreWrite:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0


def _key_values(key: CandleKey) -> tuple[str, str, str, str, str]:
    return (
        key.venue,
        key.market,
        key.symbol,
        key.timeframe,
        key.open_time.isoformat(timespec="microseconds"),
    )


def _should_replace(old: OHLCVCandle, new: OHLCVCandle) -> bool:
    if old.is_final != new.is_final:
        return new.is_final
    if not old.is_final and old.provenance.collected_at != new.provenance.collected_at:
        return new.provenance.collected_at > old.provenance.collected_at
    if old.model_dump(exclude={"provenance"}) != new.model_dump(exclude={"provenance"}):
        raise CandleConflictError("conflicting observations for the same OHLCV candle")
    return False


class SQLiteCandleStore:
    def __init__(self, path: Path) -> None:
        self._path = path.resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.execute(_CREATE_CANDLES)
                db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            elif version != _SCHEMA_VERSION:
                raise CandleStoreError("unsupported OHLCV database schema version")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=5.0)

    def write_page(self, candles: Iterable[OHLCVCandle]) -> StoreWrite:
        inserted = updated = unchanged = 0
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for candle in candles:
                key = _key_values(candle.key)
                row = db.execute(f"SELECT observation FROM candles WHERE {_BY_KEY}", key).fetchone()
                if row is None:
                    db.execute(
                        "INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?)",
                        (*key, candle.model_dump_json()),
                    )
                    inserted += 1
                elif _should_replace(OHLCVCandle.model_validate_json(row[0]), candle):
                    db.execute(
                        f"UPDATE candles SET observation = ? WHERE {_BY_KEY}",
                        (candle.model_dump_json(), *key),
                    )
                    updated += 1
                else:
                    unchanged += 1
        return StoreWrite(inserted, updated, unchanged)

    def read_series(
        self, venue: str, market: str, symbol: str, timeframe: str
    ) -> tuple[OHLCVCandle, ...]:
        series = (
            CandleKey.normalize_identifier(venue),
            CandleKey.normalize_identifier(market),
            CandleKey.normalize_symbol(symbol),
            CandleKey.normalize_timeframe(timeframe),
        )
        with closing(self._connect()) as db:
            rows = db.execute(
                """
                SELECT observation FROM candles
                WHERE venue = ? AND market = ? AND symbol = ? AND timeframe = ?
                ORDER BY open_time
                """,
                series,
            )
            return tuple(OHLCVCandle.model_validate_json(row[0]) for row in rows)
