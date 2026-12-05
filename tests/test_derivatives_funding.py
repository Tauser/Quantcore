"""Synthetic funding cutoffs and population checks."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantcore.domain.futures import FuturesObservation
from quantcore.quantitative.derivatives_funding import funding_metrics

pytestmark = pytest.mark.synthetic
START = datetime(2026, 1, 1, tzinfo=UTC)


def row(rate, second, receipt, *, state="applied"):
    event = START + timedelta(seconds=second)
    return FuturesObservation.model_validate(
        {
            "instrument": {
                "symbol": "BTCUSDT",
                "base_asset": "BTC",
                "quote_asset": "USDT",
                "margin_asset": "USDT",
            },
            "transport": "rest" if state == "applied" else "websocket",
            "resource": "synthetic",
            "event_at": event,
            "published_at": None if state == "applied" else event,
            "collected_at": event,
            "processed_at": event,
            "temporal_status": "qualified",
            "available_at": event,
            "committed_at": START + timedelta(seconds=receipt),
            "data": {"kind": "funding", "state": state, "effective_at": event, "rate": rate},
        }
    )


def test_applied_statistics_and_cutoff():
    rows = [row("-0.01", 1, 2), row("0.02", 3, 4), row("0.03", 5, 9)]
    result = funding_metrics(rows, as_of=START + timedelta(seconds=4), percentile=Decimal(50))
    assert (result.rate, result.delta, result.mean, result.cumulative_applied) == (
        Decimal("0.02"),
        Decimal("0.03"),
        Decimal("0.005"),
        Decimal("0.01"),
    )
    assert result.std_population == Decimal("0.015") and result.consecutive_sign == 1


def test_announcements_and_conflicts_are_distinct():
    cutoff = START + timedelta(seconds=10)
    assert (
        funding_metrics(
            [row("0", 1, 2, state="announced")], as_of=cutoff, percentile=Decimal(50)
        ).cumulative_applied
        is None
    )
    with pytest.raises(ValueError, match="mix"):
        funding_metrics(
            [row("0", 1, 2), row("0", 3, 4, state="announced")],
            as_of=cutoff,
            percentile=Decimal(50),
        )
    with pytest.raises(ValueError, match="conflicting"):
        funding_metrics([row("0", 1, 2), row("1", 1, 3)], as_of=cutoff, percentile=Decimal(50))
