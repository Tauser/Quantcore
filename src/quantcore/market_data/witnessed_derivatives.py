"""Recalculate OI and funding from one witnessed local USD-M population."""

from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from quantcore.domain.futures import FundingRate, OpenInterest
from quantcore.market_data.binance_futures import FUNDING, OPEN_INTEREST, OPEN_INTEREST_HISTORY
from quantcore.market_data.futures_witness import FuturesSeriesWitness
from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore
from quantcore.market_data.witness_clock_bounds import WitnessClockBounds
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.derivatives_funding import FundingMetrics, funding_metrics
from quantcore.quantitative.derivatives_oi import OpenInterestMetrics, open_interest_metrics
from quantcore.quantitative.feature_bundle import DerivativeReceiptReference, FeatureBundleEntry
from quantcore.quantitative.feature_derivative_result import DerivativeFeatureResult
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureDefinition, FeatureKey


def _calculate(
    witness: FuturesSeriesWitness, percentile: Decimal, selected: FeatureKey | None = None
) -> DerivativeFeatureResult:
    population = witness.series.partition(":")[0]
    if population not in ("open_interest", "funding"):
        raise ValueError("unsupported witnessed derivatives population")
    key = selected if selected is not None else (f"derivatives.{population}", "1")

    def compute(
        definition: FeatureDefinition, _upstream: tuple[DerivativeFeatureResult, ...]
    ) -> DerivativeFeatureResult:
        if definition.version != "1" or definition.id != f"derivatives.{population}":
            raise ValueError("selected derivative does not match the witness population")
        return _from_rows(witness, percentile, population)

    (result,) = FEATURE_REGISTRY.evaluate((key,), compute)
    return result


def _from_rows(
    witness: FuturesSeriesWitness, percentile: Decimal, population: str
) -> DerivativeFeatureResult:
    rows = witness.observations_at(witness.observed_at)
    if not rows:
        raise ValueError("witness contains no observed derivatives")
    if any(
        not row.chronological
        or row.event_at is None
        or row.available_at is None
        or not row.event_at <= row.processed_at <= row.available_at <= witness.observed_at
        for row in rows
    ):
        raise ValueError("witness contains temporally ineligible observations")
    instrument = witness.instrument
    native: OpenInterestMetrics | FundingMetrics
    if population == "open_interest":
        if any(
            not isinstance(row.data, OpenInterest)
            or row.transport != "rest"
            or row.resource != (OPEN_INTEREST if row.data.period is None else OPEN_INTEREST_HISTORY)
            for row in rows
        ):
            raise ValueError("unexpected open interest source")
        native = open_interest_metrics(rows, as_of=witness.observed_at, percentile=percentile)
        unit = instrument.base_asset
    else:
        if any(
            not isinstance(row.data, FundingRate)
            or (
                row.data.state == "applied"
                and (
                    row.resource != FUNDING
                    or row.transport != "rest"
                    or row.event_at != row.data.effective_at
                )
            )
            or (
                row.data.state == "announced"
                and (
                    row.resource != f"{instrument.symbol.lower()}@markPrice@1s"
                    or row.transport != "websocket"
                    or row.published_at != row.event_at
                    or row.event_at is None
                    or row.event_at >= row.data.effective_at
                )
            )
            for row in rows
        ):
            raise ValueError("unexpected funding source")
        native = funding_metrics(rows, as_of=witness.observed_at, percentile=percentile)
        unit = "1"
    series = SeriesId(
        venue=instrument.venue,
        market=instrument.market,
        instrument=instrument.symbol,
        source="futures_series_v1",
        dataset=witness.series,
        version="1",
        unit=unit,
    )
    return DerivativeFeatureResult.build(
        series=series, instrument=instrument, percentile=percentile, result=native
    )


class WitnessedDerivative(BaseModel):
    """A reproducible local calculation, pending clock uncertainty qualification."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    eligibility: Literal["research_only"] = "research_only"
    witness: FuturesSeriesWitness
    feature: DerivativeFeatureResult

    @classmethod
    def calculate(
        cls,
        witness: FuturesSeriesWitness,
        *,
        percentile: Decimal,
        selected: FeatureKey | None = None,
    ) -> Self:
        return cls(witness=witness, feature=_calculate(witness, percentile, selected))

    def bundle_entry(self) -> FeatureBundleEntry:
        checked = type(self).model_validate(self.model_dump())
        return FeatureBundleEntry(
            timeframe=None,
            receipt=DerivativeReceiptReference(witness_sha256=checked.witness.sha256),
            result=checked.feature,
        )

    @classmethod
    def reproduce_entry(cls, entry: FeatureBundleEntry, store: SQLiteFuturesWitnessStore) -> Self:
        checked = FeatureBundleEntry.model_validate(entry.model_dump())
        if checked.receipt is None or not isinstance(checked.result, DerivativeFeatureResult):
            raise ValueError("derivative replay requires a referenced witness")
        witness = store.get(checked.receipt.witness_sha256)
        if witness is None:
            raise ValueError("referenced witness was not found")
        return cls(witness=witness, feature=checked.result)

    @model_validator(mode="after")
    def verify_reproduction(self) -> Self:
        if self.feature != _calculate(self.witness, self.feature.percentile):
            raise ValueError("feature does not reproduce from the witnessed variants")
        return self


class ClockBoundedDerivative(BaseModel):
    """Bind research results to declared conditional bounds, without certifying them."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    eligibility: Literal["research_only"] = "research_only"
    calculation: WitnessedDerivative
    bounds: WitnessClockBounds

    @model_validator(mode="after")
    def verify_binding(self) -> Self:
        calculation = WitnessedDerivative.model_validate(self.calculation.model_dump())
        witness = calculation.witness
        checked = WitnessClockBounds.from_declaration(
            witness,
            offset_ms=self.bounds.offset_ms,
            uncertainty_ms=self.bounds.uncertainty_ms,
            drift_bound_ms=self.bounds.drift_bound_ms,
        )
        if self.bounds != checked:
            raise ValueError("clock bounds do not match the calculation witness")
        return self
