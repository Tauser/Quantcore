"""Point-in-time technical indicator replay with synthetic candles."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantcore.domain.microstructure import MicroInstrument
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.feature_indicators import evaluate_indicator_as_of
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.indicators import IndicatorResult, IndicatorWindow

pytestmark = pytest.mark.synthetic
_START = datetime(2026, 1, 1, tzinfo=UTC)
_STEP = timedelta(minutes=1)
_SERIES = SeriesId(
    venue="fixture",
    market="spot",
    instrument="AAA/BBB",
    source="test",
    dataset="closed-candle",
    version="1",
    unit="BBB",
)


def _bar(index: int, close: int, *, delay: int = 0, reference: str = "") -> IndicatorBar:
    start = _START + index * _STEP
    return IndicatorBar(
        open_at=start,
        end_at=start + _STEP,
        available_at=start + (1 + delay) * _STEP,
        open=Decimal(close),
        high=Decimal(close),
        low=Decimal(close),
        close=Decimal(close),
        base_volume=Decimal(5),
        reference=reference or f"sample-{index}",
    )


def _sma(bars: Iterable[IndicatorBar], end: datetime, cutoff: datetime) -> IndicatorResult:
    return evaluate_indicator_as_of(
        "sma",
        _SERIES,
        _STEP,
        bars,
        window_start=_START,
        window_end=end,
        as_of=cutoff,
        complete_revision_set=True,
        parameters={"period": 2},
    )


def test_replay_excludes_future_closes_and_preserves_native_receipt_boundary() -> None:
    first, second, future = _bar(0, 10), _bar(1, 20, delay=1), _bar(2, 100)
    unavailable = _sma((future, second, first), second.end_at, second.end_at)
    assert unavailable.quality == "unavailable"
    assert unavailable.available_at is None
    assert unavailable.references == ()
    assert unavailable.window_start == _START and unavailable.window_end == second.end_at

    ready = _sma((future, second, first), second.end_at, second.available_at)
    assert ready == _sma((first, second), second.end_at, second.available_at)
    assert ready.available_at == second.available_at
    assert ready.series == _SERIES
    assert ready.values[0].value == 15 and ready.values[0].unit == _SERIES.unit


def test_revision_is_a_conflict_only_once_durable_and_is_order_independent() -> None:
    first, last = _bar(0, 10), _bar(1, 20)
    duplicate = _bar(0, 10, delay=1, reference="same-ohlcv")
    revision = _bar(0, 90, delay=2, reference="divergent-ohlcv")
    bars = (revision, last, duplicate, first)
    early = _sma(bars, last.end_at, last.end_at)
    assert early.values[0].value == 15
    assert early.references == (first.reference, last.reference)

    conflict = _sma(bars, last.end_at, revision.available_at)
    assert conflict == _sma(reversed(bars), last.end_at, revision.available_at)
    assert conflict.quality == "conflict"
    assert conflict.values == () and conflict.available_at is None
    assert conflict.indicator_id == early.indicator_id == "sma"
    assert conflict.version == early.version
    assert conflict.parameters == early.parameters == (("period", "2"),)
    assert conflict.references == (
        first.reference,
        duplicate.reference,
        revision.reference,
        last.reference,
    )


def test_replay_matches_native_incremental_multi_component_indicator() -> None:
    parameters = {"fast": 1, "slow": 3, "signal": 2}
    bars = tuple(_bar(index, close) for index, close in enumerate((10, 13, 19, 16, 20)))
    native = IndicatorWindow("macd", _SERIES, _STEP, parameters=parameters)
    for bar in bars:
        replayed = evaluate_indicator_as_of(
            "macd",
            _SERIES,
            _STEP,
            reversed(bars),
            window_start=_START,
            window_end=bar.end_at,
            as_of=bar.available_at,
            complete_revision_set=True,
            parameters=parameters,
        )
        assert replayed == native.advance(bar, as_of=bar.available_at)
    assert {component.component for component in replayed.values} == {"macd", "signal", "histogram"}


def test_native_gap_resets_effective_window_and_late_bar_can_fill_it() -> None:
    first, late, third, fourth = _bar(0, 10), _bar(1, 20, delay=3), _bar(2, 30), _bar(3, 40)
    bars = (first, late, third, fourth)
    gap = _sma(bars, third.end_at, third.end_at)
    assert gap.quality == "gap"
    assert gap.window_start == third.open_at
    assert gap.references == (third.reference,)

    reset = _sma(bars, fourth.end_at, fourth.end_at)
    assert reset.values[0].value == 35
    assert reset.window_start == third.open_at
    recovered = _sma(bars, fourth.end_at, late.available_at)
    assert recovered.values == reset.values
    assert recovered.window_start == _START
    assert recovered.available_at == late.available_at


def test_conflict_before_gap_does_not_contaminate_reset_segment() -> None:
    first, variant, third, fourth = (
        _bar(0, 10),
        _bar(0, 11, reference="variant"),
        _bar(2, 30),
        _bar(3, 40),
    )
    result = _sma((first, variant, third, fourth), fourth.end_at, fourth.end_at)
    assert result.quality == "valid" and result.values[0].value == 35
    assert result.references == (third.reference, fourth.reference)


def test_invalid_cadence_and_incomplete_revision_set_fail_closed() -> None:
    row = _bar(0, 10)
    with pytest.raises(ValueError, match="complete revision set"):
        evaluate_indicator_as_of(
            "sma",
            _SERIES,
            _STEP,
            (row,),
            window_start=_START,
            window_end=row.end_at,
            as_of=row.available_at,
            complete_revision_set=False,
        )
    misplaced = row.model_copy(update={"open_at": row.open_at + _STEP / 2})
    with pytest.raises(ValueError, match="visible bars must follow"):
        _sma((misplaced,), row.end_at, row.available_at)
    with pytest.raises(ValueError, match="end by the cutoff"):
        _sma((row,), row.end_at, row.open_at)


def test_base_unit_requires_matching_instrument() -> None:
    instrument = MicroInstrument(
        market="spot", symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT"
    )
    series = _SERIES.model_copy(
        update={"venue": "binance", "market": "spot", "instrument": "BTCUSDT", "unit": "USDT"}
    )
    row = _bar(0, 10)
    args = dict(
        indicator="volume_sma",
        series=series,
        step=_STEP,
        bars=(row,),
        window_start=_START,
        window_end=row.end_at,
        as_of=row.available_at,
        complete_revision_set=True,
        parameters={"period": 1},
        instrument=instrument,
    )
    assert evaluate_indicator_as_of(**args, base_unit="BTC").values[0].unit == "BTC"
    with pytest.raises(ValueError, match="matching instrument"):
        evaluate_indicator_as_of(**args, base_unit="WRONG")


def test_versioned_indicator_batch_shares_one_input_and_matches_native_windows():
    from quantcore.quantitative.feature_indicators import evaluate_indicators_as_of

    bars = tuple(_bar(index, close) for index, close in enumerate((11, 20, 14, 18)))
    cutoff = bars[-1].end_at
    keys = (("indicators.sma", "1"), ("indicators.ema", "1"))
    request = dict(window_start=_START, window_end=cutoff, as_of=cutoff, complete_revision_set=True)
    results = evaluate_indicators_as_of(
        {key: {"period": 2} for key in keys}, _SERIES, _STEP, iter(bars), **request
    )
    for result, name in zip(results, ("sma", "ema"), strict=True):
        window = IndicatorWindow(name, _SERIES, _STEP, parameters={"period": 2})
        for bar in bars:
            expected = window.advance(bar, as_of=cutoff)
        assert result == expected and result.quality == "valid"
    for key, message in (
        (("statistics.mean", "1"), "native indicator"),
        (("indicators.sma", "2"), "unknown feature version"),
    ):
        stream = iter(bars)
        with pytest.raises(ValueError, match=message):
            evaluate_indicators_as_of({key: None}, _SERIES, _STEP, stream, **request)
        assert next(stream) == bars[0]
