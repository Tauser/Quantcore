"""Synthetic sampled liquidation windows and witnessed replay."""

from datetime import timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from test_futures_witness import _INSTRUMENT, _OBSERVED, _START, _clock, _observe

from quantcore.domain.futures import FuturesObservation, Liquidation
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import FuturesSeriesWitness, observe_futures_series
from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore
from quantcore.market_data.witnessed_liquidations import WitnessedLiquidations

pytestmark = pytest.mark.synthetic
_END = _START + timedelta(seconds=3)


def _row(event_seconds: int, resource: str = "btcusdt@forceOrder") -> FuturesObservation:
    event_at = _START + timedelta(seconds=event_seconds)
    received_at = event_at + timedelta(milliseconds=5)
    return FuturesObservation(
        instrument=_INSTRUMENT,
        transport="websocket",
        resource=resource,
        event_at=event_at,
        published_at=event_at + timedelta(milliseconds=1),
        collected_at=received_at,
        processed_at=received_at,
        available_at=received_at,
        temporal_status="qualified",
        data=Liquidation(
            order_side="SELL",
            order_type="LIMIT",
            time_in_force="IOC",
            order_status="PARTIALLY_FILLED",
            base_quantity="4",
            order_price="10",
            average_price="12",
            last_filled_base="1",
            filled_base="2",
        ),
    )


def _witness(
    source: SQLiteFuturesStore, *rows: FuturesObservation, healthy: bool = True
) -> FuturesSeriesWitness:
    if rows:
        source.write_futures(rows, release=lambda: _START + timedelta(seconds=10))
    return observe_futures_series(
        source, instrument=_INSTRUMENT, series="liquidation", clock=_clock(healthy=healthy)
    )


def test_window_uses_event_bounds_and_witness_availability(tmp_path: Path) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    witness = _witness(source, _row(0), _row(3))
    utc_minus_three = timezone(timedelta(hours=-3))
    result = WitnessedLiquidations.calculate(
        witness,
        start=_START.astimezone(utc_minus_three),
        end=_END,
        selected=("derivatives.liquidations", "1"),
    )
    assert result.eligibility == "research_only"
    assert result.feature.start == _START
    assert result.feature.end == _END
    assert result.feature.as_of == result.feature.available_at == _OBSERVED
    assert result.feature.estimated_quote_notional == Decimal("24")
    assert result.feature.count == 1
    assert result.feature.coverage == "sampled"
    assert result.feature.references == (
        f"btcusdt@forceOrder:{_START.isoformat()}:{_OBSERVED.isoformat()}",
    )
    assert WitnessedLiquidations.model_validate_json(result.model_dump_json()) == result

    silent = WitnessedLiquidations.calculate(
        witness, start=_END + timedelta(microseconds=1), end=_OBSERVED
    ).feature
    assert silent.count == 0
    assert silent.available_at is None
    assert silent.sell_executed_base is None
    assert silent.observed_per_second is None
    assert silent.references == ()


def test_replay_checks_stored_witness_and_result_content(tmp_path: Path) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    witness = _witness(source, _row(1))
    result = WitnessedLiquidations.calculate(witness, start=_START, end=_END)
    store = SQLiteFuturesWitnessStore(tmp_path / "witness.sqlite")
    with pytest.raises(ValueError, match="not found"):
        WitnessedLiquidations.reproduce(witness.sha256, feature=result.feature, store=store)
    assert store.save(witness)
    assert (
        WitnessedLiquidations.reproduce(witness.sha256, feature=result.feature, store=store)
        == result
    )
    changed = result.feature.model_copy(update={"estimated_quote_notional": Decimal("25")})
    with pytest.raises(ValueError, match="does not reproduce"):
        WitnessedLiquidations.reproduce(witness.sha256, feature=changed, store=store)


def test_rejects_wrong_source_population_and_clock(tmp_path: Path) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    wrong_source = _witness(source, _row(4, "ethusdt@forceOrder"), _row(1))
    with pytest.raises(ValueError, match="unexpected liquidation source"):
        WitnessedLiquidations.calculate(wrong_source, start=_START, end=_END)
    with pytest.raises(ValueError, match="requires a liquidation witness"):
        WitnessedLiquidations.calculate(_observe(source, _clock()), start=_START, end=_END)
    with pytest.raises(ValueError, match="clock is not qualified"):
        WitnessedLiquidations.calculate(_witness(source, healthy=False), start=_START, end=_END)


def test_commit_at_cutoff_is_eligible_but_a_future_commit_cannot_be_witnessed(
    tmp_path: Path,
) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    last = _row(1).model_copy(update={"available_at": _OBSERVED})
    source.write_futures((last,), release=lambda: _OBSERVED)
    witness = _witness(source)
    result = WitnessedLiquidations.calculate(witness, start=_START, end=_END)
    assert result.feature.count == 1
    assert result.feature.available_at == _OBSERVED

    source.write_futures((_row(2),), release=lambda: _OBSERVED + timedelta(microseconds=1))
    with pytest.raises(ValueError, match="outside its population or observation"):
        _witness(source)


def test_rejects_empty_population_and_invalid_windows_and_feature(tmp_path: Path) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    with pytest.raises(ValueError, match="no observed snapshots"):
        WitnessedLiquidations.calculate(_witness(source), start=_START, end=_END)
    witness = _witness(source, _row(1))
    for end in (_START, _OBSERVED + timedelta(microseconds=1)):
        with pytest.raises(ValueError, match="closed liquidation window"):
            WitnessedLiquidations.calculate(witness, start=_START, end=end)
    with pytest.raises(ValueError, match="explicit time zone"):
        WitnessedLiquidations.calculate(witness, start=_START.replace(tzinfo=None), end=_END)
    with pytest.raises(ValueError, match="does not match"):
        WitnessedLiquidations.calculate(
            witness, start=_START, end=_END, selected=("derivatives.open_interest", "1")
        )
    with pytest.raises(ValueError, match="unknown feature version"):
        WitnessedLiquidations.calculate(
            witness, start=_START, end=_END, selected=("derivatives.liquidations", "2")
        )
