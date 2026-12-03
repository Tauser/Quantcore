"""Synthetic bounded-depth books with hand-calculated quotes, depth and fills."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from quantcore.domain.microstructure import MicroInstrument, PriceLevel
from quantcore.quantitative.orderflow_book import (
    BookMetrics,
    DepthView,
    ExecutionEstimate,
    analyze_book,
    estimate_execution,
)

pytestmark = pytest.mark.synthetic
D = Decimal
OBS = datetime(2026, 1, 1, tzinfo=UTC)
COMMIT = OBS + timedelta(seconds=2)
AGE = timedelta(seconds=3)


def level(price: int, size: int) -> PriceLevel:
    return PriceLevel(price=D(price), quantity=D(size))


def view() -> DepthView:
    return DepthView(
        instrument=MicroInstrument(
            market="spot", symbol="AAAZZZ", base_asset="AAA", quote_asset="ZZZ"
        ),
        generation="synthetic-snapshot",
        update_id=13,
        state="synchronized",
        observed_at=OBS,
        available_at=COMMIT,
        bid_floor=D(97),
        ask_ceiling=D(104),
        bids=(level(97, 1), level(99, 3)),
        asks=(level(103, 3), level(101, 1)),
    )


def test_visible_quotes_and_bounded_depth_by_level_and_distance() -> None:
    result = analyze_book(view(), as_of=COMMIT, max_age=AGE, top_n=2, band_bps=D(100))
    assert (result.bid, result.ask, result.mid, result.microprice) == (99, 101, 100, D("100.5"))
    assert (result.spread, result.spread_ratio, result.spread_bps) == (2, D(".02"), 200)
    assert (result.top_bid.base, result.top_bid.quote, result.top_bid.levels) == (4, 394, 2)
    assert (result.top_ask.base, result.top_ask.quote, result.top_ask.levels) == (4, 410, 2)
    assert result.top_bid.complete and result.top_ask.complete
    assert (result.band_bid.base, result.band_ask.base) == (3, 1)
    assert result.band_bid.complete and result.band_ask.complete
    assert result.top_imbalance == 0
    # Distances are 1 and 3. Distance weights are proportional to 4 and 2.
    # Weighted buy volume 14 vs sell 10 -> imbalance 4/24.
    with localcontext(prec=50):
        assert result.weighted_imbalance == D(1) / 6
    assert result.bid_concentration == result.ask_concentration == D(".625")
    assert result.instrument == view().instrument and result.update_id == 13
    assert BookMetrics.model_validate_json(result.model_dump_json()) == result


def test_partial_coverage_and_empty_narrow_band_are_distinct() -> None:
    result = analyze_book(view(), as_of=COMMIT, max_age=AGE, top_n=3, band_bps=D(350))
    assert not result.top_bid.complete and not result.top_ask.complete
    assert not result.band_bid.complete and result.band_ask.complete
    assert (result.band_bid.base, result.band_ask.base) == (4, 4)
    narrow = analyze_book(view(), as_of=COMMIT, max_age=AGE, top_n=1, band_bps=D(25))
    assert narrow.top_imbalance == narrow.weighted_imbalance == D(".5")
    assert narrow.bid_concentration == narrow.ask_concentration == 1
    assert narrow.band_bid.base == narrow.band_ask.base == 0
    assert narrow.band_bid.complete and narrow.band_ask.complete


@pytest.mark.parametrize(
    ("side", "requested", "filled", "unfilled", "notional", "last", "slip_ref", "impact_ref"),
    [
        ("buy", "3", 3, 0, 307, 103, 101, 100),
        ("sell", "5", 4, 1, 394, 97, 99, 100),
        ("buy", ".5", D(".5"), 0, D("50.5"), 101, 101, 100),
    ],
)
def test_hypothetical_price_priority_with_partial_depth(
    side, requested, filled, unfilled, notional, last, slip_ref, impact_ref
) -> None:
    result = estimate_execution(view(), side=side, quantity=D(requested), as_of=COMMIT, max_age=AGE)
    assert result.status == ("full_visible" if unfilled == 0 else "partial_visible")
    assert (result.filled_base, result.unfilled_base, result.quote_notional) == (
        filled,
        unfilled,
        notional,
    )
    assert result.model == "hypothetical_visible_depth"
    assert result.last_price == last and result.levels_used == (1 if requested == ".5" else 2)
    with localcontext(prec=65):
        expected = D(notional) / filled
        sign = 1 if side == "buy" else -1
        assert abs(result.average_price - expected) < D("1e-46")
        assert abs(result.slippage_bps - sign * (expected / slip_ref - 1) * 10000) < D("1e-45")
        assert abs(result.impact_bps - sign * (expected / impact_ref - 1) * 10000) < D("1e-45")
    assert ExecutionEstimate.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"available_at": None}, "post-commit"),
        ({"available_at": COMMIT + timedelta(microseconds=1)}, "post-commit"),
        ({"observed_at": COMMIT + timedelta(seconds=1)}, "post-commit"),
        ({"observed_at": COMMIT - AGE - timedelta(microseconds=1)}, "stale"),
        ({"state": "disconnected"}, "synchronized"),
        ({"update_id": None}, "synchronized"),
        ({"bids": (level(101, 1),)}, "crossed"),
        ({"bids": (level(102, 1),)}, "crossed"),
        ({"asks": ()}, "nonempty"),
        ({"asks": (level(102, 0),)}, "nonempty"),
        ({"asks": (level(102, 1), level(102, 2))}, "distinct"),
        ({"bid_floor": D(98)}, "range"),
        ({"ask_ceiling": D(102)}, "range"),
    ],
)
def test_invalid_view_never_publishes_depth_or_price(updates, message) -> None:
    book = view().model_copy(update=updates)
    with pytest.raises(ValueError, match=message):
        analyze_book(book, as_of=COMMIT, max_age=AGE)
    with pytest.raises(ValueError, match=message):
        estimate_execution(book, side="buy", quantity=D(1), as_of=COMMIT, max_age=AGE)


def test_staleness_boundary_and_decimal_arithmetic_ignore_ambient_context() -> None:
    with localcontext(prec=2):
        result = analyze_book(view(), as_of=OBS + AGE, max_age=AGE, top_n=2)
        assert result.microprice == D("100.5") and result.top_bid.quote == 394
    with pytest.raises(ValueError, match="stale"):
        analyze_book(view(), as_of=OBS + AGE + timedelta(microseconds=1), max_age=AGE)


@pytest.mark.parametrize(
    "arguments",
    [{"top_n": True}, {"top_n": 0}, {"band_bps": 0.1}, {"band_bps": D(-1)}, {"band_bps": D("NaN")}],
)
def test_invalid_depth_arguments(arguments) -> None:
    with pytest.raises(ValueError):
        analyze_book(view(), as_of=COMMIT, max_age=AGE, **arguments)


@pytest.mark.parametrize("quantity", [True, 1.1, D(-1), D(0), D("Infinity")])
def test_execution_requires_exact_positive_quantity(quantity) -> None:
    with pytest.raises(ValueError):
        estimate_execution(view(), side="buy", quantity=quantity, as_of=COMMIT, max_age=AGE)
