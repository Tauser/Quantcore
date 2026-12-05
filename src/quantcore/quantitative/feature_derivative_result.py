"""Versioned envelopes for native derivatives results."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from quantcore.domain.futures import LongShortRatio, MetricPeriod, PerpetualInstrument
from quantcore.domain.ohlcv import ExactDecimal
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.derivatives_funding import FundingMetrics
from quantcore.quantitative.derivatives_liquidations import ObservedLiquidations
from quantcore.quantitative.derivatives_oi import OpenInterestMetrics
from quantcore.quantitative.derivatives_ratios import RatioMetrics
from quantcore.quantitative.derivatives_registry import REGISTRY

type DerivativeMetrics = OpenInterestMetrics | FundingMetrics
type DerivativeMetricId = Literal["open_interest", "funding"]
_PERIODS = get_args(MetricPeriod)
_RATIO_POPULATIONS = get_args(LongShortRatio.model_fields["population"].annotation)


def _metric_id(result: DerivativeMetrics) -> DerivativeMetricId:
    return "open_interest" if isinstance(result, OpenInterestMetrics) else "funding"


class DerivativeFeatureResult(BaseModel):
    """Bind a native F2.4 result to its declared series, instrument and method.

    The input percentile is declared by the caller because the result contains
    only its calculated value. The envelope checks consistency of metadata and
    preserves evidence without independently qualifying the source. F2.4 does
    not provide a window, cadence or coverage for these native results.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)
    version: Literal["1"] = "1"
    metric_id: DerivativeMetricId
    metric_version: str
    series: SeriesId
    instrument: PerpetualInstrument
    percentile: Annotated[ExactDecimal, Field(ge=0, le=100)]
    result: DerivativeMetrics
    window_start: None = None
    window_end: None = None
    frequency: None = None
    coverage: None = None

    @classmethod
    def build(
        cls,
        *,
        series: SeriesId,
        instrument: PerpetualInstrument,
        percentile: Decimal,
        result: DerivativeMetrics,
    ) -> Self:
        metric_id = _metric_id(result)
        return cls(
            metric_id=metric_id,
            metric_version=REGISTRY[metric_id].version,
            series=series,
            instrument=instrument,
            percentile=percentile,
            result=result,
        )

    @property
    def as_of(self) -> datetime:
        return self.result.as_of

    @property
    def available_at(self) -> datetime:
        return self.result.available_at

    @property
    def references(self) -> tuple[str, ...]:
        return self.result.references

    @field_validator("result")
    @classmethod
    def revalidate_result(cls, value: DerivativeMetrics) -> DerivativeMetrics:
        return type(value).model_validate(value.model_dump())

    @model_validator(mode="after")
    def consistent(self) -> Self:
        result = self.result
        instrument = self.instrument
        if (
            instrument.schema_version != 1
            or (self.series.venue, self.series.market, self.series.instrument)
            != (instrument.venue, instrument.market, instrument.symbol)
            or result.instrument != instrument.symbol
        ):
            raise ValueError("derivatives result does not match the declared instrument")
        if (
            self.metric_id != _metric_id(result)
            or self.metric_version != REGISTRY[self.metric_id].version
        ):
            raise ValueError("derivatives result does not match the declared method version")
        if result.available_at > result.as_of:
            raise ValueError("derivatives result availability exceeds its cutoff")

        if isinstance(result, OpenInterestMetrics):
            if result.period is not None and result.period not in _PERIODS:
                raise ValueError("unsupported open interest population period")
            if result.period is None and result.published_quote_notional is not None:
                raise ValueError("snapshot open interest does not publish quote notional")
            if result.observed_at > result.available_at:
                raise ValueError("open interest became available before its event")
            dataset, unit = f"open_interest:{result.period or 'snapshot'}", instrument.base_asset
            count = result.observations
        else:
            if result.state == "applied":
                if result.effective_at > result.available_at:
                    raise ValueError("applied funding became available before settlement")
                if result.cumulative_applied is None:
                    raise ValueError("applied funding requires cumulative applied funding")
            elif result.rate_type is not None or result.cumulative_applied is not None:
                raise ValueError("announced funding cannot include settlement metadata")
            dataset, unit = f"funding:{result.state}:{result.rate_type or 'unspecified'}", "1"
            count = result.count

        if self.series.dataset != dataset or self.series.unit != unit:
            raise ValueError(
                "derivatives result does not match the declared population or input unit"
            )
        if (
            count < 1
            or count != len(result.references)
            or any(not reference.strip() for reference in result.references)
        ):
            raise ValueError("derivatives result requires one evidence reference per observation")
        if count != len(set(result.references)):
            raise ValueError("derivatives result evidence references must be unique")
        return self


