"""Conditional UTC bounds for an observed local witness; not clock authentication."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, TypeAdapter, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.market_data.futures_witness import FuturesSeriesWitness
from quantcore.quantitative.metrics import _fraction

_STAMP = TypeAdapter[datetime](UTCTimestamp)


@dataclass(frozen=True, slots=True)
class ConditionalBarrierWindow:
    """Intersection conditional on declared bounds and an uninterrupted writer barrier."""

    start: datetime | None
    end: datetime | None


def declared_barrier_window(
    *, after_read: tuple[datetime, datetime], before_unlock: tuple[datetime, datetime]
) -> ConditionalBarrierWindow:
    """Return [upper(after_read), lower(before_unlock)) if nonempty.

    This is arithmetic on caller declarations, not evidence that the markers,
    their UTC bounds or the barrier occurred. The first marker is required to
    be after the full read and the second before the writer barrier is released.
    """
    first_low, first_high = (_STAMP.validate_python(stamp) for stamp in after_read)
    last_low, last_high = (_STAMP.validate_python(stamp) for stamp in before_unlock)
    if first_low > first_high or last_low > last_high:
        raise ValueError("clock intervals must be ordered")
    if first_high >= last_low:
        return ConditionalBarrierWindow(start=None, end=None)
    return ConditionalBarrierWindow(start=first_high, end=last_low)


class WitnessClockBounds(BaseModel):
    """A declared interval conditional on valid offset, uncertainty and drift bounds.

    The bound does not establish that the clock estimate or the declared drift
    actually bounds UTC. It does not assert completeness at either endpoint.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    version: Literal[1] = 1
    witness_sha256: str
    local_observed_at: UTCTimestamp
    offset_ms: ExactDecimal
    uncertainty_ms: ExactDecimal
    drift_bound_ms: ExactDecimal
    utc_earliest: UTCTimestamp
    utc_latest: UTCTimestamp

    @classmethod
    def from_declaration(
        cls,
        witness: FuturesSeriesWitness,
        *,
        offset_ms: Decimal,
        uncertainty_ms: Decimal,
        drift_bound_ms: Decimal,
    ) -> Self:
        witness = FuturesSeriesWitness.model_validate(witness.model_dump())
        if witness.clock_quality != "qualified":
            raise ValueError("clock bounds require a qualified witness clock")
        lower, upper = _bounds(witness.observed_at, offset_ms, uncertainty_ms, drift_bound_ms)
        return cls(
            witness_sha256=witness.sha256,
            local_observed_at=witness.observed_at,
            offset_ms=offset_ms,
            uncertainty_ms=uncertainty_ms,
            drift_bound_ms=drift_bound_ms,
            utc_earliest=lower,
            utc_latest=upper,
        )

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if len(self.witness_sha256) != 64 or any(
            c not in "0123456789abcdef" for c in self.witness_sha256
        ):
            raise ValueError("witness identity must be a lowercase SHA-256 digest")
        if (self.utc_earliest, self.utc_latest) != _bounds(
            self.local_observed_at, self.offset_ms, self.uncertainty_ms, self.drift_bound_ms
        ):
            raise ValueError("declared UTC bounds do not match the clock inputs")
        return self


def _bounds(
    observed: datetime, offset: Decimal, uncertainty: Decimal, drift: Decimal
) -> tuple[datetime, datetime]:
    values = (offset, uncertainty, drift)
    if any(not isinstance(value, Decimal) or not value.is_finite() for value in values):
        raise ValueError("clock inputs must be finite Decimal values")
    if uncertainty < 0 or drift < 0:
        raise ValueError("uncertainty and drift bounds must be nonnegative")
    radius = _fraction(uncertainty) + _fraction(drift)
    center = _fraction(offset)
    low = ((center - radius) * 1000) // 1
    high = -(-((center + radius) * 1000) // 1)
    return observed + timedelta(microseconds=low), observed + timedelta(microseconds=high)
