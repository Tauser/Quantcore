"""Round trips rebuilt from the simulator's fills (F5.3).

The same average-cost convention as the ledger, run twice: once at the fill prices and
once at the reference prices, so the gross result, the slippage and the fees of each
trade add up to its net result exactly. A reversal fill is split at the flat point: the
closing part ends one trade and the opening part starts the next, each with its share of
the fill's fee and slippage.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, localcontext

from quantcore.execution.model import CONTEXT
from quantcore.execution.orders import Fill
from quantcore.performance.contracts import BarExtreme, FundingFlow, Trade

_ZERO = Decimal(0)


class TradeError(ValueError):
    """The fills cannot be turned into consistent round trips."""


@dataclass
class _Open:
    sign: int
    opened_at: datetime
    first_bar: datetime
    last_bar: datetime
    closed_at: datetime
    qty: Decimal = _ZERO
    avg: Decimal = _ZERO
    ref_avg: Decimal = _ZERO
    closed_qty: Decimal = _ZERO
    exit_notional: Decimal = _ZERO
    gross: Decimal = _ZERO
    realized: Decimal = _ZERO
    slippage: Decimal = _ZERO
    fees: Decimal = _ZERO
    fills: int = 0
    prices: list[Decimal] = field(default_factory=list)


@dataclass(frozen=True)
class TradeBook:
    """Closed trades, the instruments still open and the funding no closed trade held."""

    trades: tuple[Trade, ...]
    open_positions: tuple[str, ...]
    unassigned_funding: Decimal


def build_trades(
    fills: Sequence[Fill],
    *,
    funding: Sequence[FundingFlow] = (),
    bars: Mapping[str, Sequence[BarExtreme]] | None = None,
) -> TradeBook:
    """Closed round trips (flat to flat) and the instruments still open at the end.

    MAE/MFE are bounds at bar resolution, relative to the entry price: the bars that
    start after the entry bar and up to the exit bar (the exit bar also holds prices
    after the exit, so the excursions can only be overstated), plus the fill prices.
    Funding counts for a trade when it is settled after the trade opens and no later
    than it closes.
    """

    ordered = sorted(fills, key=lambda f: f.filled_at)  # stable: ties keep the ledger order
    if len({f.fill_id for f in ordered}) != len(ordered):
        raise TradeError("fill ids must be unique")
    states: dict[str, _Open] = {}
    counters: dict[str, int] = {}
    done: list[tuple[str, str, _Open]] = []
    with localcontext(CONTEXT):
        for fill in ordered:
            key = fill.key
            side = 1 if fill.side == "buy" else -1
            slip_sign = Decimal(side)
            remaining = fill.quantity
            while remaining > 0:
                state = states.get(key)
                if state is None:
                    state = _Open(
                        side, fill.filled_at, fill.bar_open_at, fill.bar_open_at, fill.filled_at
                    )
                    states[key] = state
                if side == state.sign:
                    take = remaining
                    total = state.qty + take
                    state.avg = (state.avg * state.qty + fill.price * take) / total
                    state.ref_avg = (
                        state.ref_avg * state.qty + fill.reference_price * take
                    ) / total
                    state.qty = total
                else:
                    take = min(remaining, state.qty)
                    state.realized += state.sign * (fill.price - state.avg) * take
                    state.gross += state.sign * (fill.reference_price - state.ref_avg) * take
                    state.qty -= take
                    state.closed_qty += take
                    state.exit_notional += fill.price * take
                    state.last_bar = fill.bar_open_at
                    state.closed_at = fill.filled_at
                state.slippage += slip_sign * (fill.price - fill.reference_price) * take
                state.fees += fill.fee * take / fill.quantity
                state.fills += 1
                state.prices.append(fill.price)
                remaining -= take
                if side != state.sign and state.qty == 0:
                    counters[key] = counters.get(key, 0) + 1
                    done.append((f"{key}#{counters[key]}", key, state))
                    del states[key]
        flows = sorted(funding, key=lambda f: (f.at, f.key, f.amount))
        used: set[int] = set()
        trades: list[Trade] = []
        for trade_id, key, state in done:
            paid = _ZERO
            for number, flow in enumerate(flows):
                if flow.key == key and state.opened_at < flow.at <= state.closed_at:
                    paid += flow.amount
                    used.add(number)
            trades.append(_trade(trade_id, key, state, paid, bars))
        unassigned = sum((f.amount for n, f in enumerate(flows) if n not in used), _ZERO)
    open_keys = tuple(sorted(key for key, state in states.items() if state.qty != 0))
    return TradeBook(tuple(trades), open_keys, unassigned)


def _trade(
    trade_id: str,
    key: str,
    state: _Open,
    funding: Decimal,
    bars: Mapping[str, Sequence[BarExtreme]] | None,
) -> Trade:
    highs = [*state.prices]
    lows = [*state.prices]
    count = 0
    for bar in () if bars is None else bars.get(key, ()):
        if state.first_bar < bar.open_at <= state.last_bar:
            highs.append(bar.high)
            lows.append(bar.low)
            count += 1
    high, low, entry = max(highs), min(lows), state.avg
    long = state.sign > 0
    favorable, adverse = (high - entry, entry - low) if long else (entry - low, high - entry)
    net = state.realized - state.fees + funding
    notional = entry * state.closed_qty
    return Trade(
        trade_id=trade_id,
        key=key,
        side="long" if long else "short",
        opened_at=state.opened_at,
        closed_at=state.closed_at,
        quantity=state.closed_qty,
        entry_price=entry,
        exit_price=state.exit_notional / state.closed_qty,
        entry_notional=notional,
        gross_pnl=state.gross,
        slippage=state.slippage,
        fees=state.fees,
        funding=funding,
        net_pnl=net,
        net_return=net / notional,
        mae=max(adverse, _ZERO) / entry,
        mfe=max(favorable, _ZERO) / entry,
        fills=state.fills,
        bars=count,
    )
