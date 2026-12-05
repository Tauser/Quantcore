"""Manual references and boundary cases for the momentum and volume catalog."""

from decimal import Decimal, localcontext

import pytest
from test_indicators import SERIES, START, STEP, bar, values

from quantcore.quantitative.indicators import IndicatorWindow, evaluate_indicators

pytestmark = pytest.mark.synthetic


def _replay(name, bars, params):
    window = IndicatorWindow(name, SERIES, STEP, parameters=params, base_unit="SYN")
    incremental = [window.advance(row, as_of=row.end_at) for row in bars]
    batch = list(
        evaluate_indicators(
            name,
            SERIES,
            STEP,
            ((row, row.end_at) for row in bars),
            parameters=params,
            base_unit="SYN",
        )
    )
    assert incremental == batch
    return batch


def _near(actual, numerator, denominator):
    with localcontext() as ctx:
        ctx.prec = 65
        assert abs(actual - Decimal(numerator) / denominator) < Decimal("1e-44")


@pytest.mark.parametrize(
    ("name", "params", "first_valid", "component", "fraction"),
    [
        ("rsi", {"period": 2}, 3, "value", (2400, 29)),
        ("roc", {"period": 2}, 3, "value", (50, 7)),
        ("momentum", {"period": 2}, 3, "value", (1, 1)),
        ("stochastic", {"period": 2, "signal": 2}, 3, "d", (50, 1)),
        ("stoch_rsi", {"period": 2, "range_period": 2, "signal": 2}, 5, "d", (50, 1)),
        ("mfi", {"period": 2}, 3, "value", (375, 7)),
        ("cci", {"period": 3}, 3, "value", (100, 1)),
        ("williams_r", {"period": 2}, 2, "value", (0, 1)),
        ("trix", {"period": 1}, 2, "value", (200, 13)),
    ],
)
def test_momentum_manual_references(name, params, first_valid, component, fraction):
    rows = [
        bar(index, close).model_copy(update={"base_volume": Decimal(1)})
        for index, close in enumerate((10, 12, 11, 14, 13, 15))
    ]
    results = _replay(name, rows, params)
    assert {out.quality for out in results[: first_valid - 1]} == {"warm_up"}
    assert results[first_valid - 1].quality == "valid"
    _near(values(results[-1])[component], *fraction)


@pytest.mark.parametrize(
    ("name", "params"),
    [
        ("rsi", {"period": 2}),
        ("stochastic", {"period": 2, "signal": 1}),
        ("stoch_rsi", {"period": 2, "range_period": 2, "signal": 1}),
        ("mfi", {"period": 2}),
        ("cci", {"period": 3}),
        ("williams_r", {"period": 2}),
        ("cmf", {"period": 2}),
        ("rvol", {"period": 2}),
        ("rolling_vwap", {"period": 2, "approximate": 1}),
    ],
)
def test_zero_denominator_abstains(name, params):
    result = _replay(name, [bar(i, 10) for i in range(4)], params)[-1]
    assert (result.quality, result.values) == ("domain", ())


@pytest.fixture
def volume_rows():
    return [
        type(row).model_validate(
            row.model_dump()
            | {
                "low": row.close - 4,
                "base_volume": Decimal(volume),
                "quote_volume": row.close * volume,
            }
        )
        for row, volume in zip((bar(0, 10), bar(1, 20), bar(2, 15)), (2, 3, 4), strict=True)
    ]


@pytest.mark.parametrize(
    ("name", "params", "fraction", "unit"),
    [
        ("obv", {}, (-1, 1), "SYN"),
        ("vpt", {}, (2, 1), "SYN"),
        ("ad_line", {}, (9, 1), "SYN"),
        ("chaikin_oscillator", {"fast": 1, "slow": 2}, (11, 6), "SYN"),
        ("volume_sma", {"period": 2}, (7, 2), "SYN"),
        ("volume_ema", {"period": 2}, (7, 2), "SYN"),
        ("rvol", {"period": 2}, (8, 5), "1"),
        ("cmf", {"period": 2}, (1, 1), "1"),
        ("rolling_vwap", {"period": 2}, (120, 7), "USD"),
        ("session_vwap", {}, (140, 9), "USD"),
        (
            "anchored_vwap",
            {"anchor_epoch_seconds": int((START + STEP).timestamp())},
            (120, 7),
            "USD",
        ),
    ],
)
def test_volume_manual_references(name, params, fraction, unit, volume_rows):
    result = _replay(name, volume_rows, params)[-1]
    assert result.quality == "valid"
    assert result.values[0].unit == unit
    _near(result.values[0].value, *fraction)


def test_vwap_exact_requires_quote_and_contiguous_anchor(volume_rows):
    exact = _replay("rolling_vwap", volume_rows, {"period": 2})[-1]
    assert exact.quality == "valid"
    half_session = _replay("session_vwap", volume_rows[1:], {})[-1]
    assert (half_session.quality, half_session.values) == ("insufficient", ())
    missing_quote = [row.model_copy(update={"quote_volume": None}) for row in volume_rows]
    missing = _replay("rolling_vwap", missing_quote, {"period": 2})[-1]
    assert (missing.quality, missing.values) == ("insufficient", ())
    approximate = _replay("rolling_vwap", missing_quote, {"period": 2, "approximate": 1})[-1]
    _near(approximate.values[0].value, 332, 21)
    with pytest.raises(ValueError, match="explicit UTC anchor"):
        IndicatorWindow("anchored_vwap", SERIES, STEP)
    with pytest.raises(ValueError, match="base volume unit"):
        IndicatorWindow("obv", SERIES, STEP)


def test_infeasible_turnover_is_not_included_in_exact_vwap():
    rows = [
        bar(0, 10).model_copy(update={"quote_volume": Decimal(100)}),
        bar(1, 10).model_copy(update={"base_volume": Decimal(1), "quote_volume": Decimal(10)}),
    ]
    result = _replay("rolling_vwap", rows, {"period": 2})[-1]
    assert (result.quality, result.values) == ("insufficient", ())


def test_tiny_prices_preserve_typical_price_order_before_rounding():
    prices = (Decimal(1), Decimal("1." + "0" * 60 + "1"))
    rows = [
        type(row).model_validate(
            row.model_dump()
            | dict.fromkeys(("open", "high", "low", "close"), price)
            | {"base_volume": Decimal(1)}
        )
        for index, price in enumerate(prices)
        for row in (bar(index, 1),)
    ]
    _near(_replay("mfi", rows, {"period": 1})[-1].values[0].value, 100, 1)
    _near(_replay("cci", rows, {"period": 2})[-1].values[0].value, 200, 3)
