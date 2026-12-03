"""Synthetic sampled liquidations, duplicates and unobserved windows."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_derivatives_oi import START, row

from quantcore.domain.futures import FuturesObservation
from quantcore.quantitative.derivatives_liquidations import (
    liquidation_volume_ratio,
    liquidation_window_statistics,
    observed_liquidations,
)

pytestmark = pytest.mark.synthetic


def liquidation():
    base = row("1", 1, 2).model_dump()
    base.update(transport="websocket", published_at=base["event_at"])
    base["data"] = {
        "kind": "liquidation",
        "order_side": "SELL",
        "order_type": "LIMIT",
        "time_in_force": "IOC",
        "order_status": "PARTIALLY_FILLED",
        "base_quantity": "4",
        "order_price": "10",
        "average_price": "12",
        "last_filled_base": "1",
        "filled_base": "2",
    }
    return FuturesObservation.model_validate(base)


def test_sampled_liquidation_is_deduplicated_and_keeps_fill_semantics():
    event = liquidation()
    alternate = event.model_dump()
    alternate["data"]["filled_base"] = Decimal("2.00")
    result = observed_liquidations(
        [event, event, FuturesObservation.model_validate(alternate)],
        start=START,
        end=START + timedelta(seconds=3),
        as_of=START + timedelta(seconds=4),
    )
    assert (
        result.count,
        result.sell_original_base,
        result.sell_last_fill_base,
        result.sell_executed_base,
        result.estimated_quote_notional,
    ) == (1, 4, 1, 2, 24)
    assert result.coverage == "sampled" and result.p50_executed_base == Decimal(2)
    assert result.price_concentration[0].price == 12
    assert result.price_concentration[0].share == 1
    ratio = liquidation_volume_ratio(
        result,
        traded_quote_volume=Decimal("48"),
        volume_instrument="BTCUSDT",
        volume_start=START,
        volume_end=START + timedelta(seconds=3),
        volume_available_at=START + timedelta(seconds=4),
        volume_reference="synthetic",
    )
    assert ratio.ratio == Decimal("0.5")
    with pytest.raises(ValueError, match="match"):
        liquidation_volume_ratio(
            result,
            traded_quote_volume=Decimal("48"),
            volume_instrument="ETHUSDT",
            volume_start=START,
            volume_end=START + timedelta(seconds=3),
            volume_available_at=START + timedelta(seconds=4),
            volume_reference="synthetic",
        )
    empty = observed_liquidations(
        [event],
        start=START + timedelta(seconds=3),
        end=START + timedelta(seconds=4),
        as_of=START + timedelta(seconds=4),
    )
    assert empty.count == 0 and empty.sell_executed_base is None


def test_window_statistics_reject_silent_or_overlapping_windows():
    event = liquidation()
    cutoff = START + timedelta(seconds=10)
    first = observed_liquidations(
        [event], start=START, end=START + timedelta(seconds=3), as_of=cutoff
    )
    assert first.unpriced_executed_base == 0
    assert liquidation_window_statistics((first,), percentile=Decimal(50)).mean_count == 1
    silent = observed_liquidations(
        [event], start=START + timedelta(seconds=3), end=START + timedelta(seconds=6), as_of=cutoff
    )
    with pytest.raises(ValueError, match="nonempty"):
        liquidation_window_statistics((first, silent), percentile=Decimal(50))
    with pytest.raises(ValueError, match="nonoverlapping"):
        liquidation_window_statistics((first, first), percentile=Decimal(50))
