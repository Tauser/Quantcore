"""Synthetic indicator contract and reference cases."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError

from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.indicators import (
    REGISTRY,
    IndicatorResult,
    IndicatorWindow,
    evaluate_indicators,
)

pytestmark = pytest.mark.synthetic

START = datetime(2026, 1, 1, tzinfo=UTC)
STEP = timedelta(minutes=1)
SERIES = SeriesId(
    venue="synthetic",
    market="fixture",
    instrument="A",
    source="test",
    dataset="closed-candles",
    version="1",
    unit="USD",
)


def bar(index: int, close: int, *, delay: int = 0) -> IndicatorBar:
    start = START + index * STEP
    return IndicatorBar(
        open_at=start,
        end_at=start + STEP,
        available_at=start + (1 + delay) * STEP,
        open=Decimal(close),
        high=Decimal(close),
        low=Decimal(close),
        close=Decimal(close),
        base_volume=Decimal(0),
        reference=f"synthetic:{index}",
    )


def values(result):
    return {component.component: component.value for component in result.values}


@pytest.mark.parametrize(
    ("name", "period", "first_valid", "expected"),
    [
        ("sma", 3, 3, "7"),
        ("wma", 3, 3, "7.3333333333333333333333333333333333333333333333333"),
        ("ema", 3, 3, "7"),
        ("rma", 3, 3, "1490/243"),
        ("dema", 3, 5, "8"),
        ("tema", 3, 7, "8"),
        ("hma", 4, 5, "8"),
    ],
)
def test_arithmetic_references_and_contiguous_warmup(name, period, first_valid, expected):
    # Independent arithmetic references for closes 1 through 8. For RMA
    # the steady-state lag is 2 and the excess from the seed is (2/3)**5.
    rows = [bar(i, i + 1) for i in range(8)]
    params = {"period": period}
    window = IndicatorWindow(name, SERIES, STEP, parameters=params)
    incremental = [window.advance(row, as_of=row.end_at) for row in rows]
    batch = list(
        evaluate_indicators(
            name, SERIES, STEP, ((row, row.end_at) for row in rows), parameters=params
        )
    )
    assert batch == incremental
    assert [result.quality for result in batch[: first_valid - 1]] == ["warm_up"] * (
        first_valid - 1
    )
    assert all(result.quality == "valid" for result in batch[first_valid - 1 :])
    with localcontext() as ctx:
        ctx.prec = 60
        reference = Decimal(1490) / 243 if expected == "1490/243" else Decimal(expected)
        assert abs(values(batch[-1])["value"] - reference) < Decimal("1e-46")


def test_macd_components_independent_linear_reference_and_roundtrip():
    params = {"fast": 1, "slow": 3, "signal": 2}
    window = IndicatorWindow("macd", SERIES, STEP, parameters=params)
    rows = [bar(i, i + 1) for i in range(5)]
    result = [window.advance(row, as_of=row.end_at) for row in rows]
    assert [item.quality for item in result] == ["warm_up"] * 3 + ["valid"] * 2
    assert values(result[-1]) == {"macd": Decimal(1), "signal": Decimal(1), "histogram": Decimal(0)}
    assert all(component.unit == "USD" for component in result[-1].values)
    assert IndicatorResult.model_validate_json(result[-1].model_dump_json()) == result[-1]


def test_hidden_candle_and_absence_agree_for_later_cutoffs():
    window = IndicatorWindow("sma", SERIES, STEP, parameters={"period": 2})
    available_only = IndicatorWindow("sma", SERIES, STEP, parameters={"period": 2})
    first = bar(0, 10)
    delayed = bar(1, 20, delay=4)
    next_visible = bar(2, 30)
    assert window.advance(first, as_of=first.end_at).quality == "warm_up"
    available_only.advance(first, as_of=first.end_at)
    hidden = window.advance(delayed, as_of=delayed.end_at)
    assert (hidden.quality, hidden.values, hidden.references) == ("unavailable", (), ())
    gap = window.advance(next_visible, as_of=next_visible.end_at)
    assert gap == available_only.advance(next_visible, as_of=next_visible.end_at)
    assert gap.quality == "gap"
    assert gap == window.advance(next_visible, as_of=next_visible.end_at)
    resumed = bar(3, 40)
    assert values(window.advance(resumed, as_of=resumed.end_at)) == {"value": Decimal(35)}
    with pytest.raises(ValueError, match="replay required"):
        window.advance(delayed, as_of=delayed.available_at)


def test_retry_before_advancing_and_reject_future_closes_and_revisions():
    window = IndicatorWindow("ema", SERIES, STEP, parameters={"period": 1}, max_bars=1)
    row = bar(0, 10, delay=1)
    assert window.advance(row, as_of=row.end_at).quality == "unavailable"
    valid = window.advance(row, as_of=row.available_at)
    assert valid.references == (row.reference,)
    assert values(valid) == {"value": Decimal(10)}
    with pytest.raises(ValueError, match="move backwards"):
        window.advance(row, as_of=row.end_at)
    with pytest.raises(ValueError, match="replay required"):
        window.advance(bar(0, 11), as_of=row.available_at)
    later = bar(1, 20)
    with pytest.raises(ValueError, match="capacity"):
        window.advance(later, as_of=later.end_at)
    with pytest.raises(ValueError, match="closes after"):
        window.advance(bar(2, 30), as_of=later.end_at)
    assert window.advance(row, as_of=row.available_at) == valid


@pytest.mark.parametrize("period", [0, -1, True, 1.0, Decimal("2")])
def test_rejects_invalid_parameters(period):
    with pytest.raises(ValueError):
        IndicatorWindow("wma", SERIES, STEP, parameters={"period": period})


def test_bar_rejects_provisional_timestamp_and_float_close():
    row = bar(0, 10).model_dump()
    with pytest.raises(ValidationError):
        IndicatorBar.model_validate(row | {"available_at": START})
    with pytest.raises(ValidationError):
        IndicatorBar.model_validate(row | {"close": 10.0})
    with pytest.raises(ValueError, match="fast < slow"):
        IndicatorWindow("macd", SERIES, STEP, parameters={"fast": 26})
    assert {"sma", "wma", "ema", "rma", "dema", "tema", "hma", "macd"} <= REGISTRY.keys()


def test_registry_components_are_available_through_public_replay():
    rows = [
        bar(index, 100 + (index * 13) % 37).model_copy(
            update={
                "base_volume": Decimal(index + 1),
                "quote_volume": Decimal((100 + (index * 13) % 37) * (index + 1)),
            }
        )
        for index in range(70)
    ]
    assert len(REGISTRY) == 44
    for name, definition in REGISTRY.items():
        params = {}
        if "periods_per_year" in definition.defaults:
            params["periods_per_year"] = Decimal(525600)
        if name == "anchored_vwap":
            params["anchor_epoch_seconds"] = int(START.timestamp())
        construction = dict(parameters=params, base_unit="SYN")
        incremental = IndicatorWindow(name, SERIES, STEP, **construction)
        results = [incremental.advance(row, as_of=row.end_at) for row in rows]
        assert results == list(
            evaluate_indicators(
                name, SERIES, STEP, ((row, row.end_at) for row in rows), **construction
            )
        )
        valid = [result for result in results if result.quality == "valid"]
        assert valid, name
        assert {value.component for value in valid[-1].values} == definition.outputs.keys()
        assert valid[-1].available_at == valid[-1].window_end


def test_annualization_is_explicit_for_every_cadence():
    with pytest.raises(ValueError, match="explicit periods_per_year"):
        IndicatorWindow("historical_volatility", SERIES, STEP)


def test_ichimoku_components_keep_their_computation_timestamp():
    rows = [bar(index, index + 10) for index in range(4)]
    params = {"tenkan": 1, "kijun": 2, "senkou_b": 3}
    results = list(
        evaluate_indicators(
            "ichimoku", SERIES, STEP, ((row, row.end_at) for row in rows), parameters=params
        )
    )
    assert results[1].quality == "warm_up"
    assert results[2].window_end == rows[2].end_at
    assert results[2].available_at == rows[2].end_at
    assert values(results[2])["chikou_source"] == Decimal(12)
    assert values(results[3])["chikou_source"] == Decimal(13)
