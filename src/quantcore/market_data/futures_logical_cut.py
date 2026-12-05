"""Persist exact logical USD-M views without assigning them a UTC cutoff."""

import json
from contextlib import closing
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from quantcore.domain.futures import FuturesObservation, PerpetualInstrument
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore, _identity
from quantcore.market_data.futures_witness import _digest, _variant

type _Sequence = Annotated[int, Field(ge=1, le=2**63 - 1)]


class FuturesLogicalCutIntegrityError(ValueError):
    """Persisted logical cut metadata or content failed integrity checks."""


class FuturesLogicalCutReference(BaseModel):
    """Reference one exact logical cut of a local database lineage."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)
    source_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    sequence: _Sequence
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class FuturesLogicalCut(FuturesLogicalCutReference):
    """An immutable view of the currently published variants of one local population.

    Sequence numbers order successful captures in this database. They carry no
    wall-clock meaning, and earlier certificates retain their original timestamps
    as evidence metadata. This receipt establishes neither UTC visibility nor
    upstream coverage. A database copy retains the same local lineage identifier.
    """

    version: Literal[1] = 1
    eligibility: Literal["research_only"] = "research_only"
    instrument: PerpetualInstrument
    series: str
    variants: tuple[FuturesObservation, ...]

    @property
    def reference(self) -> FuturesLogicalCutReference:
        return FuturesLogicalCutReference(
            source_id=self.source_id, sequence=self.sequence, sha256=self.sha256
        )

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if not self.series or self.series != self.series.strip():
            raise ValueError("logical cut requires an exact nonblank population name")
        for variant in self.variants:
            if (
                variant.instrument != self.instrument
                or _identity(variant)[0] != self.series
                or variant.temporal_status != "qualified"
                or variant.committed_at is None
            ):
                raise ValueError("logical cut evidence does not match its declared population")
        if self.sha256 != _digest(self.model_dump(mode="json", exclude={"sha256"})):
            raise ValueError("logical cut digest does not match its contents")
        return self


def _make_cut(
    source_id: str,
    sequence: int,
    instrument: PerpetualInstrument,
    series: str,
    variants: tuple[FuturesObservation, ...],
) -> FuturesLogicalCut:
    payload = {
        "version": 1,
        "eligibility": "research_only",
        "source_id": source_id,
        "sequence": sequence,
        "instrument": instrument.model_dump(mode="json"),
        "series": series,
        "variants": [variant.model_dump(mode="json") for variant in variants],
    }
    return FuturesLogicalCut.model_validate_json(json.dumps(payload | {"sha256": _digest(payload)}))


class SQLiteFuturesLogicalCutStore:
    """Capture and append exact scoped receipts in the USD-M writer transaction."""

    def __init__(self, source: SQLiteFuturesStore) -> None:
        self._source = source
        with closing(self._source._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS futures_logical_cuts_v1 (
                    sequence INTEGER PRIMARY KEY CHECK (sequence > 0),
                    sha256 TEXT NOT NULL UNIQUE CHECK (length(sha256) = 64),
                    payload TEXT NOT NULL
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS futures_logical_cut_lineage_v1 (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    source_id TEXT NOT NULL CHECK (length(source_id) = 32),
                    last_sequence INTEGER NOT NULL CHECK (last_sequence >= 0)
                )
                """)
            db.execute(
                """
                INSERT INTO futures_logical_cut_lineage_v1 VALUES (1, ?, 0)
                ON CONFLICT(singleton) DO NOTHING
                """,
                (uuid4().hex,),
            )
            last_sequence, head_sequence = db.execute("""
                SELECT last_sequence, (SELECT coalesce(max(sequence), 0)
                                       FROM futures_logical_cuts_v1)
                FROM futures_logical_cut_lineage_v1 WHERE singleton = 1
                """).fetchone()
            if last_sequence != head_sequence:
                raise FuturesLogicalCutIntegrityError("logical cut sequence head is inconsistent")

    def capture(self, instrument: PerpetualInstrument, series: str) -> FuturesLogicalCut:
        """Capture one population and persist its receipt before releasing the writer lock."""
        if not series or series != series.strip():
            raise ValueError("logical cut requires an exact nonblank population name")
        instrument = PerpetualInstrument.model_validate(instrument.model_dump())
        table = "futures_liquidations_v1" if series == "liquidation" else "futures_series_v1"
        with closing(self._source._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                f"SELECT event_key, fingerprint, source, temporal_status, available_at, "
                f"observation, committed_at FROM {table} "
                "WHERE symbol = ? AND series = ? AND committed_at IS NOT NULL "
                "ORDER BY event_key, committed_at, fingerprint, source, temporal_status",
                (instrument.symbol, series),
            ).fetchall()
            variants = tuple(_variant(row, instrument, series) for row in rows)
            lineage = db.execute("""
                UPDATE futures_logical_cut_lineage_v1 SET last_sequence = last_sequence + 1
                WHERE singleton = 1
                RETURNING source_id, last_sequence
                """).fetchone()
            if lineage is None:
                raise FuturesLogicalCutIntegrityError("logical cut database lineage is missing")
            source_id, sequence = lineage
            cut = _make_cut(source_id, sequence, instrument, series, variants)
            db.execute(
                "INSERT INTO futures_logical_cuts_v1 (sequence, sha256, payload) VALUES (?, ?, ?)",
                (cut.sequence, cut.sha256, cut.model_dump_json()),
            )
        return cut

    def replay(self, reference: FuturesLogicalCutReference) -> FuturesLogicalCut:
        """Return only the exact recorded view matching the supplied reference."""
        reference = FuturesLogicalCutReference.model_validate(reference.model_dump())
        sequence = reference.sequence
        with closing(self._source._connect()) as db, db:
            row = db.execute(
                """
                SELECT lineage.source_id, cut.sha256, cut.payload
                FROM futures_logical_cut_lineage_v1 AS lineage
                LEFT JOIN futures_logical_cuts_v1 AS cut ON cut.sequence = ?
                WHERE lineage.singleton = 1
                """,
                (sequence,),
            ).fetchone()
        if row is None:
            raise FuturesLogicalCutIntegrityError("logical cut database lineage is missing")
        source_id, digest, payload = row
        if reference.source_id != source_id:
            raise ValueError("logical cut belongs to a different database lineage")
        if payload is None:
            raise ValueError("referenced logical cut was not found")
        try:
            cut = FuturesLogicalCut.model_validate_json(payload)
        except ValidationError as exc:
            raise FuturesLogicalCutIntegrityError("stored logical cut failed validation") from exc
        if cut.sequence != sequence or cut.source_id != source_id or cut.sha256 != digest:
            raise FuturesLogicalCutIntegrityError("stored logical cut does not match its index")
        if cut.reference != reference:
            raise ValueError("logical cut does not match the supplied reference")
        return cut
