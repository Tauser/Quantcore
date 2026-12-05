"""Synthetic, hand-calculated trend reference paths and boundary cases."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from quantcore.quantitative.indicator_trend import DEFINITIONS, compute
from quantcore.quantitative.indicator_types import IndicatorBar, Parameter, WarmUp

pytestmark = pytest.mark.synthetic


def _bars(*prices: int, half_range: int = 1) -> tuple[IndicatorBar, ...]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    step = timedelta(minutes=1)
    return tuple(
        IndicatorBar(
            open_at=start + i * step,
            end_at=start + (i + 1) * step,
            available_at=start + (i + 1) * step,
            open=D(price),
            high=D(price + half_range),
            low=D(price - half_range),
            close=D(price),
            base_volume=D(1),
            reference=f"synthetic-{i}",
        )
        for i, price in enumerate(prices)
    )


def _calculate(name: str, bars: tuple[IndicatorBar, ...], **overrides: Parameter) -> dict[str, D]:
    return compute(name, bars, {**DEFINITIONS[name].defaults, **overrides})


def test_adx_wilder_hand_calculated_rise_fall_path() -> None:
    bars = _bars(10, 12, 11, 13, 11)
    # n=2 first two DM sums (+2,-1), then (+3,-0.5) and (+1.5,-2.25).
    # DX sequence = 100/3, 500/7, 20. Final TR sum = 5.75.
    with pytest.raises(WarmUp):
        _calculate("adx", bars[:3], period=2)
    seed = _calculate("adx", bars[:4], period=2)
    assert abs(seed["adx"] - D(1100) / 21) < D("1e-24")
    result = _calculate("adx", bars, period=2)
    assert abs(result["adx"] - D(760) / 21) < D("1e-24")
    assert result["plus_di"] == D(600) / 23
    assert result["minus_di"] == D(900) / 23


@pytest.mark.parametrize("half_range", [0, 1])
def test_adx_requires_defined_dx_and_recovers_after_flat_seed(half_range: int) -> None:
    bars = _bars(10, 10, 10, 10, 11, 12, half_range=half_range)
    with pytest.raises(ValueError, match="defined DX"):
        _calculate("adx", bars[:4], period=2)
    assert _calculate("adx", bars, period=2)["adx"] == 100


def test_adx_outside_bar_tie_has_no_directional_move() -> None:
    bars = _bars(10, 11, 11)
    outside = bars[-1].model_copy(update={"high": D(14), "low": D(8)})
    with pytest.raises(ValueError, match="defined DX"):
        _calculate("adx", (*bars[:-1], outside), period=1)


def test_supertrend_seed_trailing_bands_and_both_reversals() -> None:
    bars = _bars(10, 10, 10, 13, 13, 11, 8)
    expected = [
        ("12", -1),
        ("10", 1),
        ("10.5", 1),
        ("10.5", 1),
        ("11.375", -1),
    ]
    with pytest.raises(WarmUp):
        _calculate("supertrend", bars[:2], period=2, multiplier=D(1))
    for stop, (band, direction) in enumerate(expected, start=3):
        result = _calculate("supertrend", bars[:stop], period=2, multiplier=D(1))
        assert result == {"supertrend": D(band), "direction": D(direction)}


def test_ichimoku_timestamps_and_matching_extremes() -> None:
    bars = _bars(20, 8, 6, 10, 12)
    params = {"tenkan": 2, "kijun": 3, "senkou_b": 4}
    with pytest.raises(WarmUp):
        _calculate("ichimoku", bars[:3], **params)
    first = _calculate("ichimoku", bars[:4], **params)
    assert first == {
        "tenkan": D(8),
        "kijun": D(8),
        "senkou_a": D(8),
        "senkou_b": D(13),
        "chikou_source": D(10),
    }
    assert _calculate("ichimoku", bars, **params) == {
        "tenkan": D(11),
        "kijun": D(9),
        "senkou_a": D(10),
        "senkou_b": D(9),
        "chikou_source": D(12),
    }


def test_sar_clamps_acceleration_extremes_and_reversals() -> None:
    bars = _bars(10, 12, 14, 16, 10, 8, 16)
    with pytest.raises(WarmUp):
        _calculate("parabolic_sar", bars[:1])
    for stop, (sar, direction) in enumerate(
        [("9", 1), ("9", 1), ("10.2", 1), ("17", -1), ("17", -1), ("7", 1)], start=2
    ):
        result = _calculate("parabolic_sar", bars[:stop], step=D("0.1"), maximum=D("0.2"))
        assert result == {"sar": D(sar), "direction": D(direction)}
    assert _calculate("parabolic_sar", _bars(10, 8)) == {"sar": D(11), "direction": D(-1)}


def test_aroon_ages_ties_and_rolling_exclusion() -> None:
    bars = _bars(20, 8, 10, 8, 12)
    with pytest.raises(WarmUp):
        _calculate("aroon", bars[:3], period=3)
    assert _calculate("aroon", bars[:4], period=3) == {"up": D(0), "down": D(100)}
    assert _calculate("aroon", bars, period=3) == {"up": D(100), "down": D(200) / 3}
    assert _calculate("aroon", _bars(10, 10, 10), period=2) == {"up": D(100), "down": D(100)}


@pytest.mark.parametrize(
    ("name", "overrides"),
    [
        ("supertrend", {"multiplier": D(0)}),
        ("parabolic_sar", {"step": D(0)}),
        ("parabolic_sar", {"maximum": D("0.01")}),
        ("ichimoku", {"tenkan": 0}),
        ("aroon", {"period": -1}),
    ],
)
def test_invalid_params_precede_warm_up(name: str, overrides: dict[str, Parameter]) -> None:
    with pytest.raises(ValueError) as exc:
        _calculate(name, (), **overrides)
    assert not isinstance(exc.value, WarmUp)
