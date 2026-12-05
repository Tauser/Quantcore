"""Replay sampled USD-M liquidation windows from a local witness."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from quantcore.domain.futures import Liquidation
from quantcore.market_data.futures_witness import FuturesSeriesWitness
from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore
from quantcore.quantitative.derivatives_liquidations import (
    ObservedLiquidations,
    observed_liquidations,
)
from quantcore.quantitative.feature_bundle import DerivativeReceiptReference, FeatureBundleEntry
from quantcore.quantitative.feature_derivative_result import ResearchDerivativeFeatureResult
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureDefinition, FeatureKey

_FEATURE: FeatureKey = ("derivatives.liquidations", "1")


def _calculate(
    witness: FuturesSeriesWitness, *, start: datetime, end: datetime
) -> ObservedLiquidations:
    if witness.series != "liquidation":
        raise ValueError("liquidation replay requires a liquidation witness")
    rows = witness.observations_at(witness.observed_at)
    if not rows:
        raise ValueError("liquidation witness contains no observed snapshots")
    resource = f"{witness.instrument.symbol.lower()}@forceOrder"
    if any(
        not isinstance(row.data, Liquidation)
        or row.transport != "websocket"
        or row.resource != resource
        for row in rows
    ):
        raise ValueError("unexpected liquidation source")
    if any(
        not row.chronological
        or row.event_at is None
        or row.available_at is None
        or not row.event_at <= row.processed_at <= row.available_at <= witness.observed_at
        for row in rows
    ):
        raise ValueError("liquidation witness contains temporally ineligible observations")
    return observed_liquidations(rows, start=start, end=end, as_of=witness.observed_at)


class WitnessedLiquidations(BaseModel):
    """Bind a closed sampled window to the witness cutoff for research replay."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    version: Literal["1"] = "1"
    eligibility: Literal["research_only"] = "research_only"
    witness: FuturesSeriesWitness
    feature: ObservedLiquidations

    @classmethod
    def calculate(
        cls,
        witness: FuturesSeriesWitness,
        *,
        start: datetime,
        end: datetime,
        selected: FeatureKey = _FEATURE,
    ) -> Self:
        def compute(
            definition: FeatureDefinition, _upstream: tuple[ObservedLiquidations, ...]
        ) -> ObservedLiquidations:
            if (definition.id, definition.version) != _FEATURE:
                raise ValueError("selected derivative does not match the liquidation population")
            return _calculate(witness, start=start, end=end)

        (feature,) = FEATURE_REGISTRY.evaluate((selected,), compute)
        return cls(witness=witness, feature=feature)

    def bundle_entry(self) -> FeatureBundleEntry:
        checked = type(self).model_validate(self.model_dump())
        return FeatureBundleEntry(
            timeframe=None,
            receipt=DerivativeReceiptReference(witness_sha256=checked.witness.sha256),
            result=ResearchDerivativeFeatureResult.build(
                instrument=checked.witness.instrument, result=checked.feature
            ),
        )

    @classmethod
    def reproduce_entry(cls, entry: FeatureBundleEntry, store: SQLiteFuturesWitnessStore) -> Self:
        checked = FeatureBundleEntry.model_validate(entry.model_dump())
        feature = checked.result
        if (
            checked.receipt is None
            or not isinstance(feature, ResearchDerivativeFeatureResult)
            or not isinstance(feature.result, ObservedLiquidations)
        ):
            raise ValueError("liquidation replay requires a referenced liquidation result")
        replay = cls.reproduce(checked.receipt.witness_sha256, feature=feature.result, store=store)
        if replay.witness.instrument != feature.instrument:
            raise ValueError("liquidation entry instrument does not match the witness")
        return replay

    @classmethod
    def reproduce(
        cls,
        witness_sha256: str,
        *,
        feature: ObservedLiquidations,
        store: SQLiteFuturesWitnessStore,
    ) -> Self:
        """Load the referenced witness and verify a previously calculated window."""
        witness = store.get(witness_sha256)
        if witness is None:
            raise ValueError("referenced liquidation witness was not found")
        return cls(witness=witness, feature=feature)

    @model_validator(mode="after")
    def verify_reproduction(self) -> Self:
        feature = ObservedLiquidations.model_validate(self.feature.model_dump())
        if feature != _calculate(self.witness, start=feature.start, end=feature.end):
            raise ValueError("liquidation feature does not reproduce from the witnessed variants")
        return self
