"""Synthetic open-interest point-in-time contract checks."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantcore.domain.futures import FuturesObservation
from quantcore.quantitative.derivatives_oi import open_interest_metrics

pytestmark = pytest.mark.synthetic
START = datetime(2026, 1, 1, tzinfo=UTC)


def row(value, second, release, *, symbol="BTCUSDT", period="5m"):
    event = START + timedelta(seconds=second)
    return FuturesObservation.model_validate(
        {
            "instrument": {
                "symbol": symbol,
                "base_asset": "BTC",
                "quote_asset": "USDT",
                "margin_asset": "USDT",
            },
            "transport": "rest",
            "resource": "synthetic",
            "event_at": event,
            "published_at": None,
            "collected_at": event,
            "processed_at": event,
            "temporal_status": "qualified",
            "available_at": event,
            "committed_at": START + timedelta(seconds=release),
            "data": {"kind": "open_interest", "period": period, "base_quantity": value},
        }
    )


def test_open_interest_is_point_in_time_and_exact():
    rows = [row("2", 1, 2), row("4", 3, 4), row("8", 5, 10)]
    result = open_interest_metrics(rows, as_of=START + timedelta(seconds=4), percentile=Decimal(50))
    assert (result.base_quantity, result.change_base, result.change_percent) == (4, 2, 100)
    assert (result.mean_base, result.percentile, result.cumulative_change_base) == (3, 3, 2)
    assert result.published_quote_notional is None and result.observations == 2
    assert len(result.references) == 2


def test_conflict_and_zero_denominator():
    cutoff = START + timedelta(seconds=10)
    zero = open_interest_metrics(
        [row("0", 1, 2), row("2", 3, 4)], as_of=cutoff, percentile=Decimal(50)
    )
    assert zero.change_percent is None
    with pytest.raises(ValueError, match="conflicting"):
        open_interest_metrics(
            [row("1", 1, 2), row("2", 1, 3)], as_of=cutoff, percentile=Decimal(50)
        )
    with pytest.raises(ValueError, match="mix instruments"):
        open_interest_metrics(
            [row("1", 1, 2), row("2", 3, 4, period="15m")], as_of=cutoff, percentile=Decimal(50)
        )
