"""Replay Binance USD-M mark/index basis from one local research receipt."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from quantcore.domain.futures import IndexPrice, MarkPrice
from quantcore.market_data.futures_multi_witness import FuturesMultiSeriesWitness
from quantcore.quantitative.contracts import Sample, SeriesId
from quantcore.quantitative.derivatives_basis import PriceBasis, price_basis
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureDefinition, FeatureKey

_KEY: FeatureKey = ("derivatives.price_basis", "1")
_MARK, _INDEX = "mark_price", "index_price"


def _prices(
    witness: FuturesMultiSeriesWitness, series: str, resource: str
) -> dict[datetime, tuple[datetime, Decimal]]:
    prices: dict[datetime, tuple[datetime, Decimal]] = {}
    for row in witness.population(series).variants:
        data, event, available = row.data, row.event_at, row.available_at
        if (
            not isinstance(data, (MarkPrice, IndexPrice))
            or data.kind != series
            or row.transport != "websocket"
            or row.resource != resource
        ):
            raise ValueError("unexpected mark/index source")
        if (
            not row.chronological
            or event is None
            or row.published_at != event
            or available is None
            or not event <= row.processed_at <= available <= witness.observed_at
        ):
            raise ValueError("temporally ineligible mark/index observation")
        if event in prices:
            raise ValueError("conflicting mark/index variants at one event")
        prices[event] = (row.collected_at, data.price)
    return prices


def _matched_basis(witness: FuturesMultiSeriesWitness) -> tuple[PriceBasis, ...]:
    if witness.clock_quality != "qualified":
        raise ValueError("witness clock is not qualified")
    if {child.series for child in witness.witnesses} != {_MARK, _INDEX}:
        raise ValueError("basis requires exactly the mark and index populations")
    instrument = witness.instrument
    resource = f"{instrument.symbol.lower()}@markPrice@1s"
    mark, index = (_prices(witness, series, resource) for series in (_MARK, _INDEX))
    if not mark or mark.keys() != index.keys():
        raise ValueError("mark/index populations require exact event pairing")
    if any(received != index[event][0] for event, (received, _) in mark.items()):
        raise ValueError("mark/index pair has different receive timestamps")

    def series_id(dataset: str) -> SeriesId:
        return SeriesId(
            venue=instrument.venue,
            market=instrument.market,
            instrument=instrument.symbol,
            source=f"websocket:{resource}",
            dataset=dataset,
            version="1",
            unit=f"{instrument.quote_asset}/{instrument.base_asset}",
        )

    cutoff = witness.observed_at

    def sample(dataset: str, event: datetime, value: Decimal) -> Sample:
        return Sample(
            end_at=event,
            available_at=cutoff,
            value=value,
            reference=f"{dataset}:{resource}:{event.isoformat()}:{cutoff.isoformat()}",
        )

    numerator, denominator = series_id(_MARK), series_id(_INDEX)
    return tuple(
        price_basis(
            numerator,
            denominator,
            sample(_MARK, event, mark[event][1]),
            sample(_INDEX, event, index[event][1]),
            as_of=cutoff,
            tolerance=timedelta(0),
        )
        for event in sorted(mark)
    )


def _calculate(
    witness: FuturesMultiSeriesWitness, selected: FeatureKey = _KEY
) -> tuple[PriceBasis, ...]:
    def compute(
        definition: FeatureDefinition, _upstream: tuple[tuple[PriceBasis, ...], ...]
    ) -> tuple[PriceBasis, ...]:
        if (definition.id, definition.version) != _KEY:
            raise ValueError("selected feature does not match witnessed price basis")
        return _matched_basis(witness)

    (points,) = FEATURE_REGISTRY.evaluate((selected,), compute)
    return points


class WitnessedPriceBasis(BaseModel):
    """Mark/index points available at a common local observation for research."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)
    version: Literal["1"] = "1"
    eligibility: Literal["research_only"] = "research_only"
    witness: FuturesMultiSeriesWitness
    points: Annotated[tuple[PriceBasis, ...], Field(min_length=1)]

    @classmethod
    def calculate(cls, witness: FuturesMultiSeriesWitness, *, selected: FeatureKey = _KEY) -> Self:
        checked = FuturesMultiSeriesWitness.model_validate(witness)
        return cls(witness=checked, points=_calculate(checked, selected))

    @classmethod
    def reproduce(
        cls,
        witness: FuturesMultiSeriesWitness,
        *,
        witness_sha256: str,
        points: tuple[PriceBasis, ...],
    ) -> Self:
        """Verify the reference and recalculate a previously saved set of points."""
        checked = FuturesMultiSeriesWitness.model_validate(witness)
        if checked.sha256 != witness_sha256:
            raise ValueError("price basis witness identity does not match")
        return cls(witness=checked, points=points)

    @field_validator("points")
    @classmethod
    def revalidate_points(cls, points: tuple[PriceBasis, ...]) -> tuple[PriceBasis, ...]:
        return tuple(
            PriceBasis.model_validate(point.model_dump(warnings=False)) for point in points
        )

    @model_validator(mode="after")
    def verify_reproduction(self) -> Self:
        if self.points != _calculate(self.witness):
            raise ValueError("price basis does not reproduce from the witnessed populations")
        return self
