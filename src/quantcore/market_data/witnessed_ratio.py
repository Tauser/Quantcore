"""Evaluate one public long/short population from a local USD-M witness."""

from decimal import Decimal
from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from quantcore.domain.futures import LongShortRatio, MetricPeriod
from quantcore.domain.ohlcv import ExactDecimal
from quantcore.market_data.binance_futures import RATIOS
from quantcore.market_data.futures_witness import FuturesSeriesWitness
from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore
from quantcore.quantitative.derivatives_ratios import RatioMetrics, ratio_metrics
from quantcore.quantitative.feature_bundle import DerivativeReceiptReference
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureDefinition, FeatureKey

_KEY = ("derivatives.long_short", "1")
_PERIODS = get_args(MetricPeriod)
_RESOURCES = {population: resource for resource, population in RATIOS.items()}


def _calculate(
    witness: FuturesSeriesWitness, percentile: Decimal, selected: FeatureKey = _KEY
) -> RatioMetrics:
    def compute(definition: FeatureDefinition, _upstream: tuple[RatioMetrics, ...]) -> RatioMetrics:
        if (definition.id, definition.version) != _KEY:
            raise ValueError("selected feature does not match the witnessed long/short method")
        kind, _, scope = witness.series.partition(":")
        population, _, period = scope.partition(":")
        resource = _RESOURCES.get(population)
        if kind != "long_short" or resource is None or period not in _PERIODS:
            raise ValueError("unsupported witnessed long/short population or period")
        rows = witness.observations_at(witness.observed_at)
        if not rows:
            raise ValueError("witness contains no observed long/short values")
        for row in rows:
            event, available = row.event_at, row.available_at
            if (
                not row.chronological
                or event is None
                or available is None
                or not event <= row.processed_at <= available <= witness.observed_at
            ):
                raise ValueError("witness contains temporally ineligible long/short observations")
            if (
                not isinstance(row.data, LongShortRatio)
                or (row.data.population, row.data.period) != (population, period)
                or row.transport != "rest"
                or row.resource != resource
            ):
                raise ValueError("unexpected long/short population or source")
        return ratio_metrics(rows, as_of=witness.observed_at, percentile=percentile)

    (result,) = FEATURE_REGISTRY.evaluate((selected,), compute)
    return result


class WitnessedRatio(BaseModel):
    """Reproducible research metrics for one witnessed ratio population."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)
    version: Literal["1"] = "1"
    eligibility: Literal["research_only"] = "research_only"
    witness: FuturesSeriesWitness
    percentile: Annotated[ExactDecimal, Field(ge=0, le=100)]
    result: RatioMetrics

    @classmethod
    def calculate(
        cls, witness: FuturesSeriesWitness, *, percentile: Decimal, selected: FeatureKey = _KEY
    ) -> Self:
        return cls(
            witness=witness,
            percentile=percentile,
            result=_calculate(witness, percentile, selected),
        )

    def receipt(self) -> DerivativeReceiptReference:
        checked = type(self).model_validate(self.model_dump())
        return DerivativeReceiptReference(witness_sha256=checked.witness.sha256)

    @classmethod
    def reproduce(
        cls,
        receipt: DerivativeReceiptReference,
        store: SQLiteFuturesWitnessStore,
        *,
        percentile: Decimal,
        result: RatioMetrics,
    ) -> Self:
        checked = DerivativeReceiptReference.model_validate(receipt.model_dump())
        witness = store.get(checked.witness_sha256)
        if witness is None:
            raise ValueError("referenced witness was not found")
        return cls(witness=witness, percentile=percentile, result=result)

    @field_validator("result")
    @classmethod
    def revalidate_result(cls, result: RatioMetrics) -> RatioMetrics:
        return RatioMetrics.model_validate(result.model_dump())

    @model_validator(mode="after")
    def verify_reproduction(self) -> Self:
        if self.result != _calculate(self.witness, self.percentile):
            raise ValueError("long/short result does not reproduce from the witnessed variants")
        return self
