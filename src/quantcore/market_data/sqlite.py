"""Transactional SQLite storage for the current version of each OHLCV candle."""

import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from quantcore.domain.ohlcv import (
    CandleKey,
    CandleObservation,
    CandleSeries,
    OHLCVCandle,
    OHLCVCandleV2,
    OHLCVCandleV3,
    TimedCandle,
    UTCTimestamp,
)

_SCHEMA_VERSION = 3
_OBSERVATION: TypeAdapter[CandleObservation] = TypeAdapter(
    Annotated[CandleObservation, Field(discriminator="schema_version")]  # type: ignore[arg-type]
)
_TIMESTAMP: TypeAdapter[datetime] = TypeAdapter(UTCTimestamp)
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
_BY_SERIES = "venue = ? AND market = ? AND symbol = ? AND timeframe = ?"
_BY_KEY = f"{_BY_SERIES} AND open_time = ?"
LATEST_FINAL_SQL = (
    f"SELECT open_time FROM candles INDEXED BY candles_latest_final WHERE {_BY_SERIES} "
    "AND json_extract(observation, '$.is_final') = 1 ORDER BY open_time DESC LIMIT 1"
)
type Series = CandleSeries
type Disposition = Literal["inserted", "updated", "duplicate", "late", "regression", "conflict"]
type CandleEvidence = tuple[CandleObservation, datetime | None, str]


class CandleStoreError(Exception):
    """Stored observations or database schema are incompatible."""


class CandleConflictError(CandleStoreError):
    """Two observations disagree and neither is entitled to replace the other."""


@dataclass(frozen=True)
class StoreWrite:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0


@dataclass(frozen=True)
class ObservationWrite:
    disposition: Disposition
    conflict: bool = False
    became_final: bool = False


@dataclass(frozen=True)
class SeriesStorage:
    latest_final_open: datetime | None
    checkpoint: datetime | None
    pending_gap_ranges: int
    conflict_records: int


@dataclass(frozen=True, slots=True)
class StoredRevision:
    """One stored revision of a candle and its post-commit evidence, if any.

    ``status`` follows ``candle_evidence``: ``qualified`` revisions carry the durable
    commit time, the only knowledge time a point-in-time replay may treat as observed.
    ``order`` counts revisions of the same candle in storage order (archive first).
    """

    observation: CandleObservation
    committed_at: datetime | None
    status: str
    archived: bool
    order: int


@dataclass(frozen=True, slots=True)
class StoredConflict:
    """A conflicting delivery for one candle.

    ``detected_at`` is the availability the conflicting delivery declares, which can be
    old (late delivery, reimport). ``recorded_at`` is the local wall time the store
    wrote the conflict, the only instant a replay may treat as when it became known;
    conflicts written before that stamp existed have none.
    """

    open_time: datetime
    detected_at: datetime
    disposition: str
    digest: str
    recorded_at: datetime | None = None


def _time_value(value: datetime) -> str:
    return _TIMESTAMP.validate_python(value).isoformat(timespec="microseconds")


def _key_values(key: CandleKey) -> tuple[str, str, str, str, str]:
    return (
        key.venue,
        key.market,
        key.symbol,
        key.timeframe,
        _time_value(key.open_time),
    )


def _values(candle: CandleObservation) -> tuple[object, ...]:
    return candle.open, candle.high, candle.low, candle.close, candle.volume


def _should_replace(old: OHLCVCandle, new: OHLCVCandle) -> bool:
    if old.is_final != new.is_final:
        return new.is_final
    if not old.is_final and old.provenance.collected_at != new.provenance.collected_at:
        return new.provenance.collected_at > old.provenance.collected_at
    if old.model_dump(exclude={"provenance"}) != new.model_dump(exclude={"provenance"}):
        raise CandleConflictError("conflicting observations for the same OHLCV candle")
    return False


