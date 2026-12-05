"""Witness current certified USD-M rows while SQLite excludes competing writers."""

import json
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, TypeAdapter, model_validator

from quantcore.domain.futures import FuturesObservation, PerpetualInstrument
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.clock import ClockMonitor
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore, _identity
from quantcore.market_data.sqlite import _time_value

_STAMP = TypeAdapter[datetime](UTCTimestamp)
type _ClockQuality = Literal["qualified", "clock_unqualified"]
type _Row = tuple[str, str, str, str, str, str, str]


def _digest(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256(encoded.encode()).hexdigest()


class BarrierMarkers(BaseModel):
    """Local wall and monotonic samples taken in one SQLite writer transaction."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    after_read_tick: FiniteFloat
    before_unlock_tick: FiniteFloat
    before_unlock_at: UTCTimestamp
    before_unlock_generation: int


class FuturesSeriesWitness(BaseModel):
    """A portable record of a qualified host clock and one local database view.

    Retain the serialized witness for use in another session. The digest checks
    content integrity and is not an external signature or proof of upstream coverage.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    version: Literal[1, 2] = 1
    barrier: BarrierMarkers | None = Field(default=None, exclude_if=lambda value: value is None)
    instrument: PerpetualInstrument
    series: str
    observed_at: UTCTimestamp
    clock_quality: _ClockQuality
    clock_generation: int
    variants: tuple[FuturesObservation, ...]
    sha256: str

    @model_validator(mode="after")
    def validate_witness(self) -> Self:
        if not self.series or self.series != self.series.strip():
            raise ValueError("witness requires an exact nonblank population name")
        if (self.version == 2) != (self.barrier is not None):
            raise ValueError("only v2 witnesses carry barrier markers")
        if (
            self.barrier
            and self.clock_quality == "qualified"
            and (
                self.barrier.before_unlock_generation != self.clock_generation
                or self.barrier.before_unlock_tick < self.barrier.after_read_tick
                or self.barrier.before_unlock_at < self.observed_at
            )
        ):
            raise ValueError("qualified barrier markers must be ordered within one generation")
        for row in self.variants:
            series, _, _ = _identity(row)
            if (
                row.instrument != self.instrument
                or series != self.series
                or row.temporal_status != "qualified"
                or row.committed_at is None
                or (self.clock_quality == "qualified" and row.committed_at > self.observed_at)
            ):
                raise ValueError("witness includes evidence outside its population or observation")
        expected = _digest(self.model_dump(mode="json", exclude={"sha256"}))
        if self.sha256 != expected:
            raise ValueError("witness digest does not match its contents")
        return self

    def observations_at(self, as_of: datetime) -> tuple[FuturesObservation, ...]:
        """Return research copies with commit availability bounded by this observation.

        Each copied commit field serves as a conservative release time for consumers.
        The evidence variants keep the original durable commit timestamp.
        Clock offset and uncertainty are not represented in this v1 record;
        the exact UTC cutoff is not qualified for confirmatory decisions.
        """
        witnessed = type(self).model_validate(self.model_dump())
        cutoff = _STAMP.validate_python(as_of)
        if witnessed.clock_quality != "qualified":
            raise ValueError("witness clock is not qualified")
        if cutoff != witnessed.observed_at:
            raise ValueError("witness only authorizes its exact observation cutoff")
        return tuple(
            row.model_copy(update={"committed_at": witnessed.observed_at})
            for row in witnessed.variants
        )


def _variant(indexed: _Row, instrument: PerpetualInstrument, series: str) -> FuturesObservation:
    event, fingerprint, source, status, available, raw, stamp = indexed
    original = FuturesObservation.model_validate_json(raw)
    commit = _STAMP.validate_python(stamp)
    actual_series, actual_event, actual_fingerprint = _identity(original)
    if (
        original.instrument != instrument
        or (actual_series, actual_event, actual_fingerprint) != (series, event, fingerprint)
        or source != f"{original.transport}:{original.resource}"
        or status != original.temporal_status
        or status != "qualified"
        or original.available_at is None
        or _time_value(original.available_at) != available
        or _time_value(commit) != stamp
        or (original.committed_at is not None and original.committed_at != commit)
    ):
        raise ValueError("USD-M witness row does not match its indexed evidence")
    return FuturesObservation.model_validate(original.model_dump() | {"committed_at": commit})


def observe_futures_series(
    store: SQLiteFuturesStore,
    *,
    instrument: PerpetualInstrument,
    series: str,
    clock: ClockMonitor,
    capture_barrier: bool = False,
) -> FuturesSeriesWitness:
    """Read all locally certified variants and sample the monitored clock before unlocking."""
    if not series or series != series.strip():
        raise ValueError("witness requires an exact nonblank population name")
    table = "futures_liquidations_v1" if series == "liquidation" else "futures_series_v1"
    barrier = None
    with closing(store._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prior_read, prior_tick = clock.read()
        prior_at = _STAMP.validate_python(prior_read)
        prior_generation = clock.generation
        prior_healthy = clock.status(prior_tick).health == "healthy"
        rows = db.execute(
            f"SELECT event_key, fingerprint, source, temporal_status, available_at, "
            f"observation, committed_at FROM {table} "
            "WHERE symbol = ? AND series = ? AND committed_at IS NOT NULL "
            "ORDER BY event_key, committed_at, fingerprint, source, temporal_status",
            (instrument.symbol, series),
        ).fetchall()
        observed_read, observed_tick = clock.read()
        observed_at = _STAMP.validate_python(observed_read)
        generation = clock.generation
        qualified = (
            prior_healthy
            and clock.status(observed_tick).health == "healthy"
            and generation == prior_generation
            and observed_tick >= prior_tick
            and observed_at >= prior_at
        )

        if capture_barrier:
            variants = tuple(_variant(row, instrument, series) for row in rows)
            final_read, final_tick = clock.read()
            barrier = BarrierMarkers(
                after_read_tick=observed_tick,
                before_unlock_tick=final_tick,
                before_unlock_at=final_read,
                before_unlock_generation=clock.generation,
            )
            qualified = (
                qualified
                and clock.status(final_tick).health == "healthy"
                and clock.generation == generation
                and final_tick >= observed_tick
                and barrier.before_unlock_at >= observed_at
            )

    if not capture_barrier:
        variants = tuple(_variant(row, instrument, series) for row in rows)
    quality: _ClockQuality = "qualified" if qualified else "clock_unqualified"
    payload = {
        "version": 2 if barrier else 1,
        **({"barrier": barrier.model_dump(mode="json")} if barrier else {}),
        "instrument": instrument.model_dump(mode="json"),
        "series": series,
        "observed_at": _STAMP.dump_python(observed_at, mode="json"),
        "clock_quality": quality,
        "clock_generation": generation,
        "variants": [row.model_dump(mode="json") for row in variants],
    }
    return FuturesSeriesWitness.model_validate_json(
        json.dumps(payload | {"sha256": _digest(payload)})
    )
