"""Immutable, exchange-independent contracts for fixed-step metrics."""

from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp

InputQuality = Literal["valid", "gap", "conflict", "insufficient"]
ResultQuality = Literal[
    "valid", "warm_up", "insufficient", "gap", "conflict", "domain", "unavailable"
]


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("identity, unit and reference text must be nonblank")
    return value


_NonblankText = Annotated[str, AfterValidator(_nonblank)]


def _percentile(value: Decimal) -> Decimal:
    if not 0 <= value <= 100:
        raise ValueError("percentile must be between 0 and 100 inclusive")
    return value


class SeriesId(BaseModel):
    """Identity and input unit of one versioned series."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    venue: _NonblankText
    market: _NonblankText
    instrument: _NonblankText
    source: _NonblankText
    dataset: _NonblankText
    version: _NonblankText
    unit: _NonblankText


class Sample(BaseModel):
    """One closed interval of a series and its first eligible decision time."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    end_at: UTCTimestamp
    available_at: UTCTimestamp
    value: ExactDecimal | None
    reference: _NonblankText
    quality: InputQuality = "valid"

    @model_validator(mode="after")
    def validate_sample(self) -> Self:
        if self.available_at < self.end_at:
            raise ValueError("sample availability precedes its interval end")
        if (self.quality == "valid") != (self.value is not None):
            raise ValueError("sample value must be present exactly when quality is valid")
        return self


class MetricParameters(BaseModel):
    """Fixed window settings and the optional percentile in [0, 100]."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    window_size: Annotated[int, Field(gt=0)]
    min_samples: Annotated[int, Field(gt=0)]
    step: Annotated[timedelta, Field(gt=timedelta(0))]
    percentile: Annotated[ExactDecimal, AfterValidator(_percentile)] | None = None

    @model_validator(mode="after")
    def validate_minimum(self) -> Self:
        if self.min_samples > self.window_size:
            raise ValueError("minimum sample count exceeds the window size")
        if self.step > timedelta.max // self.window_size:
            raise ValueError("window duration exceeds the supported range")
        return self


class MetricResult(BaseModel):
    """Metric evaluation over sample endpoints in (window_start, window_end]."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    metric_id: _NonblankText
    metric_version: _NonblankText
    series: Annotated[tuple[SeriesId, ...], Field(min_length=1)]
    window_start: UTCTimestamp
    window_end: UTCTimestamp
    as_of: UTCTimestamp
    available_at: UTCTimestamp | None
    parameters: MetricParameters
    quality: ResultQuality
    value: ExactDecimal | None
    unit: _NonblankText
    expected_count: Annotated[int, Field(gt=0)]
    valid_count: Annotated[int, Field(ge=0)]
    references: tuple[_NonblankText, ...]

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        if not self.window_start < self.window_end <= self.as_of:
            raise ValueError("result window must be ordered and end at or before the cutoff")
        if self.available_at is not None and self.available_at > self.as_of:
            raise ValueError("result availability exceeds the decision cutoff")
        if (
            self.expected_count != self.parameters.window_size
            or self.window_end - self.window_start
            != self.parameters.step * self.parameters.window_size
        ):
            raise ValueError("coverage and duration must match the configured window")
        if self.valid_count > self.expected_count:
            raise ValueError("valid count exceeds expected coverage")
        if (self.quality == "valid") != (self.value is not None):
            raise ValueError("result value must be present exactly when quality is valid")
        if self.quality == "valid":
            if self.available_at is None or self.available_at < self.window_end:
                raise ValueError("valid result must be available at or after the window end")
            if self.valid_count < self.parameters.min_samples or not self.references:
                raise ValueError("valid result must meet the sample minimum and cite evidence")
        return self
