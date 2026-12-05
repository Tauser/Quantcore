"""Cumulative signed volume over one observed population and explicit reset origin."""

from datetime import datetime, timedelta
from fractions import Fraction

from quantcore.domain.microstructure import MicroContract
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction
from quantcore.quantitative.orderflow_trades import TradeSelection, TradeWindow

_ZERO = Fraction(0)


class CumulativeTradeDelta(MicroContract):
    trade_id: int
    event_at: UTCTimestamp
    available_at: UTCTimestamp
    reset_at: UTCTimestamp
    base: ExactDecimal
    quote: ExactDecimal


class CumulativeVolumeDelta(TradeWindow):
    reset_every: timedelta | None
    points: tuple[CumulativeTradeDelta, ...]


def cumulative_volume_delta(
    selection: TradeSelection, *, reset_every: timedelta | None = None
) -> CumulativeVolumeDelta:
    """Use selection.start as origin; missing events never introduce synthetic points."""
    if reset_every is not None and (
        not isinstance(reset_every, timedelta) or reset_every <= timedelta(0)
    ):
        raise ValueError("CVD reset cadence must be a positive timedelta")
    points: list[CumulativeTradeDelta] = []
    if selection.records and not selection.coverage.conflicts:
        base = quote = _ZERO
        previous_reset: datetime | None = None
        available_at = selection.start
        for trade in selection.records:
            reset_at = selection.start
            if reset_every is not None:
                period = (trade.event_at - selection.start) // reset_every
                reset_at += period * reset_every
            if reset_at != previous_reset:
                base = quote = _ZERO
                available_at = reset_at
                previous_reset = reset_at
            signed = _fraction(trade.quantity)
            if trade.aggressor_side == "sell":
                signed = -signed
            base += signed
            quote += signed * _fraction(trade.price)
            available_at = max(available_at, trade.available_at)
            points.append(
                CumulativeTradeDelta(
                    trade_id=trade.id,
                    event_at=trade.event_at,
                    available_at=available_at,
                    reset_at=reset_at,
                    base=_decimal(base),
                    quote=_decimal(quote),
                )
            )
    return CumulativeVolumeDelta(
        **selection.model_dump(exclude={"records"}),
        reset_every=reset_every,
        points=tuple(points),
    )
