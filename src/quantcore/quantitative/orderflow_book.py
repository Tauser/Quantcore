"""Point-in-time measurements of one bounded, reconstructed order book.

Prices are quote/base, quantities are base, notionals are quote. Both public
functions require a synchronized generation, a post-commit receipt visible at
the cutoff, and a fresh observation. No reconstruction or I/O occurs here.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import Field, TypeAdapter

from quantcore.domain.microstructure import (
    MicroContract,
    MicroInstrument,
    PriceLevel,
    SequenceID,
)
from quantcore.domain.ohlcv import ExactDecimal, PositivePrice, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction

_STAMP = TypeAdapter[datetime](UTCTimestamp)
_ZERO = Fraction(0)
_BPS = 10000
type _Levels = tuple[tuple[Fraction, Fraction], ...]


class DepthView(MicroContract):
    """The observed price envelope comes from the originating snapshot."""

    instrument: MicroInstrument
    generation: str = Field(min_length=1)
    update_id: SequenceID | None
    predecessor: SequenceID | None = None
    state: Literal["synchronized", "initializing", "invalid", "disconnected"]
    observed_at: UTCTimestamp
    available_at: UTCTimestamp | None
    bid_floor: PositivePrice
    ask_ceiling: PositivePrice
    bids: tuple[PriceLevel, ...]
    asks: tuple[PriceLevel, ...]


class BookEvidence(MicroContract):
    version: Literal["1"] = "1"
    instrument: MicroInstrument
    generation: str
    update_id: SequenceID
    observed_at: UTCTimestamp
    available_at: UTCTimestamp
    as_of: UTCTimestamp
    bid_floor: PositivePrice
    ask_ceiling: PositivePrice


class SideDepth(MicroContract):
    levels: int
    base: ExactDecimal
    quote: ExactDecimal
    complete: bool


class BookMetrics(BookEvidence):
    bid: ExactDecimal
    ask: ExactDecimal
    mid: ExactDecimal
    spread: ExactDecimal
    spread_ratio: ExactDecimal
    spread_bps: ExactDecimal
    microprice: ExactDecimal
    top_n: int
    top_bid: SideDepth
    top_ask: SideDepth
    top_imbalance: ExactDecimal
    weighted_imbalance: ExactDecimal
    bid_concentration: ExactDecimal
    ask_concentration: ExactDecimal
    band_bps: ExactDecimal
    band_bid: SideDepth
    band_ask: SideDepth


class ExecutionEstimate(BookEvidence):
    model: Literal["hypothetical_visible_depth"] = "hypothetical_visible_depth"
    side: Literal["buy", "sell"]
    requested_base: ExactDecimal
    filled_base: ExactDecimal
    unfilled_base: ExactDecimal
    status: Literal["full_visible", "partial_visible"]
    quote_notional: ExactDecimal
    average_price: ExactDecimal
    last_price: ExactDecimal
    levels_used: int
    slippage_bps: ExactDecimal
    impact_bps: ExactDecimal


def _levels(side: tuple[PriceLevel, ...], *, bid: bool) -> _Levels:
    levels = tuple(sorted(((_fraction(x.price), _fraction(x.quantity)) for x in side), reverse=bid))
    if not levels or any(q <= 0 for _, q in levels) or len({p for p, _ in levels}) != len(levels):
        raise ValueError("reconstructed sides require distinct positive, nonempty levels")
    return levels


def _qualified(
    view: DepthView, as_of: datetime, max_age: timedelta
) -> tuple[BookEvidence, _Levels, _Levels]:
    cutoff = _STAMP.validate_python(as_of)
    if max_age <= timedelta(0):
        raise ValueError("maximum book age must be positive")
    if view.state != "synchronized" or view.update_id is None:
        raise ValueError("book generation is not synchronized")
    if view.available_at is None or not view.observed_at <= view.available_at <= cutoff:
        raise ValueError("a qualified post-commit receipt must be visible at the cutoff")
    if cutoff - view.observed_at > max_age:
        raise ValueError("book observation is stale")
    bids, asks = _levels(view.bids, bid=True), _levels(view.asks, bid=False)
    if bids[0][0] >= asks[0][0]:
        raise ValueError("crossed or locked book")
    if bids[-1][0] < view.bid_floor or asks[-1][0] > view.ask_ceiling:
        raise ValueError("levels outside observed snapshot range")
    evidence = BookEvidence(
        instrument=view.instrument,
        generation=view.generation,
        update_id=view.update_id,
        observed_at=view.observed_at,
        available_at=view.available_at,
        as_of=cutoff,
        bid_floor=view.bid_floor,
        ask_ceiling=view.ask_ceiling,
    )
    return evidence, bids, asks


def _depth(levels: _Levels, *, complete: bool) -> SideDepth:
    return SideDepth(
        levels=len(levels),
        base=_decimal(sum((qty for _, qty in levels), _ZERO)),
        quote=_decimal(sum((price * qty for price, qty in levels), _ZERO)),
        complete=complete,
    )


def analyze_book(
    view: DepthView,
    *,
    as_of: datetime,
    max_age: timedelta,
    top_n: int = 5,
    band_bps: Decimal = Decimal(10),
) -> BookMetrics:
    """Top-N imbalance uses base volume. HHI sums squared within-side volume shares.

    Weighted imbalance uses the same N observed levels on each side. For price
    at distance d from mid, its weight is proportional to max(d) + spread - d
    across both selected sides. Band totals include prices whose distance from
    mid is at most band_bps. Complete flags refer to the requested depth only.
    The L1 microprice weights each best price by the opposite queue size.
    """
    width = _fraction(band_bps)
    if type(top_n) is not int or top_n < 1 or width < 0:
        raise ValueError("top_n must be a positive integer and band_bps nonnegative")
    evidence, bids, asks = _qualified(view, as_of, max_age)
    (bid, bid_size), (ask, ask_size) = bids[0], asks[0]
    mid, spread = (bid + ask) / 2, ask - bid
    near_bids, near_asks = bids[:top_n], asks[:top_n]
    bid_base, ask_base = (sum((q for _, q in side), _ZERO) for side in (near_bids, near_asks))
    radius = max(mid - near_bids[-1][0], near_asks[-1][0] - mid) + spread
    bid_weight, ask_weight = (
        sum((q * (radius - abs(p - mid)) for p, q in side), _ZERO)
        for side in (near_bids, near_asks)
    )
    band = mid * width / _BPS
    lower, upper = mid - band, mid + band
    return BookMetrics(
        **evidence.model_dump(),
        bid=_decimal(bid),
        ask=_decimal(ask),
        mid=_decimal(mid),
        spread=_decimal(spread),
        spread_ratio=_decimal(spread / mid),
        spread_bps=_decimal(spread * _BPS / mid),
        microprice=_decimal((ask * bid_size + bid * ask_size) / (bid_size + ask_size)),
        top_n=top_n,
        top_bid=_depth(near_bids, complete=len(near_bids) == top_n),
        top_ask=_depth(near_asks, complete=len(near_asks) == top_n),
        top_imbalance=_decimal((bid_base - ask_base) / (bid_base + ask_base)),
        weighted_imbalance=_decimal((bid_weight - ask_weight) / (bid_weight + ask_weight)),
        bid_concentration=_decimal(sum((q * q for _, q in near_bids), _ZERO) / bid_base**2),
        ask_concentration=_decimal(sum((q * q for _, q in near_asks), _ZERO) / ask_base**2),
        band_bps=band_bps,
        band_bid=_depth(tuple(x for x in bids if lower <= x[0]), complete=lower >= view.bid_floor),
        band_ask=_depth(
            tuple(x for x in asks if x[0] <= upper), complete=upper <= view.ask_ceiling
        ),
    )


def estimate_execution(
    view: DepthView,
    *,
    side: Literal["buy", "sell"],
    quantity: Decimal,
    as_of: datetime,
    max_age: timedelta,
) -> ExecutionEstimate:
    """Walk visible opposing queues in price order with no replenishment or fees.

    Slippage is signed adverse VWAP distance from the initial executable quote
    in bps of that quote. Impact is signed adverse VWAP distance from the initial
    mid in bps of mid. Both describe only the hypothetical filled portion.
    """
    requested = _fraction(quantity)
    if requested <= 0 or side not in ("buy", "sell"):
        raise ValueError("execution estimate requires a positive base quantity and buy/sell side")
    evidence, bids, asks = _qualified(view, as_of, max_age)
    levels, sign = (asks, 1) if side == "buy" else (bids, -1)
    remaining, notional = requested, _ZERO
    levels_used = 0
    for price, size in levels:
        levels_used += 1
        take = min(size, remaining)
        notional += take * price
        remaining -= take
        if not remaining:
            break
    filled = requested - remaining
    vwap, start_price, mid = notional / filled, levels[0][0], (bids[0][0] + asks[0][0]) / 2
    return ExecutionEstimate(
        **evidence.model_dump(),
        side=side,
        requested_base=quantity,
        filled_base=_decimal(filled),
        unfilled_base=_decimal(remaining),
        status="partial_visible" if remaining else "full_visible",
        quote_notional=_decimal(notional),
        average_price=_decimal(vwap),
        last_price=_decimal(price),
        levels_used=levels_used,
        slippage_bps=_decimal(sign * (vwap - start_price) * _BPS / start_price),
        impact_bps=_decimal(sign * (vwap - mid) * _BPS / mid),
    )
