"""Sampled liquidation snapshots, without inferring unobserved liquidations."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Literal, cast

from pydantic import TypeAdapter

from quantcore.domain.futures import FuturesContract, FuturesObservation, Liquidation
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction, calculate

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class LiquidationPriceConcentration(FuturesContract):
    price: ExactDecimal
    observed_base: ExactDecimal
    share: ExactDecimal


class ObservedLiquidations(FuturesContract):
    coverage: Literal["sampled"] = "sampled"
    instrument: str
    start: UTCTimestamp
    end: UTCTimestamp
    as_of: UTCTimestamp
    count: int
    available_at: UTCTimestamp | None
    buy_original_base: ExactDecimal | None
    sell_original_base: ExactDecimal | None
    buy_last_fill_base: ExactDecimal | None
    sell_last_fill_base: ExactDecimal | None
    buy_executed_base: ExactDecimal | None
    sell_executed_base: ExactDecimal | None
    estimated_quote_notional: ExactDecimal | None
    mean_executed_base: ExactDecimal | None
    p50_executed_base: ExactDecimal | None
    p95_executed_base: ExactDecimal | None
    zscore_executed_base: ExactDecimal | None
    minimum_execution_price: ExactDecimal | None
    maximum_execution_price: ExactDecimal | None
    price_concentration: tuple[LiquidationPriceConcentration, ...]
    unpriced_executed_base: ExactDecimal | None
    observed_per_second: ExactDecimal | None
    references: tuple[str, ...]


class LiquidationWindowStatistics(FuturesContract):
    windows: tuple[ObservedLiquidations, ...]
    mean_count: ExactDecimal
    latest_count_zscore: ExactDecimal | None
    count_percentile: ExactDecimal


def liquidation_window_statistics(
    windows: tuple[ObservedLiquidations, ...], *, percentile: Decimal
) -> LiquidationWindowStatistics:
    """Summarize explicit sampled windows without interpreting silence as zero activity."""
    if not windows:
        raise ValueError("liquidation windows are required")
    first = windows[0]
    if any(
        window.instrument != first.instrument
        or window.as_of != first.as_of
        or not window.count
        or window.estimated_quote_notional is None
        for window in windows
    ) or any(right.start < left.end for left, right in zip(windows, windows[1:], strict=False)):
        raise ValueError("windows must be nonempty, ordered, nonoverlapping and comparable")
    counts = tuple(Decimal(window.count) for window in windows)
    try:
        zscore = calculate("zscore", counts)
    except ValueError:
        zscore = None
    return LiquidationWindowStatistics(
        windows=windows,
        mean_count=calculate("mean", counts),
        latest_count_zscore=zscore,
        count_percentile=calculate("percentile", counts, percentile=percentile),
    )


class LiquidationVolumeRatio(FuturesContract):
    liquidation: ObservedLiquidations
    traded_quote_volume: ExactDecimal
    volume_reference: str
    ratio: ExactDecimal | None


def liquidation_volume_ratio(
    liquidation: ObservedLiquidations,
    *,
    traded_quote_volume: Decimal,
    volume_instrument: str,
    volume_start: datetime,
    volume_end: datetime,
    volume_available_at: datetime,
    volume_reference: str,
) -> LiquidationVolumeRatio:
    start, end, available = (
        _STAMP.validate_python(value) for value in (volume_start, volume_end, volume_available_at)
    )
    volume = _fraction(traded_quote_volume)
    if (
        volume_instrument != liquidation.instrument
        or start != liquidation.start
        or end != liquidation.end
        or available > liquidation.as_of
        or available < end
        or not volume_reference.strip()
        or volume < 0
    ):
        raise ValueError("volume must match the instrument, window and causal cutoff")
    value = liquidation.estimated_quote_notional
    return LiquidationVolumeRatio(
        liquidation=liquidation,
        traded_quote_volume=traded_quote_volume,
        volume_reference=volume_reference,
        ratio=_decimal(_fraction(value) / volume) if value is not None and volume else None,
    )


def observed_liquidations(
    observations: Iterable[FuturesObservation], *, start: datetime, end: datetime, as_of: datetime
) -> ObservedLiquidations:
    start, end, cutoff = (_STAMP.validate_python(x) for x in (start, end, as_of))
    if not start < end <= cutoff:
        raise ValueError("a closed liquidation window must precede the cutoff")
    rows = tuple(observations)
    if not rows or any(not isinstance(row.data, Liquidation) for row in rows):
        raise ValueError("liquidation observations and instrument are required")
    instrument = rows[0].instrument
    visible: dict[tuple[datetime, tuple[object, ...]], FuturesObservation] = {}
    for row in rows:
        if row.instrument != instrument:
            raise ValueError("liquidations cannot mix instruments")
        if row.committed_at is None or row.committed_at > cutoff or row.event_at is None:
            continue
        if start <= row.event_at < end:
            key = (row.event_at, tuple(row.data.model_dump().values()))
            old = visible.get(key)
            if old is None or row.committed_at < cast(datetime, old.committed_at):
                visible[key] = row
    selected = tuple(visible.values())
    data = tuple(cast(Liquidation, row.data) for row in selected)
    duration = (end - start) // timedelta(microseconds=1)

    def total(side: str, field: str) -> Decimal:
        return _decimal(
            sum(
                (_fraction(getattr(item, field)) for item in data if item.order_side == side),
                Fraction(0),
            )
        )

    amounts = tuple(item.filled_base for item in data)
    prices = tuple(item.average_price for item in data if item.filled_base and item.average_price)
    price_groups: dict[Decimal, Fraction] = defaultdict(Fraction)
    for item in data:
        if item.filled_base and item.average_price:
            price_groups[item.average_price] += _fraction(item.filled_base)
    known_total = sum(price_groups.values(), Fraction(0))
    concentration = tuple(
        LiquidationPriceConcentration(
            price=price, observed_base=_decimal(amount), share=_decimal(amount / known_total)
        )
        for price, amount in sorted(price_groups.items())
    )
    try:
        zscore = calculate("zscore", amounts)
    except ValueError:
        zscore = None
    # A positive cumulative fill with an unavailable average price has no notional.
    notional = None
    if data and all(not item.filled_base or item.average_price for item in data):
        notional = _decimal(
            sum(
                (_fraction(item.filled_base) * _fraction(item.average_price) for item in data),
                Fraction(0),
            )
        )
    return ObservedLiquidations(
        instrument=instrument.symbol,
        start=start,
        end=end,
        as_of=cutoff,
        count=len(data),
        available_at=max((cast(datetime, row.committed_at) for row in selected), default=None),
        buy_original_base=total("BUY", "base_quantity") if data else None,
        sell_original_base=total("SELL", "base_quantity") if data else None,
        buy_last_fill_base=total("BUY", "last_filled_base") if data else None,
        sell_last_fill_base=total("SELL", "last_filled_base") if data else None,
        buy_executed_base=total("BUY", "filled_base") if data else None,
        sell_executed_base=total("SELL", "filled_base") if data else None,
        estimated_quote_notional=notional,
        mean_executed_base=calculate("mean", amounts) if data else None,
        p50_executed_base=calculate("median", amounts) if data else None,
        p95_executed_base=calculate("percentile", amounts, percentile=Decimal(95))
        if data
        else None,
        zscore_executed_base=zscore,
        minimum_execution_price=min(prices) if prices else None,
        maximum_execution_price=max(prices) if prices else None,
        price_concentration=concentration,
        unpriced_executed_base=_decimal(
            sum(
                (_fraction(item.filled_base) for item in data if not item.average_price),
                Fraction(0),
            )
        )
        if data
        else None,
        observed_per_second=_decimal(Fraction(len(data) * 1_000_000, duration)) if data else None,
        references=tuple(
            f"{row.resource}:{cast(datetime, row.event_at).isoformat()}:"
            f"{cast(datetime, row.committed_at).isoformat()}"
            for row in selected
        ),
    )
