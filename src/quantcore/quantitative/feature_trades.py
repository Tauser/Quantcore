"""Selected trade features over shared point-in-time observations."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from types import NoneType

from quantcore.domain.microstructure import MicroInstrument, MicroObservation, TradeKind
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureDefinition, FeatureKey
from quantcore.quantitative.orderflow_cvd import CumulativeVolumeDelta, cumulative_volume_delta
from quantcore.quantitative.orderflow_profile import VolumeProfileResult, volume_profile
from quantcore.quantitative.orderflow_trades import (
    TradeFlowResult,
    TradeSelection,
    select_trades,
    trade_flow_from_selection,
)


@dataclass(frozen=True, slots=True)
class CVDParameters:
    reset_every: timedelta | None


@dataclass(frozen=True, slots=True)
class VolumeProfileParameters:
    tick_size: Decimal
    ticks_per_bin: int
    value_area_fraction: Decimal


type TradeFeatureParameters = CVDParameters | VolumeProfileParameters | None
type TradeFeatureResult = TradeFlowResult | CumulativeVolumeDelta | VolumeProfileResult

_PARAMETER_TYPES: Mapping[FeatureKey, type[TradeFeatureParameters]] = {
    ("orderflow.trade_flow", "1"): NoneType,
    ("orderflow.cumulative_volume_delta", "1"): CVDParameters,
    ("orderflow.volume_profile", "1"): VolumeProfileParameters,
}


def evaluate_trade_features_as_of(
    selected: Mapping[FeatureKey, TradeFeatureParameters],
    observations: Iterable[MicroObservation],
    *,
    instrument: MicroInstrument,
    feed: TradeKind,
    start: datetime,
    end: datetime,
    as_of: datetime,
) -> tuple[TradeFeatureResult, ...]:
    """Compute exact feature versions in selection order on one observed trade population.

    Pass all relevant qualified variants available from the source. Coverage remains partial.
    The selection and all calculations are repeated on each call, including at revised cutoffs.
    """
    parameters = dict(selected)
    for key, config in parameters.items():
        parameter_type = _PARAMETER_TYPES.get(key)
        if parameter_type is None:
            if key not in FEATURE_REGISTRY.definitions:
                raise ValueError(f"unknown feature version: {key}")
            raise ValueError("select trade feature definitions with implemented versions")
        if not isinstance(config, parameter_type):
            raise ValueError(f"invalid parameter type for {key[0]}")

    selection: TradeSelection | None = None

    def compute(
        definition: FeatureDefinition, upstream: tuple[TradeFeatureResult, ...]
    ) -> TradeFeatureResult:
        nonlocal selection
        key = definition.id, definition.version
        if upstream or key not in parameters:
            raise ValueError("trade features require directly selected observations")
        config = parameters[key]
        if selection is None:
            selection = select_trades(
                observations, instrument=instrument, feed=feed, start=start, end=end, as_of=as_of
            )
        if isinstance(config, CVDParameters):
            return cumulative_volume_delta(selection, reset_every=config.reset_every)
        if isinstance(config, VolumeProfileParameters):
            return volume_profile(
                selection,
                tick_size=config.tick_size,
                ticks_per_bin=config.ticks_per_bin,
                value_area_fraction=config.value_area_fraction,
            )
        return trade_flow_from_selection(selection)

    return FEATURE_REGISTRY.evaluate(tuple(parameters), compute)
