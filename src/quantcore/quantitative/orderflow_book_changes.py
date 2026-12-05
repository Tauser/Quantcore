"""Net visible level changes and quote OFI between consecutive book observations."""

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Literal

from quantcore.domain.microstructure import MicroContract, PriceLevel, SequenceID
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction
from quantcore.quantitative.orderflow_book import (
    BookEvidence,
    BookMetrics,
    DepthView,
    _qualified,
    analyze_book,
)


class LevelChange(MicroContract):
    side: Literal["bid", "ask"]
    price: ExactDecimal
    net_base: ExactDecimal


class BookChange(BookEvidence):
    previous_update_id: int
    previous_observed_at: UTCTimestamp
    ofi_base: ExactDecimal
    spread_change: ExactDecimal
    mid_change: ExactDecimal
    top_imbalance_change: ExactDecimal
    observed_updates_per_second: ExactDecimal | None
    levels: tuple[LevelChange, ...]


def _level_changes(
    before: tuple[PriceLevel, ...], after: tuple[PriceLevel, ...], side: Literal["bid", "ask"]
) -> tuple[LevelChange, ...]:
    old = {level.price: _fraction(level.quantity) for level in before}
    new = {level.price: _fraction(level.quantity) for level in after}
    net = (
        (price, new.get(price, Fraction(0)) - old.get(price, Fraction(0)))
        for price in sorted(old.keys() | new.keys())
    )
    return tuple(
        LevelChange(side=side, price=price, net_base=_decimal(change))
        for price, change in net
        if change
    )


def compare_book(
    previous: DepthView,
    latest: DepthView,
    *,
    as_of: datetime,
    max_age: timedelta,
    top_n: int = 5,
) -> BookChange:
    """Compare adjacent, replayed views from the same known price envelope."""
    return _compare_book(previous, latest, as_of=as_of, max_age=max_age, top_n=top_n)


def _compare_book(
    previous: DepthView,
    latest: DepthView,
    *,
    as_of: datetime,
    max_age: timedelta,
    top_n: int,
    latest_metrics: BookMetrics | None = None,
) -> BookChange:
    """Reuse latest metrics when calculated for the same view, cutoff and top N."""
    _validate_pair(previous, latest)
    before = analyze_book(previous, as_of=as_of, max_age=max_age, top_n=top_n)
    after = latest_metrics
    if after is None:
        after = analyze_book(latest, as_of=as_of, max_age=max_age, top_n=top_n)
    _validate_adjacency(before, after, latest.predecessor)
    old_bid, new_bid = (
        max(view.bids, key=lambda level: level.price) for view in (previous, latest)
    )
    old_ask, new_ask = (
        min(view.asks, key=lambda level: level.price) for view in (previous, latest)
    )
    ofi = (
        (new_bid.price >= old_bid.price) * _fraction(new_bid.quantity)
        - (new_bid.price <= old_bid.price) * _fraction(old_bid.quantity)
        - (new_ask.price <= old_ask.price) * _fraction(new_ask.quantity)
        + (new_ask.price >= old_ask.price) * _fraction(old_ask.quantity)
    )
    duration = (after.observed_at - before.observed_at) // timedelta(microseconds=1)
    return BookChange(
        instrument=after.instrument,
        generation=after.generation,
        update_id=after.update_id,
        as_of=after.as_of,
        observed_at=after.observed_at,
        available_at=max(before.available_at, after.available_at),
        bid_floor=after.bid_floor,
        ask_ceiling=after.ask_ceiling,
        previous_update_id=before.update_id,
        previous_observed_at=before.observed_at,
        ofi_base=_decimal(ofi),
        spread_change=_decimal(Fraction(after.spread) - Fraction(before.spread)),
        mid_change=_decimal(Fraction(after.mid) - Fraction(before.mid)),
        top_imbalance_change=_decimal(
            Fraction(after.top_imbalance) - Fraction(before.top_imbalance)
        ),
        observed_updates_per_second=_decimal(Fraction(1_000_000, duration)) if duration else None,
        levels=(
            *_level_changes(previous.bids, latest.bids, "bid"),
            *_level_changes(previous.asks, latest.asks, "ask"),
        ),
    )


def _validate_pair(previous: DepthView, latest: DepthView) -> None:
    if (
        latest.instrument != previous.instrument
        or latest.generation != previous.generation
        or latest.bid_floor != previous.bid_floor
        or latest.ask_ceiling != previous.ask_ceiling
        or latest.observed_at < previous.observed_at
    ):
        raise ValueError("book dynamics require one ordered generation and observed range")


def _validate_adjacency(
    before: BookEvidence, after: BookEvidence, predecessor: SequenceID | None
) -> None:
    if after.update_id <= before.update_id:
        raise ValueError("book dynamics require increasing update IDs")
    if predecessor != before.update_id:
        raise ValueError("book dynamics require a proven immediate predecessor")


def _validate_book_window(
    previous: DepthView, latest: DepthView, *, as_of: datetime, max_age: timedelta
) -> None:
    """Qualify both endpoints of a trade window anchored by book observations."""
    _validate_pair(previous, latest)
    before, _, _ = _qualified(previous, as_of, max_age)
    after, _, _ = _qualified(latest, as_of, max_age)
    _validate_adjacency(before, after, latest.predecessor)