type ResearchDerivativeMetrics = RatioMetrics | ObservedLiquidations
type ResearchDerivativeMetricId = Literal["long_short", "liquidations"]


def _research_series(
    instrument: PerpetualInstrument, result: ResearchDerivativeMetrics
) -> tuple[ResearchDerivativeMetricId, SeriesId]:
    metric: ResearchDerivativeMetricId
    if isinstance(result, RatioMetrics):
        metric = "long_short"
        source, dataset, unit = (
            "futures_series_v1",
            f"long_short:{result.population}:{result.period}",
            "1",
        )
    else:
        metric = "liquidations"
        source, dataset, unit = "futures_liquidations_v1", "liquidation", instrument.base_asset
    return metric, SeriesId(
        venue=instrument.venue,
        market=instrument.market,
        instrument=instrument.symbol,
        source=source,
        dataset=dataset,
        version="1",
        unit=unit,
    )


class ResearchDerivativeFeatureResult(BaseModel):
    """Record a witnessed ratio population or sampled liquidation window."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        hide_input_in_errors=True,
        revalidate_instances="always",
    )
    version: Literal["1"] = "1"
    eligibility: Literal["research_only"] = "research_only"
    metric_id: ResearchDerivativeMetricId
    metric_version: str
    series: SeriesId
    instrument: PerpetualInstrument
    percentile: Annotated[ExactDecimal, Field(ge=0, le=100)] | None = None
    result: ResearchDerivativeMetrics

    @classmethod
    def build(
        cls,
        *,
        instrument: PerpetualInstrument,
        result: ResearchDerivativeMetrics,
        percentile: Decimal | None = None,
    ) -> Self:
        metric, series = _research_series(instrument, result)
        return cls(
            metric_id=metric,
            metric_version=REGISTRY[metric].version,
            series=series,
            instrument=instrument,
            percentile=percentile,
            result=result,
        )

    @property
    def as_of(self) -> datetime:
        return self.result.as_of

    @property
    def available_at(self) -> datetime | None:
        return self.result.available_at

    @property
    def window_start(self) -> datetime | None:
        return self.result.start if isinstance(self.result, ObservedLiquidations) else None

    @property
    def window_end(self) -> datetime | None:
        return self.result.end if isinstance(self.result, ObservedLiquidations) else None

    @property
    def references(self) -> tuple[str, ...]:
        return self.result.references

    @field_validator("result")
    @classmethod
    def revalidate_result(cls, value: ResearchDerivativeMetrics) -> ResearchDerivativeMetrics:
        return type(value).model_validate(value.model_dump())

    @model_validator(mode="after")
    def consistent(self) -> Self:
        result = self.result
        metric, series = _research_series(self.instrument, result)
        if self.instrument.schema_version != 1 or result.instrument != self.instrument.symbol:
            raise ValueError("research derivatives result does not match its instrument")
        if self.metric_id != metric or self.metric_version != REGISTRY[metric].version:
            raise ValueError("research derivatives result does not match its method version")
        if self.series != series:
            raise ValueError("research derivatives result does not match its witnessed series")
        if (
            result.count < 0
            or result.count != len(result.references)
            or any(not reference.strip() for reference in result.references)
        ):
            raise ValueError("research derivatives result requires one reference per observation")
        expected_availability = self.as_of if result.count else None
        if result.available_at != expected_availability:
            raise ValueError("research derivatives availability must match its witness cutoff")
        if isinstance(result, RatioMetrics):
            if self.percentile is None:
                raise ValueError("long/short results require a percentile parameter")
            if result.population not in _RATIO_POPULATIONS or result.period not in _PERIODS:
                raise ValueError("unsupported long/short population or period")
            if not result.count or result.event_at > self.as_of:
                raise ValueError("long/short results require observations by the cutoff")
            if result.count != len(set(result.references)):
                raise ValueError("long/short evidence references must be unique")
        else:
            if self.percentile is not None:
                raise ValueError("liquidation windows use fixed percentiles")
            if not result.start < result.end <= self.as_of:
                raise ValueError("a closed liquidation window must precede the cutoff")
        return self
