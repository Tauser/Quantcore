"""Synthetic arithmetic references for final-candle volatility indicators."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from quantcore.quantitative.indicator_types import IndicatorBar, Parameter, WarmUp
from quantcore.quantitative.indicator_volatility import DEFINITIONS, compute

pytestmark = pytest.mark.synthetic
D = Decimal


def bars(*rows: tuple[int, int, int]) -> tuple[IndicatorBar, ...]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    result = []
    for index, (high, low, close) in enumerate(rows):
        time = start + timedelta(minutes=index)
        end = time + timedelta(minutes=1)
        result.append(
            IndicatorBar(
                open_at=time,
                end_at=end,
                available_at=end,
                open=D(close),
                high=D(high),
                low=D(low),
                close=D(close),
                base_volume=D(0),
                reference=f"synthetic:volatility:{index}",
            )
        )
    return tuple(result)


def evaluate(
    name: str, rows: tuple[IndicatorBar, ...], **parameters: Parameter
) -> dict[str, Decimal]:
    with localcontext(prec=50):
        return compute(name, rows, dict(DEFINITIONS[name].defaults) | parameters)


def test_true_range_wilder_seed_and_gap_reference() -> None:
    rows = bars((12, 9, 10), (15, 12, 13), (12, 9, 11), (18, 14, 15))
    # Up gap, down gap, up gap: [15-10, 13-9, 18-11].
    assert [evaluate("true_range", rows[:i])["value"] for i in (2, 3, 4)] == [5, 4, 7]
    assert evaluate("atr", rows[:3], period=2) == {"value": D("4.5")}
    assert evaluate("atr", rows, period=2) == {"value": D("5.75")}
    assert evaluate("atr", rows, period=1) == {"value": D(7)}
    with localcontext(prec=50):
        assert evaluate("atr_percent", rows, period=2) == {"value": D(115) / 3}
        # EMA3 seeds on (10+13+11)/3 and moves halfway to 15. ATR2 is 23/4.
        result = evaluate("keltner", rows, period=3, atr_period=2)
        center = D(79) / 6
        assert abs(result["middle"] - center) < D("1e-47")
        assert abs(result["lower"] - (center - D("11.5"))) < D("1e-47")
        assert abs(result["upper"] - (center + D("11.5"))) < D("1e-47")


def test_bands_population_std_and_donchian_include_current_bar_only_within_window() -> None:
    rows = bars((1200, 1, 1000), (11, 7, 8), (13, 10, 12))
    assert evaluate("rolling_std", rows, period=2) == {"value": D(2)}
    assert evaluate("bollinger_bands", rows, period=2) == {
        "lower": D(6),
        "middle": D(10),
        "upper": D(14),
    }
    assert evaluate("bollinger_bandwidth", rows, period=2) == {"value": D(80)}
    assert evaluate("bollinger_percent_b", rows, period=2) == {"value": D(".75")}
    assert evaluate("donchian", rows, period=2) == {"lower": D(7), "middle": D(10), "upper": D(13)}


def test_bollinger_percent_b_keeps_values_outside_bands() -> None:
    rows = bars((8, 8, 8), (12, 12, 12))
    assert evaluate("bollinger_percent_b", rows, period=2, multiplier=D(".5")) == {
        "value": D("1.5")
    }


def test_constant_series_distinguishes_zero_absolute_volatility_and_undefined_percent_b() -> None:
    rows = bars(*([(20, 20, 20)] * 3))
    for name in (
        "atr",
        "atr_percent",
        "rolling_std",
        "historical_volatility",
        "realized_volatility",
        "bollinger_bandwidth",
    ):
        assert evaluate(name, rows, period=2) == {"value": D(0)}
    assert evaluate("bollinger_bands", rows, period=2) == dict.fromkeys(
        ["lower", "middle", "upper"], D(20)
    )
    with pytest.raises(ValueError, match="positive band width"):
        evaluate("bollinger_percent_b", rows, period=2)


def test_annualized_log_return_conventions_and_calendar_scaling() -> None:
    rows = bars((10, 10, 10), (20, 20, 20), (10, 10, 10))
    # Returns (+ln2, -ln2); sample sd = sqrt(2)*ln2, RMS = ln2.
    # Published decimal expansion of ln(2) bounds rounding error independently.
    ln2 = D("0.69314718055994530941723212145817656807550013436026")
    with localcontext(prec=60):
        historical = evaluate("historical_volatility", rows, period=2, periods_per_year=D(2))
        assert abs(historical["value"] - 2 * ln2) < D("1e-48")
        realized = evaluate("realized_volatility", rows, period=2, periods_per_year=D(9))
        assert abs(realized["value"] - 3 * ln2) < D("1e-48")
        upward = bars((5, 5, 5), (10, 10, 10), (20, 20, 20))
        assert evaluate("historical_volatility", upward, period=2)["value"] == 0
        assert (
            evaluate("realized_volatility", upward, period=1, periods_per_year=D(1))["value"] == ln2
        )


@pytest.mark.parametrize(
    ("name", "required"),
    [
        ("true_range", 2),
        ("atr", 15),
        ("atr_percent", 15),
        ("rolling_std", 20),
        ("bollinger_bands", 20),
        ("bollinger_bandwidth", 20),
        ("bollinger_percent_b", 20),
        ("keltner", 20),
        ("donchian", 20),
        ("historical_volatility", 21),
        ("realized_volatility", 21),
    ],
)
def test_default_seed_boundary_and_components(name: str, required: int) -> None:
    rows = bars(*[(i + 2, i, i + 1) for i in range(1, required + 1)])
    with pytest.raises(WarmUp):
        evaluate(name, rows[:-1])
    assert evaluate(name, rows).keys() == DEFINITIONS[name].outputs.keys()


@pytest.mark.parametrize(
    ("name", "parameters"),
    [
        ("atr", {"period": 0}),
        ("keltner", {"period": 1, "atr_period": -1}),
        ("bollinger_bands", {"period": 1, "multiplier": D(0)}),
        ("historical_volatility", {"period": 1}),
        ("realized_volatility", {"period": 1, "periods_per_year": D(-1)}),
        ("realized_volatility", {"period": 1, "periods_per_year": D("NaN")}),
    ],
)
def test_invalid_configuration(name: str, parameters: dict[str, Parameter]) -> None:
    with pytest.raises(ValueError) as exc:
        evaluate(name, bars((2, 1, 1), (4, 2, 4)), **parameters)
    assert type(exc.value) is ValueError
