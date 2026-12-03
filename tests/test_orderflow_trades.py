"""Synthetic trade windows with independent hand-computed expectations."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from decimal import localcontext

import pytest
from pydantic import ValidationError

from quantcore.domain.microstructure import (
    AggregateTrade,
    MicroInstrument,
    MicroObservation,
    Provenance,
    Trade,
)
from quantcore.quantitative.orderflow_trades import select_trades, trade_flow

pytestmark = pytest.mark.synthetic
START = datetime(2026, 1, 1, tzinfo=UTC)
SPOT = MicroInstrument(market="spot", symbol="TESTUSD", base_asset="TEST", quote_asset="USD")


def _time(seconds):
    return START + timedelta(seconds=seconds)


def _trade(identifier, price="10", quantity="2", *, maker=False, **metadata):
    return Trade(
        trade_id=identifier, price=D(price), quantity=D(quantity), buyer_is_maker=maker, **metadata
    )


def _obs(data, *, event=0, commit=1, instrument=SPOT):
    return MicroObservation(
        instrument=instrument,
        data=data,
        provenance=Provenance(
            transport="rest",
            resource="synthetic",
            coverage="order_book_trades" if isinstance(data, Trade) else "aggregate",
            event_at=_time(event),
            received_at=_time(event),
            processed_at=_time(event),
            precommit_at=_time(event),
            committed_at=None if commit is None else _time(commit),
            quality="qualified",
        ),
    )


def _window(*rows, as_of=10, feed="trade"):
    return trade_flow(
        rows, instrument=SPOT, feed=feed, start=START, end=_time(10), as_of=_time(as_of)
    )


def test_exact_volumes_notional_ratios_and_type7_size_percentiles() -> None:
    buy = _obs(_trade(30, "10", "3", quote_quantity=D("29.999"), is_rpi=True))
    sell = _obs(_trade(32, "20", "1", maker=True), event=4, commit=5)
    with localcontext() as context:
        context.prec = 2
        window = _window(sell, buy)
    assert window.phase == "closed"
    assert window.coverage.observed_ids == (30, 32)
    assert window.coverage.missing_ids == 1
    assert window.coverage.qualification == "partial_observed"
    assert window.coverage.rpi_coverage == "partial"
    assert window.coverage.known_rpi_base_volume == 3
    assert window.metrics.model_dump(mode="json") == {
        "buy_base": "3",
        "sell_base": "1",
        "buy_quote": "30",
        "sell_quote": "20",
        "delta_base": "2",
        "delta_quote": "10",
        "delta_percent": "50",
        "buy_sell_ratio": "3",
        "record_count": 2,
        "records_per_second": "0.2",
        "total_notional": "50",
        "vwap": "12.5",
        "mean_size": "2",
        "median_size": "2",
        "p25_size": "1.5",
        "p75_size": "2.5",
        "p95_size": "2.9",
        "size_distribution": [{"size_base": "1", "count": 1}, {"size_base": "3", "count": 1}],
        "aggressive_buy_share": "0.75",
        "buy_record_share": "0.5",
    }
    with pytest.raises(ValidationError):
        window.metrics.buy_base = D(0)


def test_provisional_window_and_late_receipt_revise_by_event_time() -> None:
    rows = (
        _obs(_trade(10), event=-1, commit=4),
        _obs(_trade(11), event=0, commit=1),
        _obs(_trade(12), event=2, commit=11),
        _obs(_trade(13), event=3, commit=None),
        _obs(_trade(14), event=10, commit=10),
    )
    provisional = _window(*rows, as_of=4)
    assert provisional.phase == "provisional"
    assert provisional.metrics.records_per_second == D("0.25")
    closed = _window(*rows)
    assert closed.metrics.records_per_second == D("0.1")
    assert closed.coverage.observed_ids == (11,)
    revised = _window(*rows, as_of=11)
    assert revised.coverage.observed_ids == (11, 12)
    assert revised.phase == "closed" and revised.revision != closed.revision
    assert revised.revision == _window(*reversed(rows), as_of=12).revision


def test_visible_conflict_across_window_boundary_blocks_metrics_at_receipt() -> None:
    first = _obs(_trade(8), event=1, commit=1)
    alternate = _obs(_trade(8), event=10, commit=11)
    unaffected = _obs(_trade(9), event=1, commit=2)
    earlier = _window(first, alternate, unaffected)
    assert earlier.metrics.record_count == 2
    later = _window(first, alternate, unaffected, as_of=11)
    assert later.coverage.conflicts == (8,)
    assert later.coverage.observed_ids == (8, 9)
    assert later.metrics is None and later.revision != earlier.revision


def test_duplicate_and_optional_fields_reconcile_without_double_counting() -> None:
    plain = _obs(_trade(93))
    enriched = _obs(_trade(93, price="10.000", is_rpi=False), commit=4)
    repeat = _obs(_trade(93, price="1E+1", is_rpi=False), commit=7)
    assert _window(plain, enriched, as_of=3).coverage.rpi_coverage == "unknown"
    result = _window(repeat, enriched, plain)
    assert result.metrics.record_count == 1
    assert result.coverage.rpi_coverage == "reported"
    assert result.coverage.known_rpi_base_volume == 0
    assert result.revision == _window(plain, enriched).revision
    selection = select_trades(
        [repeat, enriched, plain],
        instrument=SPOT,
        feed="trade",
        start=START,
        end=_time(10),
        as_of=_time(10),
    )
    assert selection.records[0].available_at == _time(4)
    incompatible = _obs(_trade(93, is_rpi=True), commit=8)
    assert _window(plain, enriched, incompatible).coverage.conflicts == (93,)


def test_aggregate_populations_count_aggregates_and_use_explicit_non_rpi_quantity() -> None:
    agg = AggregateTrade(
        aggregate_trade_id=7,
        first_trade_id=200,
        last_trade_id=299,
        quantity=D(5),
        price=D(8),
        buyer_is_maker=True,
        non_rpi_quantity=D("3.75"),
    )
    row = _obs(agg)
    result = _window(row, feed="aggregate_trade")
    assert result.coverage.observed_ids == (7,)
    assert result.coverage.population == "aggregate"
    assert result.coverage.known_rpi_base_volume == D("1.25")
    assert result.metrics.record_count == 1 and result.metrics.sell_quote == 40
    assert result.metrics.delta_percent == -100 and result.metrics.buy_sell_ratio == 0
    with pytest.raises(ValueError, match="mix"):
        _window(row, _obs(_trade(7)))
    with pytest.raises(ValueError, match="mix"):
        _window(_obs(_trade(7), instrument=SPOT.model_copy(update={"symbol": "OTHERUSD"})))


def test_empty_or_one_sided_ratios_have_explicit_denominator_policy() -> None:
    empty = _window()
    assert empty.metrics is None and empty.coverage.observed_ids == ()
    assert empty.coverage.qualification == "partial_observed"
    immediate = _window(_obs(_trade(4), commit=0), as_of=0)
    assert immediate.metrics.record_count == 1 and immediate.metrics.records_per_second is None
    buys = _window(_obs(_trade(4))).metrics
    assert buys.sell_base == buys.sell_quote == 0
    assert buys.buy_sell_ratio is None and buys.aggressive_buy_share == 1
    with pytest.raises(ValueError):
        _window(as_of=-1)
    with pytest.raises(ValueError):
        trade_flow(
            [],
            instrument=SPOT,
            feed="trade",
            start=START.replace(tzinfo=None),
            end=_time(10),
            as_of=_time(10),
        )
