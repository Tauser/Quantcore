"""Synthetic feature graph tests over shared point-in-time book and trade evidence."""

from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from test_microstructure import NOW, SPOT
from test_orderflow_book_replay import _sequence
from test_orderflow_trades import _obs, _trade

from quantcore.market_data.book_evidence import replay_book_depth
from quantcore.quantitative import feature_book, orderflow_book_changes
from quantcore.quantitative.feature_book import evaluate_book_features_as_of
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureRegistry
from quantcore.quantitative.orderflow import compare_observed_flow
from quantcore.quantitative.orderflow_book import DepthView, analyze_book, estimate_execution
from quantcore.quantitative.orderflow_book_changes import compare_book
from quantcore.quantitative.orderflow_trades import trade_flow

pytestmark = pytest.mark.synthetic

_ANALYZE = ("orderflow.analyze_book", "1")
_COMPARE = ("orderflow.compare_book", "1")
_EXECUTION = ("orderflow.estimate_execution", "1")
_TRADE = ("orderflow.trade_flow", "1")
_ALIGNED = ("orderflow.compare_observed_flow", "1")
_CUTOFF = NOW + timedelta(seconds=5)
_AGE = timedelta(seconds=5)


@pytest.fixture
def book_pair() -> tuple[DepthView, DepthView]:
    previous, latest = replay_book_depth(_sequence(), instrument=SPOT, as_of=_CUTOFF)
    return previous, latest


def test_book_features_preserve_selected_order_and_match_public_functions(
    book_pair: tuple[DepthView, DepthView],
) -> None:
    previous, latest = book_pair
    rows = (_obs(_trade(1, quantity="3"), event=61, commit=62),)
    quantity = Decimal(4)
    band = Decimal(125)
    depth = analyze_book(latest, as_of=_CUTOFF, max_age=_AGE, top_n=2, band_bps=band)
    change = compare_book(previous, latest, as_of=_CUTOFF, max_age=_AGE, top_n=2)
    fill = estimate_execution(latest, as_of=_CUTOFF, max_age=_AGE, side="sell", quantity=quantity)
    flow = trade_flow(
        rows,
        instrument=SPOT,
        feed="trade",
        start=previous.observed_at,
        end=latest.observed_at,
        as_of=_CUTOFF,
    )
    assert evaluate_book_features_as_of(
        (_ALIGNED, _EXECUTION, _TRADE, _COMPARE, _ANALYZE),
        latest,
        previous=previous,
        as_of=_CUTOFF,
        max_age=_AGE,
        top_n=2,
        band_bps=band,
        side="sell",
        quantity=quantity,
        trades=iter(rows),
        feed="trade",
    ) == (compare_observed_flow(change, flow), fill, flow, change, depth)


def test_book_graph_reuses_parents_within_call_and_rechecks_cutoff(
    book_pair: tuple[DepthView, DepthView], monkeypatch: pytest.MonkeyPatch
) -> None:
    previous, latest = book_pair
    analyses: list[tuple[int | None, datetime]] = []
    windows: list[datetime] = []
    actual_trade_flow = feature_book.trade_flow

    def record_analysis(view, *, as_of, **kwargs):
        analyses.append((view.update_id, as_of))
        return analyze_book(view, as_of=as_of, **kwargs)

    def record_trades(*args, as_of, **kwargs):
        windows.append(as_of)
        return actual_trade_flow(*args, as_of=as_of, **kwargs)

    monkeypatch.setattr(feature_book, "analyze_book", record_analysis)
    monkeypatch.setattr(orderflow_book_changes, "analyze_book", record_analysis)
    monkeypatch.setattr(feature_book, "trade_flow", record_trades)

    for cutoff in (_CUTOFF, _CUTOFF + timedelta(seconds=1)):
        aligned, change, depth, flow = evaluate_book_features_as_of(
            (_ALIGNED, _COMPARE, _ANALYZE, _TRADE),
            latest,
            previous=previous,
            as_of=cutoff,
            max_age=_AGE,
            trades=(),
            feed="trade",
        )
        assert aligned.book == change
        assert aligned.trade_revision == flow.revision
        assert aligned.as_of == change.as_of == depth.as_of == flow.as_of == cutoff
    assert Counter(analyses) == Counter(
        (view.update_id, cutoff)
        for view in book_pair
        for cutoff in (_CUTOFF, _CUTOFF + timedelta(seconds=1))
    )
    assert windows == [_CUTOFF, _CUTOFF + timedelta(seconds=1)]


