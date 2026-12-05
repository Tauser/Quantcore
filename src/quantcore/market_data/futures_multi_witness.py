"""Capture several current USD-M populations in one SQLite writer transaction."""

import json
import sqlite3
from contextlib import closing
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from quantcore.domain.futures import PerpetualInstrument
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.clock import ClockMonitor
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import (
    _STAMP,
    BarrierMarkers,
    FuturesSeriesWitness,
    _ClockQuality,
    _digest,
    _Row,
    _variant,
)


def _population_names(series: tuple[str, ...]) -> tuple[str, ...]:
    if any(not name or name != name.strip() for name in series):
        raise ValueError("multi-series witness requires exact nonblank population names")
    if len(series) < 2 or len(set(series)) != len(series):
        raise ValueError("multi-series witness requires at least two distinct populations")
    return tuple(sorted(series))


class FuturesMultiSeriesWitness(BaseModel):
    """Portable research receipt for populations read at one local barrier.

    SHA-256 binds the receipt contents. Upstream coverage, physical database
    identity and authoritative UTC remain outside the scope of the receipt.
    """

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )
    version: Literal[1] = 1
    eligibility: Literal["research_only"] = "research_only"
    instrument: PerpetualInstrument
    observed_at: UTCTimestamp
    clock_quality: _ClockQuality
    clock_generation: int
    barrier: BarrierMarkers
    witnesses: Annotated[tuple[FuturesSeriesWitness, ...], Field(min_length=2)]
    sha256: str

    @field_validator("witnesses")
    @classmethod
    def revalidate_witnesses(
        cls, witnesses: tuple[FuturesSeriesWitness, ...]
    ) -> tuple[FuturesSeriesWitness, ...]:
        return tuple(
            FuturesSeriesWitness.model_validate(witness.model_dump()) for witness in witnesses
        )

    @model_validator(mode="after")
    def consistent(self) -> Self:
        names = tuple(witness.series for witness in self.witnesses)
        if names != _population_names(names):
            raise ValueError("multi-series witness populations must be in canonical order")
        common = (
            self.instrument,
            self.observed_at,
            self.clock_quality,
            self.clock_generation,
            self.barrier,
        )
        if any(
            (
                witness.instrument,
                witness.observed_at,
                witness.clock_quality,
                witness.clock_generation,
                witness.barrier,
            )
            != common
            for witness in self.witnesses
        ):
            raise ValueError("witnesses must share the instrument, observation and barrier")
        if self.sha256 != _digest(self.model_dump(mode="json", exclude={"sha256"})):
            raise ValueError("multi-series witness digest does not match its contents")
        return self

    def population(self, series: str) -> FuturesSeriesWitness:
        """Return the witness for the exact requested series."""
        for witness in self.witnesses:
            if witness.series == series:
                return witness
        raise ValueError(f"multi-series witness does not contain population {series!r}")


def _read_population(
    db: sqlite3.Connection, instrument: PerpetualInstrument, series: str
) -> list[_Row]:
    table = "futures_liquidations_v1" if series == "liquidation" else "futures_series_v1"
    return db.execute(
        f"SELECT event_key, fingerprint, source, temporal_status, available_at, "
        f"observation, committed_at FROM {table} "
        "WHERE symbol = ? AND series = ? AND committed_at IS NOT NULL "
        "ORDER BY event_key, committed_at, fingerprint, source, temporal_status",
        (instrument.symbol, series),
    ).fetchall()


def observe_futures_populations(
    store: SQLiteFuturesStore,
    *,
    instrument: PerpetualInstrument,
    series: tuple[str, ...],
    clock: ClockMonitor,
) -> FuturesMultiSeriesWitness:
    """Read each selected population and sample one clock under the same writer barrier."""
    names = _population_names(series)
    with closing(store._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prior_read, prior_tick = clock.read()
        prior_at = _STAMP.validate_python(prior_read)
        prior_generation = clock.generation
        prior_healthy = clock.status(prior_tick).health == "healthy"
        rows_by_population = tuple(_read_population(db, instrument, name) for name in names)
        observed_read, observed_tick = clock.read()
        observed_at = _STAMP.validate_python(observed_read)
        generation = clock.generation
        observed_healthy = clock.status(observed_tick).health == "healthy"
        variants = tuple(
            tuple(_variant(row, instrument, name) for row in rows)
            for name, rows in zip(names, rows_by_population, strict=True)
        )
        final_at, final_tick = clock.read()
        barrier = BarrierMarkers(
            after_read_tick=observed_tick,
            before_unlock_tick=final_tick,
            before_unlock_at=final_at,
            before_unlock_generation=clock.generation,
        )
        qualified = (
            prior_healthy
            and observed_healthy
            and clock.status(final_tick).health == "healthy"
            and prior_generation == generation == clock.generation
            and prior_tick <= observed_tick <= final_tick
            and prior_at <= observed_at <= barrier.before_unlock_at
        )
    quality: _ClockQuality = "qualified" if qualified else "clock_unqualified"
    common = {
        "instrument": instrument.model_dump(mode="json"),
        "observed_at": _STAMP.dump_python(observed_at, mode="json"),
        "clock_quality": quality,
        "clock_generation": generation,
        "barrier": barrier.model_dump(mode="json"),
    }
    witnesses = []
    for name, rows in zip(names, variants, strict=True):
        payload = {
            **common,
            "version": 2,
            "series": name,
            "variants": [row.model_dump(mode="json") for row in rows],
        }
        witnesses.append(payload | {"sha256": _digest(payload)})
    aggregate = {**common, "version": 1, "eligibility": "research_only", "witnesses": witnesses}
    return FuturesMultiSeriesWitness.model_validate_json(
        json.dumps(aggregate | {"sha256": _digest(aggregate)})
    )