def _reconcile(
    old: CandleObservation, new: CandleObservation, watermark: str | None
) -> ObservationWrite:
    old_ws = old.provenance.transport == "websocket"
    new_ws = new.provenance.transport == "websocket"
    event = _event_value(new)
    same = _values(old) == _values(new) and (
        old.statistics is None or new.statistics is None or old.statistics == new.statistics
    )
    enrichment = same and old.statistics is None and new.statistics is not None
    if event is not None and watermark is not None:
        if event < watermark:
            return ObservationWrite("late", old.is_final and new.is_final and not same)
        if event == watermark:
            if old_ws and same and old.is_final == new.is_final:
                return ObservationWrite("updated" if enrichment else "duplicate")
            if not old_ws and old.is_final and not new.is_final:
                return ObservationWrite("regression")
            return ObservationWrite("conflict", True)
    if old.is_final and not new.is_final:
        return ObservationWrite("regression")
    if old.is_final and new.is_final:
        if enrichment:
            return ObservationWrite("updated")
        if new_ws and not old_ws:
            return ObservationWrite("updated", not same)
        return ObservationWrite("duplicate" if same else "conflict", not same)
    if old_ws and not new_ws and isinstance(new, OHLCVCandle):
        return ObservationWrite("late")
    if new.is_final or new_ws:
        return ObservationWrite("updated", became_final=new.is_final)
    if old_ws or new.provenance.collected_at < old.provenance.collected_at:
        return ObservationWrite("late")
    if new.provenance.collected_at == old.provenance.collected_at:
        return ObservationWrite("duplicate" if same else "conflict", not same)
    return ObservationWrite("updated")


def _event_value(candle: CandleObservation) -> str | None:
    if isinstance(candle, (OHLCVCandleV2, OHLCVCandleV3)) and candle.event_at is not None:
        return _time_value(candle.event_at)
    return None


def _conflict_digest(old: CandleObservation, new: CandleObservation, outcome: str) -> str:
    digest = sha256(outcome.encode())
    for candle in (old, new):
        digest.update(candle.provenance.transport.encode())
        digest.update(
            candle.model_dump_json(
                exclude={"provenance", "available_at", "schema_version"}
            ).encode()
        )
    return digest.hexdigest()


def _candle_evidence(raw: str, stamp: str | None) -> CandleEvidence:
    row = _OBSERVATION.validate_json(raw)
    release = _TIMESTAMP.validate_python(stamp) if stamp else None
    precommit = row.available_at if isinstance(row, (OHLCVCandleV2, OHLCVCandleV3)) else None
    event = row.event_at if isinstance(row, (OHLCVCandleV2, OHLCVCandleV3)) else None
    collected = row.provenance.collected_at
    if release is not None:
        status = "qualified"
    elif not row.is_final:
        status = "provisional"
    elif precommit is not None and (
        precommit < max(row.end_time, collected) or (event is not None and event > collected)
    ):
        status = "inconsistent_order"
    else:
        status = "clock_unqualified"
    return row, release, status


