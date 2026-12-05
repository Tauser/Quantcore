"""Store immutable USD-M witness payloads in a separate SQLite file."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from pydantic import ValidationError

from quantcore.market_data.futures_witness import FuturesSeriesWitness

type _WitnessRow = tuple[str, str, str]
_TABLE = "futures_series_witnesses_v1"


class FuturesWitnessIntegrityError(ValueError):
    """A stored witness does not match its canonical content and indexed hashes."""


def _payload(witness: FuturesSeriesWitness) -> str:
    return json.dumps(witness.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def _checksum(payload: str) -> str:
    return sha256(payload.encode("utf-8")).hexdigest()


def _decode(row: _WitnessRow) -> FuturesSeriesWitness:
    identity, payload, checksum = row
    if not all(isinstance(value, str) for value in row) or _checksum(payload) != checksum:
        raise FuturesWitnessIntegrityError("stored witness payload checksum does not match")
    try:
        witness = FuturesSeriesWitness.model_validate_json(payload)
    except ValidationError as exc:
        raise FuturesWitnessIntegrityError("stored witness payload failed validation") from exc
    if witness.sha256 != identity or _payload(witness) != payload:
        raise FuturesWitnessIntegrityError(
            "stored witness identity or canonical payload does not match"
        )
    return witness


class SQLiteFuturesWitnessStore:
    """Persist validated witness content without modifying the source database.

    Witness identity covers the payload, including population and evidence
    source fields. It neither authenticates the writer nor identifies the
    physical source database. Saving a witness supplies no observation time or
    upstream coverage beyond what its validated payload already states.
    """

    def __init__(self, path: Path) -> None:
        self._path = path.resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            tables = db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall()
            if not tables:
                db.execute("""
                    CREATE TABLE futures_series_witnesses_v1 (
                        sha256 TEXT PRIMARY KEY CHECK (length(sha256) = 64),
                        payload TEXT NOT NULL,
                        payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64)
                    ) WITHOUT ROWID
                    """)
            elif tables != [(_TABLE,)]:
                raise FuturesWitnessIntegrityError("witnesses require a dedicated SQLite database")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=5.0, isolation_level="IMMEDIATE")

    def save(self, witness: FuturesSeriesWitness) -> bool:
        """Append validated content atomically. Return False on an identical retry."""
        validated = FuturesSeriesWitness.model_validate(witness.model_dump())
        payload = _payload(validated)
        expected = (validated.sha256, payload, _checksum(payload))
        with closing(self._connect()) as db, db:
            result = db.execute(
                "INSERT INTO futures_series_witnesses_v1 (sha256, payload, payload_sha256) "
                "VALUES (?, ?, ?) ON CONFLICT (sha256) DO NOTHING",
                expected,
            )
            if result.rowcount == 1:
                return True
            stored = db.execute(
                "SELECT sha256, payload, payload_sha256 FROM futures_series_witnesses_v1 "
                "WHERE sha256 = ?",
                (validated.sha256,),
            ).fetchone()
            if stored != expected:
                raise FuturesWitnessIntegrityError(
                    "stored witness differs from the attempted retry"
                )
            return False

    def get(self, identity: str) -> FuturesSeriesWitness | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT sha256, payload, payload_sha256 FROM futures_series_witnesses_v1 "
                "WHERE sha256 = ?",
                (identity,),
            ).fetchone()
        return _decode(row) if row is not None else None
