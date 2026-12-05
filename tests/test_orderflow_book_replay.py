"""Synthetic book replay, cutoffs, level changes and manual OFI references."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_microstructure import NOW, SPOT, delta, level, snapshot

from quantcore.domain.microstructure import BookState, MicroObservation, Provenance
from quantcore.market_data.book_evidence import replay_book_depth
from quantcore.market_data.order_book import LocalBook
from quantcore.quantitative.orderflow import compare_observed_flow
from quantcore.quantitative.orderflow_book_changes import BookChange, compare_book
from quantcore.quantitative.orderflow_trades import trade_flow

pytestmark = pytest.mark.synthetic


def _record(data, offset, receipt):
    received = NOW + timedelta(seconds=offset)
    return MicroObservation(
        instrument=SPOT,
        data=data,
        provenance=Provenance(
            transport="local",
            resource="synthetic",
            coverage="local_state" if isinstance(data, BookState) else "bounded_depth",
            received_at=received,
            processed_at=received,
            precommit_at=received,
            committed_at=NOW + timedelta(seconds=receipt),
            quality="qualified",
        ),
    )


def _sequence(*, seed_receipt=1):
    seed = snapshot()
    first = delta(11, 11, bids=(level("9", "3"),))
    second = delta(12, 12, bids=(level("9", "5"),), asks=(level("10", "0"),))
    book = LocalBook("spot", seed)
    first_state, second_state = book.apply(first), book.apply(second)
    return (
        _record(seed, 0, seed_receipt),
        _record(first, 1, 2),
        _record(first_state, 1, 3),
        _record(second, 3, 4),
        _record(second_state, 3, 5),
    )


def test_replay_requires_all_receipts_and_preserves_prefix():
    rows = _sequence(seed_receipt=7)
    early = tuple(replay_book_depth(rows, instrument=SPOT, as_of=NOW + timedelta(seconds=6)))
    assert not early
    later = tuple(replay_book_depth(rows, instrument=SPOT, as_of=NOW + timedelta(seconds=7)))
    assert len(later) == 2
    assert {row.available_at for row in later} == {NOW + timedelta(seconds=7)}
    assert not tuple(
        replay_book_depth((rows[0], *rows[2:]), instrument=SPOT, as_of=NOW + timedelta(seconds=7))
    )


def test_adjacent_quote_ofi_and_net_levels():
    rows = _sequence()
    cutoff = NOW + timedelta(seconds=5)
    before, after = replay_book_depth(rows, instrument=SPOT, as_of=cutoff)
    result = compare_book(before, after, as_of=cutoff, max_age=timedelta(seconds=5))
    assert result.ofi_base == 3  # two more base at the best bid, one removed at old best ask
    assert result.spread_change == 1
    assert result.mid_change == Decimal("0.5")
    assert result.observed_updates_per_second == Decimal("0.5")
    assert [(item.side, item.price, item.net_base) for item in result.levels] == [
        ("bid", Decimal(9), Decimal(2)),
        ("ask", Decimal(10), Decimal(-1)),
    ]
    assert BookChange.model_validate_json(result.model_dump_json()) == result
    empty_flow = trade_flow(
        (),
        instrument=SPOT,
        feed="trade",
        start=before.observed_at,
        end=after.observed_at,
        as_of=cutoff,
    )
    aligned = compare_observed_flow(result, empty_flow)
    assert aligned.book.ofi_base == 3 and aligned.trade_delta_base is None
    with pytest.raises(ValueError, match="same instrument, window and decision cutoff"):
        compare_observed_flow(result, empty_flow.model_copy(update={"end": cutoff}))
    with pytest.raises(ValueError, match="ordered generation"):
        compare_book(
            before,
            after.model_copy(update={"generation": "other"}),
            as_of=cutoff,
            max_age=timedelta(seconds=5),
        )
    with pytest.raises(ValueError, match="receipt"):
        compare_book(
            before, after, as_of=cutoff - timedelta(seconds=1), max_age=timedelta(seconds=5)
        )


def test_unreleased_intermediate_state_prevents_false_adjacency():
    rows = _sequence()
    book = LocalBook("spot", snapshot())
    book.apply(rows[1].data)
    book.apply(rows[3].data)
    third_delta = delta(13, 15, bids=(level("9", "4"),))
    third_state = book.apply(third_delta)
    rows = (
        *rows[:4],
        _record(rows[4].data, 3, 20),
        _record(third_delta, 5, 5),
        _record(third_state, 5, 6),
    )
    cutoff = NOW + timedelta(seconds=6)
    first, third = replay_book_depth(rows, instrument=SPOT, as_of=cutoff)
    assert (first.update_id, third.predecessor, third.update_id) == (11, 12, 15)
    with pytest.raises(ValueError, match="proven immediate predecessor"):
        compare_book(first, third, as_of=cutoff, max_age=timedelta(seconds=10))
    later = NOW + timedelta(seconds=20)
    first, second, third = replay_book_depth(rows, instrument=SPOT, as_of=later)
    assert compare_book(first, second, as_of=later, max_age=timedelta(seconds=30)).ofi_base == 3
    assert compare_book(second, third, as_of=later, max_age=timedelta(seconds=30)).ofi_base == -1