class SQLiteCandleStore:
    def __init__(self, path: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._path = path.resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        version_info = sqlite3.sqlite_version_info
        wal_safe = (
            version_info >= (3, 51, 3)
            or version_info[:2] == (3, 50)
            and version_info[2] >= 7
            or version_info[:2] == (3, 44)
            and version_info[2] >= 6
        )
        journal_mode = "wal" if wal_safe else "delete"
        self._synchronous = "FULL" if wal_safe else "EXTRA"
        with closing(self._connect()) as db:
            if db.execute(f"PRAGMA journal_mode = {journal_mode}").fetchone()[0] != journal_mode:
                raise CandleStoreError("required SQLite journal mode is unavailable")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.execute(_CREATE_CANDLES)
            if version in (0, 1):
                db.execute("ALTER TABLE candles ADD COLUMN ws_event_at TEXT")
                db.execute("""
                    CREATE TABLE stream_checkpoints (
                        venue TEXT NOT NULL, market TEXT NOT NULL, symbol TEXT NOT NULL,
                        timeframe TEXT NOT NULL, next_open TEXT NOT NULL,
                        PRIMARY KEY (venue, market, symbol, timeframe)
                    ) WITHOUT ROWID
                    """)
                db.execute("""
                    CREATE TABLE candle_conflicts (
                        digest TEXT PRIMARY KEY, detected_at TEXT NOT NULL,
                        previous TEXT NOT NULL, incoming TEXT NOT NULL,
                        disposition TEXT NOT NULL
                    ) WITHOUT ROWID
                    """)
                db.execute("""
                    CREATE TABLE stream_gaps (
                        venue TEXT NOT NULL, market TEXT NOT NULL, symbol TEXT NOT NULL,
                        timeframe TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
                        checked_at TEXT NOT NULL,
                        PRIMARY KEY (venue, market, symbol, timeframe, start)
                    ) WITHOUT ROWID
                    """)
                db.execute("""
                    CREATE INDEX stream_gaps_due
                    ON stream_gaps (venue, market, symbol, timeframe, checked_at, start)
                    """)
            if (
                version not in (0, 1, 2, _SCHEMA_VERSION)
                or db.execute(
                    "SELECT count(*) FROM sqlite_schema WHERE type = 'table' "
                    "AND name IN ('candles', 'candle_conflicts', "
                    "'stream_checkpoints', 'stream_gaps')"
                ).fetchone()[0]
                != 4
            ):
                raise CandleStoreError("unsupported OHLCV database schema version")
            if version < _SCHEMA_VERSION:
                db.execute("""
                    CREATE INDEX candles_latest_final
                    ON candles (venue, market, symbol, timeframe, open_time)
                    WHERE json_extract(observation, '$.is_final') = 1
                    """)
                db.execute("""
                    CREATE INDEX candle_conflicts_series ON candle_conflicts (
                        json_extract(incoming, '$.key.venue'),
                        json_extract(incoming, '$.key.market'),
                        json_extract(incoming, '$.key.symbol'),
                        json_extract(incoming, '$.key.timeframe')
                    )
                    """)
                db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            db.execute("""
                CREATE TABLE IF NOT EXISTS candle_commit_evidence (
                    venue TEXT NOT NULL, market TEXT NOT NULL, symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL, open_time TEXT NOT NULL,
                    committed_at TEXT NOT NULL,
                    PRIMARY KEY(venue, market, symbol, timeframe, open_time)
                ) WITHOUT ROWID
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS candle_conflict_writes_v1 (
                    digest TEXT PRIMARY KEY, recorded_at TEXT NOT NULL
                ) WITHOUT ROWID
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS candle_final_revisions_v1 (
                    id INTEGER PRIMARY KEY, venue TEXT NOT NULL, market TEXT NOT NULL,
                    symbol TEXT NOT NULL, timeframe TEXT NOT NULL, open_time TEXT NOT NULL,
                    committed_at TEXT, observation TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS candle_final_revisions_series
                ON candle_final_revisions_v1 (venue, market, symbol, timeframe, id)
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=5.0)
        try:
            db.execute(f"PRAGMA synchronous = {self._synchronous}")
        except sqlite3.Error:
            db.close()
            raise
        return db

    def storage_bytes(self) -> int:
        total = 0
        for path in (self._path, self._path.with_name(self._path.name + "-wal")):
            try:
                total += path.stat().st_size
            except FileNotFoundError:
                continue
        return total

    def series_storage(self, series: Iterable[Series]) -> dict[Series, SeriesStorage]:
        status: dict[Series, SeriesStorage] = {}
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            for key in series:
                final, checkpoint, gaps, conflicts = db.execute(
                    f"""
                    SELECT
                        ({LATEST_FINAL_SQL}),
                        (SELECT next_open FROM stream_checkpoints WHERE {_BY_SERIES}),
                        (SELECT count(*) FROM stream_gaps WHERE {_BY_SERIES}),
                        (SELECT count(*) FROM candle_conflicts WHERE
                            json_extract(incoming, '$.key.venue') = ? AND
                            json_extract(incoming, '$.key.market') = ? AND
                            json_extract(incoming, '$.key.symbol') = ? AND
                            json_extract(incoming, '$.key.timeframe') = ?)
                    """,
                    (*key, *key, *key, *key),
                ).fetchone()
                status[key] = SeriesStorage(
                    _TIMESTAMP.validate_python(final) if final else None,
                    _TIMESTAMP.validate_python(checkpoint) if checkpoint else None,
                    gaps,
                    conflicts,
                )
        return status

    def write_page(self, candles: Iterable[OHLCVCandle | OHLCVCandleV3]) -> StoreWrite:
        outcomes = self._write(candles, legacy=True)
        inserted = sum(outcome.disposition == "inserted" for outcome in outcomes)
        updated = sum(outcome.disposition == "updated" for outcome in outcomes)
        return StoreWrite(inserted, updated, len(outcomes) - inserted - updated)

    def write_observations(self, candles: Iterable[TimedCandle]) -> tuple[ObservationWrite, ...]:
        return self._write(candles, legacy=False)

    def _write(
        self, candles: Iterable[CandleObservation], *, legacy: bool
    ) -> tuple[ObservationWrite, ...]:
        outcomes: list[ObservationWrite] = []
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for candle in candles:
                key = _key_values(candle.key)
                row = db.execute(
                    f"SELECT observation, ws_event_at FROM candles WHERE {_BY_KEY}", key
                ).fetchone()
                event = _event_value(candle)
                if row is None:
                    db.execute(
                        "INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (*key, candle.model_dump_json(), event),
                    )
                    outcomes.append(ObservationWrite("inserted", became_final=candle.is_final))
                    continue
                old = _OBSERVATION.validate_json(row[0])
                if legacy and isinstance(old, OHLCVCandle) and isinstance(candle, OHLCVCandle):
                    replace = _should_replace(old, candle)
                    outcome = ObservationWrite("updated" if replace else "duplicate")
                else:
                    outcome = _reconcile(old, candle, row[1])
                if outcome.conflict:
                    digest = _conflict_digest(old, candle, outcome.disposition)
                    declared = (
                        candle.available_at
                        if isinstance(candle, (OHLCVCandleV2, OHLCVCandleV3))
                        else candle.provenance.collected_at
                    )
                    # The write time, never earlier than the declared availability, is
                    # when this store learned of the conflict.
                    recorded = max(_TIMESTAMP.validate_python(self._clock()), declared)
                    db.execute(
                        """
                        INSERT INTO candle_conflict_writes_v1 VALUES (?, ?)
                        ON CONFLICT (digest) DO NOTHING
                        """,
                        (digest, _time_value(recorded)),
                    )
                    db.execute(
                        """
                        INSERT INTO candle_conflicts VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT (digest) DO NOTHING
                        """,
                        (
                            digest,
                            _time_value(declared),
                            row[0],
                            candle.model_dump_json(),
                            outcome.disposition,
                        ),
                    )
                if outcome.disposition == "updated":
                    if old.is_final:
                        db.execute(
                            f"""
                            INSERT INTO candle_final_revisions_v1 (
                                venue, market, symbol, timeframe, open_time, committed_at,
                                observation
                            )
                            SELECT venue, market, symbol, timeframe, open_time, committed_at,
                                   observation
                            FROM candles LEFT JOIN candle_commit_evidence
                            USING (venue, market, symbol, timeframe, open_time)
                            WHERE {_BY_KEY}
                        """,
                            key,
                        )
                    db.execute(f"DELETE FROM candle_commit_evidence WHERE {_BY_KEY}", key)
                    db.execute(
                        f"""
                        UPDATE candles SET observation = ?, ws_event_at = COALESCE(?, ws_event_at)
                        WHERE {_BY_KEY}
                        """,
                        (candle.model_dump_json(), event, *key),
                    )
                elif (
                    outcome.disposition == "duplicate"
                    and event is not None
                    and (row[1] is None or row[1] < event)
                ):
                    db.execute(f"UPDATE candles SET ws_event_at = ? WHERE {_BY_KEY}", (event, *key))
                outcomes.append(outcome)
        return tuple(outcomes)

    def certify_candles(self, candles: Iterable[TimedCandle], committed_at: datetime) -> None:
        stamp = _time_value(committed_at)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for candle in candles:
                if (
                    not isinstance(candle, OHLCVCandleV3)
                    or not candle.clock_qualified
                    or not candle.is_final
                    or not candle.end_time
                    <= candle.provenance.collected_at
                    <= candle.available_at
                    <= committed_at
                    or (
                        candle.event_at is not None
                        and candle.event_at > candle.provenance.collected_at
                    )
                ):
                    continue
                key = _key_values(candle.key)
                db.execute(
                    f"""
                    INSERT INTO candle_commit_evidence SELECT ?, ?, ?, ?, ?, ?
                    WHERE EXISTS (SELECT 1 FROM candles WHERE {_BY_KEY} AND observation = ?)
                    ON CONFLICT DO NOTHING
                """,
                    (*key, stamp, *key, candle.model_dump_json()),
                )

    def candle_evidence(
        self,
        series: Series,
        *,
        as_of: datetime | None = None,
        after: datetime | None = None,
        limit: int = 1000,
    ) -> tuple[CandleEvidence, ...]:
        """Read current revisions with post-commit evidence or audit legacy wall times."""
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError("invalid candle evidence page size")
        cursor = _time_value(after) if after is not None else ""
        qualifiers = (
            """
            AND e.committed_at <= ? AND NOT EXISTS (
                SELECT 1 FROM candle_conflicts AS x
                WHERE json_extract(x.incoming,'$.key.venue') = c.venue
                  AND json_extract(x.incoming,'$.key.market') = c.market
                  AND json_extract(x.incoming,'$.key.symbol') = c.symbol
                  AND json_extract(x.incoming,'$.key.timeframe') = c.timeframe
                  AND json_extract(x.incoming,'$.key.open_time') =
                      json_extract(c.observation,'$.key.open_time')
            )
        """
            if as_of is not None
            else ""
        )
        params = (*series, cursor, *(() if as_of is None else (_time_value(as_of),)), limit)
        with closing(self._connect()) as db:
            rows = db.execute(
                f"""
                SELECT c.observation, e.committed_at FROM candles AS c
                LEFT JOIN candle_commit_evidence AS e
                USING (venue, market, symbol, timeframe, open_time)
                WHERE {_BY_SERIES} AND c.open_time > ? {qualifiers}
                ORDER BY c.open_time LIMIT ?
            """,
                params,
            ).fetchall()
        return tuple(_candle_evidence(raw, stamp) for raw, stamp in rows)

    def revision_history(
        self, series: Series, *, start: datetime, end: datetime
    ) -> tuple[tuple[StoredRevision, ...], tuple[StoredConflict, ...]]:
        """Every revision and detected conflict of candles opening in ``[start, end)``.

        Unlike ``candle_evidence(as_of=...)``, which audits the current revision and
        hides a candle with a conflict detected at any time, this read keeps archived
        revisions with their own commit evidence and the write time of each conflict,
        so a replay can decide what was known at each instant.
        """

        low, high = _time_value(start), _time_value(end)
        if low >= high:
            raise ValueError("expected a nonempty period")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            archived = db.execute(
                f"""
                SELECT open_time, observation, committed_at FROM candle_final_revisions_v1
                WHERE {_BY_SERIES} AND open_time >= ? AND open_time < ? ORDER BY id
            """,
                (*series, low, high),
            ).fetchall()
            current = db.execute(
                f"""
                SELECT c.open_time, c.observation, e.committed_at FROM candles AS c
                LEFT JOIN candle_commit_evidence AS e
                USING (venue, market, symbol, timeframe, open_time)
                WHERE {_BY_SERIES} AND c.open_time >= ? AND c.open_time < ?
                ORDER BY c.open_time
            """,
                (*series, low, high),
            ).fetchall()
            conflicts = db.execute(
                """
                SELECT json_extract(incoming, '$.key.open_time'), detected_at, disposition,
                       digest, w.recorded_at
                FROM candle_conflicts LEFT JOIN candle_conflict_writes_v1 AS w USING (digest)
                WHERE json_extract(incoming, '$.key.venue') = ?
                  AND json_extract(incoming, '$.key.market') = ?
                  AND json_extract(incoming, '$.key.symbol') = ?
                  AND json_extract(incoming, '$.key.timeframe') = ?
                ORDER BY detected_at, digest
            """,
                series,
            ).fetchall()
        counts: dict[str, int] = {}
        revisions: list[StoredRevision] = []
        for archived_flag, rows in ((True, archived), (False, current)):
            for open_time, raw, stamp in rows:
                row, release, status = _candle_evidence(raw, stamp)
                order = counts.get(open_time, 0)
                counts[open_time] = order + 1
                revisions.append(StoredRevision(row, release, status, archived_flag, order))
        revisions.sort(key=lambda item: (item.observation.key.open_time, item.order))
        lower, upper = _TIMESTAMP.validate_python(start), _TIMESTAMP.validate_python(end)
        found = []
        for open_time, detected, disposition, digest, written in conflicts:
            opened = _TIMESTAMP.validate_python(open_time)
            if lower <= opened < upper:
                stamp = _TIMESTAMP.validate_python(detected)
                recorded = _TIMESTAMP.validate_python(written) if written else None
                found.append(StoredConflict(opened, stamp, disposition, digest, recorded))
        return tuple(revisions), tuple(found)

    def archived_candle_evidence(
        self,
        series: Series,
        *,
        after: int = 0,
        limit: int = 1000,
    ) -> tuple[tuple[int, CandleEvidence], ...]:
        if not 0 <= after <= 2**63 - 1 or not 1 <= limit <= 10000:
            raise ValueError("invalid archived candle page bounds")
        with closing(self._connect()) as db:
            rows = db.execute(
                f"""
                SELECT id, observation, committed_at FROM candle_final_revisions_v1
                WHERE {_BY_SERIES} AND id > ? ORDER BY id LIMIT ?
            """,
                (*series, after, limit),
            ).fetchall()
        return tuple((identifier, _candle_evidence(raw, stamp)) for identifier, raw, stamp in rows)

    def read_series(
        self,
        venue: str,
        market: str,
        symbol: str,
        timeframe: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int | None = None,
    ) -> tuple[CandleObservation, ...]:
        series = (
            CandleKey.normalize_identifier(venue),
            CandleKey.normalize_identifier(market),
            CandleKey.normalize_symbol(symbol),
            CandleKey.normalize_timeframe(timeframe),
        )
        if start is not None and end is not None and _time_value(start) >= _time_value(end):
            raise ValueError("expected a nonempty period")
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 2**63 - 1):
            raise ValueError("limit must be a positive SQLite integer")
        conditions = [_BY_SERIES]
        params: list[str | int] = list(series)
        if start is not None:
            conditions.append("open_time >= ?")
            params.append(_time_value(start))
        if end is not None:
            conditions.append("open_time < ?")
            params.append(_time_value(end))
        params.append(limit if limit is not None else -1)
        with closing(self._connect()) as db:
            rows = db.execute(
                f"SELECT observation FROM candles WHERE {' AND '.join(conditions)} "
                "ORDER BY open_time LIMIT ?",
                params,
            )
            return tuple(_OBSERVATION.validate_json(row[0]) for row in rows)

    def latest_final_open(self, series: Series) -> datetime | None:
        with closing(self._connect()) as db:
            row = db.execute(LATEST_FINAL_SQL, series).fetchone()
        return _TIMESTAMP.validate_python(row[0]) if row else None

    def checkpoint(self, series: Series) -> datetime | None:
        with closing(self._connect()) as db:
            row = db.execute(
                f"SELECT next_open FROM stream_checkpoints WHERE {_BY_SERIES}", series
            ).fetchone()
        return _TIMESTAMP.validate_python(row[0]) if row else None

    def initialize_checkpoint(self, series: Series, next_open: datetime) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                """
                INSERT INTO stream_checkpoints VALUES (?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (*series, _time_value(next_open)),
            )

    def due_gap(
        self, series: Series, due: datetime, *, observed_at: datetime | None = None
    ) -> tuple[datetime, datetime, datetime] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                f"SELECT start, end, checked_at FROM stream_gaps WHERE {_BY_SERIES} "
                "AND checked_at <= ? ORDER BY checked_at, start LIMIT 1",
                (*series, _time_value(due)),
            ).fetchone()
            if row is None and observed_at is not None:
                row = db.execute(
                    f"SELECT start, end, checked_at FROM stream_gaps WHERE {_BY_SERIES} "
                    "AND checked_at > ? ORDER BY checked_at, start LIMIT 1",
                    (*series, _time_value(observed_at)),
                ).fetchone()
        if row is None:
            return None
        start, end, checked = row
        return (
            _TIMESTAMP.validate_python(start),
            _TIMESTAMP.validate_python(end),
            _TIMESTAMP.validate_python(checked),
        )

    def record_coverage(
        self,
        series: Series,
        start: datetime,
        end: datetime,
        missing: Iterable[tuple[datetime, datetime]],
        checked_at: datetime,
        *,
        previous_check: datetime | None = None,
    ) -> bool:
        """Advance the scanned range atomically with recording its uncovered subranges."""
        with closing(self._connect()) as db, db:
            if previous_check is None:
                change = db.execute(
                    f"UPDATE stream_checkpoints SET next_open = ? WHERE {_BY_SERIES} "
                    "AND next_open = ?",
                    (_time_value(end), *series, _time_value(start)),
                )
            else:
                change = db.execute(
                    f"DELETE FROM stream_gaps WHERE {_BY_SERIES} "
                    "AND start = ? AND end = ? AND checked_at = ?",
                    (*series, _time_value(start), _time_value(end), _time_value(previous_check)),
                )
            if change.rowcount != 1:
                return False
            db.executemany(
                "INSERT INTO stream_gaps VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (*series, _time_value(first), _time_value(last), _time_value(checked_at))
                    for first, last in missing
                ),
            )
        return True