@pytest.mark.parametrize(
    ("update", "message"),
    [
        ({"generation": "other-generation"}, "ordered generation"),
        ({"predecessor": 10}, "immediate predecessor"),
    ],
)
def test_book_comparison_requires_its_proven_predecessor(
    book_pair: tuple[DepthView, DepthView], update: dict[str, str | int], message: str
) -> None:
    previous, latest = book_pair
    changed = latest.model_copy(update=update)
    assert evaluate_book_features_as_of((_ANALYZE,), changed, as_of=_CUTOFF, max_age=_AGE) == (
        analyze_book(changed, as_of=_CUTOFF, max_age=_AGE),
    )
    with pytest.raises(ValueError, match=message):
        evaluate_book_features_as_of(
            (_COMPARE,), changed, previous=previous, as_of=_CUTOFF, max_age=_AGE
        )


@pytest.mark.parametrize(
    ("offset", "max_age", "message"),
    [
        (-1, _AGE, "post-commit"),
        (0, timedelta(seconds=3), "stale"),
    ],
)
def test_book_comparison_respects_receipts_and_staleness(
    book_pair: tuple[DepthView, DepthView], offset: int, max_age: timedelta, message: str
) -> None:
    previous, latest = book_pair
    with pytest.raises(ValueError, match=message):
        evaluate_book_features_as_of(
            (_COMPARE,),
            latest,
            previous=previous,
            as_of=_CUTOFF + timedelta(seconds=offset),
            max_age=max_age,
        )


def test_standalone_book_trade_flow_requires_a_valid_book_window(
    book_pair: tuple[DepthView, DepthView],
) -> None:
    previous, latest = book_pair
    wrong_instrument = SPOT.model_copy(update={"symbol": "OTHERUSD"})
    for invalid_previous in (
        previous.model_copy(update={"instrument": wrong_instrument}),
        previous.model_copy(update={"generation": "other-generation"}),
        previous.model_copy(update={"update_id": 10}),
        previous.model_copy(update={"available_at": _CUTOFF + timedelta(microseconds=1)}),
    ):
        with pytest.raises(ValueError):
            evaluate_book_features_as_of(
                (_TRADE,),
                latest,
                previous=invalid_previous,
                as_of=_CUTOFF,
                max_age=_AGE,
                trades=(),
                feed="trade",
            )


def test_missing_trade_input_differs_from_empty_observed_population(
    book_pair: tuple[DepthView, DepthView],
) -> None:
    previous, latest = book_pair
    with pytest.raises(ValueError):
        evaluate_book_features_as_of(
            (_ALIGNED,), latest, previous=previous, as_of=_CUTOFF, max_age=_AGE, feed="trade"
        )
    (aligned,) = evaluate_book_features_as_of(
        (_ALIGNED,), latest, previous=previous, as_of=_CUTOFF, max_age=_AGE, trades=(), feed="trade"
    )
    assert aligned.book.ofi_base == 3
    assert aligned.trade_delta_base is None
    assert aligned.trade_coverage.observed_ids == ()
    assert aligned.trade_coverage.qualification == "partial_observed"


def test_alignment_uses_half_open_window_and_revises_at_late_receipt(
    book_pair: tuple[DepthView, DepthView],
) -> None:
    previous, latest = book_pair
    rows = (
        _obs(_trade(1), event=60, commit=62),
        _obs(_trade(2, quantity="3"), event=61, commit=62),
        _obs(_trade(3, quantity="1", maker=True), event=62, commit=66),
        _obs(_trade(4), event=63, commit=64),
        _obs(_trade(5), event=62, commit=None),
    )
    (early,) = evaluate_book_features_as_of(
        (_ALIGNED,),
        latest,
        previous=previous,
        as_of=_CUTOFF,
        max_age=_AGE,
        trades=rows,
        feed="trade",
    )
    (later,) = evaluate_book_features_as_of(
        (_ALIGNED,),
        latest,
        previous=previous,
        as_of=_CUTOFF + timedelta(seconds=1),
        max_age=_AGE,
        trades=rows,
        feed="trade",
    )
    assert early.start == later.start == previous.observed_at
    assert early.end == later.end == latest.observed_at
    assert early.trade_coverage.observed_ids == (2,)
    assert later.trade_coverage.observed_ids == (2, 3)
    assert early.trade_delta_base == 3
    assert later.trade_delta_base == 2
    assert early.trade_revision != later.trade_revision


def test_book_features_reject_unknown_version(book_pair: tuple[DepthView, DepthView]) -> None:
    _, latest = book_pair
    with pytest.raises(ValueError, match="unknown feature version"):
        evaluate_book_features_as_of(
            (("orderflow.analyze_book", "01"),), latest, as_of=_CUTOFF, max_age=_AGE
        )


def test_book_features_do_not_reuse_old_implementation_for_future_version(
    book_pair: tuple[DepthView, DepthView], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, latest = book_pair
    future = replace(FEATURE_REGISTRY.definitions[_ANALYZE], version="2")
    monkeypatch.setattr(feature_book, "FEATURE_REGISTRY", FeatureRegistry((future,)))
    with pytest.raises(ValueError, match="unsupported book feature"):
        evaluate_book_features_as_of(
            ((future.id, future.version),), latest, as_of=_CUTOFF, max_age=_AGE
        )
