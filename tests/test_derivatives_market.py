"""Synthetic open-interest notional and volume-ratio tests."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_derivatives_oi import START, row

from quantcore.domain.futures import FuturesObservation
from quantcore.quantitative.derivatives_market import (
    open_interest_notional,
    volume_over_open_interest,
)

pytestmark = pytest.mark.synthetic


def test_open_interest_notional_is_explicitly_derived_and_causal():
    oi = row("3", 4, 5)
    raw = row("1", 3, 4).model_dump()
    raw["data"] = {"kind": "mark_price", "price": "12"}
    price = FuturesObservation.model_validate(raw)
    result = open_interest_notional(
        oi, price, as_of=START + timedelta(seconds=5), tolerance=timedelta(seconds=1)
    )
    assert result.derived_quote_notional == 36 and result.published_quote_notional is None
    assert result.price_kind == "mark_price"
    with pytest.raises(ValueError, match="forward"):
        open_interest_notional(
            oi, price, as_of=START + timedelta(seconds=5), tolerance=timedelta(0)
        )
    assert volume_over_open_interest(Decimal("18"), Decimal("36")) == Decimal("0.5")
    assert volume_over_open_interest(Decimal("18"), Decimal(0)) is None
