"""Selective SQLite storage for immutable multi-timeframe feature bundles."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from quantcore.quantitative.feature_bundle import FeatureBundle
from quantcore.quantitative.feature_store import MAX_PAGE_SIZE

type _Scope = tuple[str, str, str]
type _BundleRow = tuple[str, str, str, str, str]


class FeatureBundleConflictError(ValueError):
    """A bundle identity is bound to divergent content."""


class FeatureBundleIntegrityError(ValueError):
    """A stored payload does not match its identity or instrument scope."""


@dataclass(frozen=True, slots=True)
class FeatureBundlePage:
    bundles: tuple[FeatureBundle, ...]
    next_cursor: str | None


def _scope(bundle: FeatureBundle) -> _Scope:
    series = bundle.entries[0].result.series
    return series.venue, series.market, series.instrument


def _decode(row: _BundleRow) -> FeatureBundle:
    identity, venue, market, instrument, payload = row
    try:
        bundle = FeatureBundle.model_validate_json(payload)
    except ValidationError as exc:
        raise FeatureBundleIntegrityError("stored bundle payload failed validation") from exc
    if bundle.identity != identity or _scope(bundle) != (venue, market, instrument):
        raise FeatureBundleIntegrityError("stored bundle payload does not match its index")
    return bundle


class SQLiteFeatureBundleStore:
    """Persist explicitly selected bundles and page by instrument in insertion order."""

    def __init__(self, path: Path) -> None:
        self._path = path.resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS feature_bundles_v1 (
                    sequence INTEGER PRIMARY KEY,
                    identity TEXT NOT NULL UNIQUE,
                    venue TEXT NOT NULL,
                    market TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
                """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS feature_bundles_v1_scope_sequence
                ON feature_bundles_v1 (venue, market, instrument, sequence)
                """)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=5.0, autocommit=False)

    def save(self, bundle: FeatureBundle) -> bool:
        """Persist a validated bundle atomically. Return False on an equivalent retry."""
        canonical = FeatureBundle.build(as_of=bundle.as_of, entries=bundle.entries)
        if bundle.version != canonical.version:
            raise ValueError("unsupported feature bundle version")
        if bundle.identity != canonical.identity:
            raise FeatureBundleConflictError("bundle identity has divergent content")
        identity = canonical.identity
        scope = _scope(canonical)
        payload = canonical.model_dump_json()
        expected = (identity, *scope, payload)
        with closing(self._connect()) as db, db:
            result = db.execute(
                "INSERT INTO feature_bundles_v1 (identity, venue, market, instrument, payload) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (identity) DO NOTHING",
                expected,
            )
            if result.rowcount == 1:
                return True
            row = db.execute(
                "SELECT identity, venue, market, instrument, payload "
                "FROM feature_bundles_v1 WHERE identity = ?",
                (identity,),
            ).fetchone()
            if row is None:
                raise FeatureBundleIntegrityError("conflicting bundle identity has no stored row")
            if row == expected:
                return False
            try:
                matches = _decode(row) == canonical
            except FeatureBundleIntegrityError as exc:
                raise FeatureBundleConflictError("bundle identity has divergent content") from exc
            if not matches:
                raise FeatureBundleConflictError("bundle identity has divergent content")
            return False

    def get(self, identity: str) -> FeatureBundle | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT identity, venue, market, instrument, payload "
                "FROM feature_bundles_v1 WHERE identity = ?",
                (identity,),
            ).fetchone()
        return _decode(row) if row is not None else None

    def page(
        self,
        *,
        venue: str,
        market: str,
        instrument: str,
        limit: int = 100,
        after: str | None = None,
    ) -> FeatureBundlePage:
        """Read up to limit bundles scoped to one venue, market and instrument."""
        if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be an integer between 1 and {MAX_PAGE_SIZE}")
        scope = (venue, market, instrument)
        if any(not isinstance(part, str) or not part.strip() for part in scope):
            raise ValueError("venue, market and instrument must be nonblank")
        with closing(self._connect()) as db:
            start = 0
            if after is not None:
                row = db.execute(
                    "SELECT sequence, identity, venue, market, instrument, payload "
                    "FROM feature_bundles_v1 "
                    "WHERE identity = ? AND venue = ? AND market = ? AND instrument = ?",
                    (after, *scope),
                ).fetchone()
                if row is None:
                    raise ValueError("cursor does not identify a bundle for this instrument")
                start = row[0]
                _decode(row[1:])
            rows = db.execute(
                "SELECT identity, venue, market, instrument, payload FROM feature_bundles_v1 "
                "WHERE venue = ? AND market = ? AND instrument = ? AND sequence > ? "
                "ORDER BY sequence LIMIT ?",
                (*scope, start, limit + 1),
            ).fetchall()
        bundles = tuple(_decode(row) for row in rows[:limit])
        return FeatureBundlePage(bundles, bundles[-1].identity if len(rows) > limit else None)
