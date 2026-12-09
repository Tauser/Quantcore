"""Bar-level execution simulator with explicit costs and uncertainty (F5.2).

The simulator sees one candle at a time, in availability order, and knows nothing the
candle does not show. Causal rules:

- An order is live ``latency`` after submission. A bar can fill it only if the bar
  *starts* at or after that instant: a bar that straddles activation is skipped, since
  the price path inside it is unknown.
- A cancel is also delayed by the latency, and a bar that starts before it takes effect
  may still fill the order (the cancel race is lost, not won).
- A visible book never guarantees a fill. A resting limit has an unknown queue position
  and fills only when price trades through it by ``limit_penetration_rate``; a touch is
  counted, not filled. Fill size is capped by a share of the bar volume, shared by every
  order of the bar, and by a share of the visible book.
- A candle that could have gone either way is resolved against the portfolio
  (``adverse``): protective stops before markets, entries and targets, a child stop may
  fire in the bar its parent filled, a child target never does, and when a stop and a
  target are both touched the stop fills. ``favorable`` exists only as the opposite
  bound of a sensitivity run and is labelled non-conservative in every fill.
- Fills are stamped at the bar end (the instant inside the bar is unknown) and become
  known at the bar's availability.

Risk integration: unless disabled, an order that can open or add exposure must cite a
registered Risk Engine approval for the same instrument and side and stay inside the
approved quantity. Nothing here reaches a venue.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from typing import Self

from pydantic import BaseModel, ConfigDict

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.execution.ledger import Ledger, LedgerEntry
from quantcore.execution.model import CONTEXT, ExecutionModel
from quantcore.execution.orders import (
    TERMINAL,
    Fill,
    Order,
    OrderEvent,
    OrderReport,
    OrderStatus,
)
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk.contracts import BookState, InstrumentSpec, Text
from quantcore.risk.decision import RiskDecision

_ZERO = Decimal(0)
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class SimulationError(RuntimeError):
    """The simulator was driven against its causal contract."""


@dataclass
class _Approval:
    key: str
    side: str
    quantity: Decimal
    as_of: datetime
    used: Decimal = _ZERO


@dataclass
class _Record:
    order: Order
    status: OrderStatus
    active_at: datetime | None
    filled: Decimal = _ZERO
    notional: Decimal = _ZERO
    fees: Decimal = _ZERO
    triggered: bool = False
    reserved: bool = False
    cancel_at: datetime | None = None
    blocked: int = 0
    fills: int = 0
    events: list[OrderEvent] = field(default_factory=list)

    @property
    def remaining(self) -> Decimal:
        return self.order.quantity - self.filled

    @property
    def live(self) -> bool:
        return self.status not in TERMINAL


class RecordSnapshot(BaseModel):
    model_config = _Frozen

    order: Order
    status: OrderStatus
    active_at: UTCTimestamp | None
    filled: ExactDecimal
    notional: ExactDecimal
    fees: ExactDecimal
    triggered: bool
    reserved: bool
    cancel_at: UTCTimestamp | None
    blocked: int
    fills: int
    events: tuple[OrderEvent, ...]


class ApprovalSnapshot(BaseModel):
    model_config = _Frozen

    decision_id: Text
    key: Text
    side: Text
    quantity: ExactDecimal
    as_of: UTCTimestamp
    used: ExactDecimal


class SimulatorSnapshot(BaseModel):
    """Everything the simulator remembers; the ledger has its own snapshot."""

    model_config = _Frozen

    model_fingerprint: Text
    require_risk_approval: bool
    clock: UTCTimestamp | None
    marks: tuple[tuple[Text, ExactDecimal], ...]
    last_open: tuple[tuple[Text, UTCTimestamp], ...]
    records: tuple[RecordSnapshot, ...]
    approvals: tuple[ApprovalSnapshot, ...]
    liquidations: tuple[LedgerEntry, ...]


def _floor(value: Decimal, step: Decimal) -> Decimal:
    with localcontext(CONTEXT):
        return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def _round_price(value: Decimal, tick: Decimal, side: str) -> Decimal:
    """Round against the trader: a buy pays up to the next tick, a sell receives less."""

    with localcontext(CONTEXT):
        rounding = ROUND_CEILING if side == "buy" else ROUND_FLOOR
        return (value / tick).to_integral_value(rounding=rounding) * tick


class ExecutionSimulator:
    """Orders, fills and the ledger they feed, advanced one candle at a time."""

    def __init__(
        self,
        model: ExecutionModel,
        specs: Sequence[InstrumentSpec],
        ledger: Ledger,
        *,
        require_risk_approval: bool = True,
    ) -> None:
        self.model = model
        self.specs = {spec.key: spec for spec in specs}
        self.ledger = ledger
        self.require_risk_approval = require_risk_approval
        self.clock: datetime | None = None
        self.marks: dict[str, Decimal] = {}
        self.liquidations: list[LedgerEntry] = []
        self._records: dict[str, _Record] = {}
        self._approvals: dict[str, _Approval] = {}
        self._last_open: dict[str, datetime] = {}
        self._fingerprint = model.fingerprint()

    # ----------------------------------------------------------------- approvals

    def register_approval(self, decision: RiskDecision) -> None:
        """Make an admitted Risk Engine decision citable by the orders that execute it."""

        if decision.outcome not in ("approve", "reduce") or decision.sizing is None:
            raise SimulationError("only an approved or reduced decision authorizes orders")
        if decision.direction is None:
            raise SimulationError("an approved decision has a direction")
        key = f"{decision.venue}|{decision.market}|{decision.instrument}"
        side = "buy" if decision.direction == "long" else "sell"
        approval = _Approval(key, side, decision.sizing.approved_quantity, decision.as_of)
        existing = self._approvals.setdefault(decision.decision_id, approval)
        if (existing.key, existing.side, existing.quantity) != (key, side, approval.quantity):
            raise SimulationError("an approval id cannot change content")

    # ------------------------------------------------------------------- orders

    def _advance(self, at: datetime) -> None:
        if self.clock is not None and at < self.clock:
            raise SimulationError("the simulator clock cannot move backwards")
        self.clock = at

    def _event(
        self,
        rec: _Record,
        at: datetime,
        status: OrderStatus,
        reason: str | None = None,
        quantity: Decimal = _ZERO,
    ) -> None:
        rec.status = status
        rec.events.append(
            OrderEvent(
                order_id=rec.order.order_id, at=at, status=status, reason=reason, quantity=quantity
            )
        )

    def _close(self, rec: _Record, at: datetime, status: OrderStatus, reason: str) -> None:
        if not rec.live:
            return
        approval = self._approvals.get(rec.order.risk_decision_id or "")
        if approval is not None and rec.reserved and rec.remaining > 0:
            approval.used -= rec.remaining
        self._event(rec, at, status, reason)
        for child in self._records.values():
            if child.order.parent_id == rec.order.order_id and child.status == "pending":
                self._close(child, at, "canceled", "parent_canceled")

    def _validate(self, order: Order) -> str | None:
        spec = self.specs.get(order.key)
        if order.type not in self.model.enabled_types:
            return "type_disabled"
        if spec is None:
            return "spec_missing"
        if order.expires_at is not None and order.expires_at <= order.submitted_at:
            return "expiry_not_after_submission"
        for price in (order.limit_price, order.stop_price):
            if price is not None and not _multiple(price, spec.tick_size):
                return "tick_violation"
        if not _multiple(order.quantity, spec.lot_size):
            return "lot_violation"
        if not order.reduce_only:
            if order.quantity < spec.min_quantity:
                return "below_minimum"
            reference = order.limit_price or order.stop_price or self.marks.get(order.key)
            if reference is not None and order.quantity * reference < spec.min_notional:
                return "below_min_notional"
        if order.parent_id is not None:
            parent = self._records.get(order.parent_id)
            if parent is None or parent.order.key != order.key or not parent.live:
                return "parent_unknown"
            if parent.order.quantity != order.quantity or parent.order.side == order.side:
                return "bracket_mismatch"
        elif (
            order.reduce_only
            and self.ledger.quantity(order.key) == 0
            and not any(
                r.live and r.order.key == order.key and not r.order.reduce_only
                for r in self._records.values()
            )
        ):
            return "reduce_only_without_position"
        if not order.reduce_only and self.require_risk_approval:
            approval = self._approvals.get(order.risk_decision_id or "")
            if approval is None:
                return "risk_approval_missing"
            if (approval.key, approval.side) != (order.key, order.side):
                return "risk_approval_missing"
            if order.submitted_at < approval.as_of:
                return "approval_not_yet_known"
            if approval.used + order.quantity > approval.quantity:
                return "exceeds_approval"
        if order.type == "limit" and order.limit_price is not None:
            for rec in self._records.values():
                other = rec.order
                if not rec.live or other.key != order.key or other.type != "limit":
                    continue
                if other.side == order.side or (
                    order.oco_group is not None and other.oco_group == order.oco_group
                ):
                    continue
                assert other.limit_price is not None
                crossed = (
                    order.limit_price >= other.limit_price
                    if order.side == "buy"
                    else order.limit_price <= other.limit_price
                )
                if crossed:
                    return "self_cross"
        return None

    def submit(self, order: Order) -> OrderReport:
        """Register an order; the same order again is a no-op, another one is an error."""

        existing = self._records.get(order.order_id)
        if existing is not None:
            if existing.order.fingerprint() != order.fingerprint():
                raise SimulationError(f"order {order.order_id} already exists with other content")
            return self.report(order.order_id)
        self._advance(order.submitted_at)
        rec = _Record(order, "pending", None)
        self._records[order.order_id] = rec
        reason = self._validate(order)
        if reason is not None:
            self._event(rec, order.submitted_at, "rejected", reason)
            self._close_children(rec, order.submitted_at)
            return self.report(order.order_id)
        if order.parent_id is None:
            rec.active_at = order.submitted_at + self.model.latency
            self._event(rec, order.submitted_at, "working")
        else:
            self._event(rec, order.submitted_at, "pending")
        approval = self._approvals.get(order.risk_decision_id or "")
        if approval is not None and not order.reduce_only:
            approval.used += order.quantity
            rec.reserved = True
        return self.report(order.order_id)

    def _close_children(self, rec: _Record, at: datetime) -> None:
        for child in self._records.values():
            if child.order.parent_id == rec.order.order_id and child.status == "pending":
                self._close(child, at, "canceled", "parent_canceled")

    def cancel(self, order_id: str, at: datetime) -> OrderReport:
        """Ask to cancel; a live order stays fillable until the cancel takes effect."""

        rec = self._records.get(order_id)
        if rec is None:
            raise SimulationError(f"unknown order {order_id}")
        self._advance(at)
        if not rec.live:
            return self.report(order_id)
        if rec.status == "pending":
            self._close(rec, at, "canceled", "requested")
        else:
            effective = at + self.model.latency
            rec.cancel_at = effective if rec.cancel_at is None else min(rec.cancel_at, effective)
        return self.report(order_id)

    def report(self, order_id: str) -> OrderReport:
        rec = self._records[order_id]
        average = None if rec.filled == 0 else rec.notional / rec.filled
        return OrderReport(
            order=rec.order,
            status=rec.status,
            filled=rec.filled,
            remaining=rec.remaining if rec.live else _ZERO,
            average_price=average,
            fees=rec.fees,
            queue_blocked_bars=rec.blocked,
            events=tuple(rec.events),
        )

    def reports(self) -> tuple[OrderReport, ...]:
        return tuple(self.report(order_id) for order_id in sorted(self._records))

    def event_counts(self) -> dict[str, int]:
        """Number of lifecycle events each order has so far (a journaling cursor)."""

        return {order_id: len(rec.events) for order_id, rec in self._records.items()}

    def events_after(self, counts: dict[str, int]) -> tuple[tuple[str, int, OrderEvent], ...]:
        """Events recorded since ``counts`` was taken, as (order id, index, event)."""

        fresh: list[tuple[str, int, OrderEvent]] = []
        for order_id, rec in self._records.items():
            for index in range(counts.get(order_id, 0), len(rec.events)):
                fresh.append((order_id, index, rec.events[index]))
        return tuple(fresh)

    def live_orders(self) -> tuple[Order, ...]:
        return tuple(r.order for r in self._records.values() if r.live)

    # --------------------------------------------------------------------- bars

    def _rank(self, order: Order) -> tuple[int, datetime, str]:
        if order.type == "stop" and order.reduce_only:
            rank = 0
        elif order.type == "market":
            rank = 1
        elif order.type == "stop":
            rank = 2
        elif not order.reduce_only:
            rank = 3
        else:
            rank = 4
        if self.model.intrabar == "favorable":
            rank = 4 - rank
        return rank, order.submitted_at, order.order_id

    def on_bar(
        self, key: str, bar: IndicatorBar, book: BookState | None = None
    ) -> tuple[Fill, ...]:
        """Process one completed candle; ``book`` counts only if visible at its open."""

        if key not in self.specs:
            raise SimulationError(f"no instrument spec for {key}")
        previous = self._last_open.get(key)
        if previous is not None and bar.open_at <= previous:
            raise SimulationError("bars of one series must arrive in increasing order")
        self._advance(bar.available_at)
        self._last_open[key] = bar.open_at
        visible_book = (
            book
            if book is not None and book.key == key and book.available_at <= bar.open_at
            else None
        )
        for rec in list(self._records.values()):
            if rec.order.key != key or not rec.live:
                continue
            if rec.order.expires_at is not None and bar.open_at >= rec.order.expires_at:
                self._close(rec, bar.open_at, "expired", "expired")
            elif rec.cancel_at is not None and bar.open_at >= rec.cancel_at:
                self._close(rec, bar.open_at, "canceled", "requested")
        fills: list[Fill] = []
        done: set[str] = set()
        volume_used = _ZERO
        while True:
            batch = sorted(
                (
                    r
                    for r in self._records.values()
                    if r.order.key == key
                    and r.live
                    and r.status != "pending"
                    and r.order.order_id not in done
                    and r.active_at is not None
                    and bar.open_at >= r.active_at
                ),
                key=lambda r: self._rank(r.order),
            )
            if not batch:
                break
            for rec in batch:
                done.add(rec.order.order_id)
                if not rec.live:
                    continue
                fill = self._attempt(rec, bar, visible_book, volume_used)
                if fill is not None:
                    volume_used += fill.quantity
                    fills.append(fill)
                    self._after_fill(rec, fill, bar)
                if rec.live and rec.order.time_in_force == "ioc":
                    self._close(rec, bar.end_at, "canceled", "ioc_remainder")
        self.marks[key] = bar.close
        self._check_liquidation(bar)
        return tuple(fills)

    def _same_bar(self, child: Order) -> bool:
        """Whether a child may act in the bar its parent filled (the unfavorable ones)."""

        adverse_kind = child.type == "stop"
        return adverse_kind if self.model.intrabar == "adverse" else not adverse_kind

    def _after_fill(self, rec: _Record, fill: Fill, bar: IndicatorBar) -> None:
        order = rec.order
        # A partial leg leaves the sibling live: the position it still covers needs it
        # (reduce-only caps keep the legs from selling more than is held).
        for sibling in list(self._records.values()):
            if (
                rec.status == "filled"
                and sibling is not rec
                and sibling.live
                and order.oco_group is not None
                and sibling.order.oco_group == order.oco_group
            ):
                self._close(sibling, bar.end_at, "canceled", "oco_sibling")
        if order.parent_id is not None:
            parent = self._records[order.parent_id]
            if parent.live:
                self._close(parent, bar.end_at, "canceled", "protective_exit")
        for child in self._records.values():
            if child.order.parent_id == order.order_id and child.status == "pending":
                child.active_at = bar.open_at if self._same_bar(child.order) else bar.end_at
                self._event(child, bar.end_at, "working")

    def _attempt(
        self, rec: _Record, bar: IndicatorBar, book: BookState | None, volume_used: Decimal
    ) -> Fill | None:
        order = rec.order
        spec = self.specs[order.key]
        buy = order.side == "buy"
        notes = [f"intrabar:{self.model.intrabar}"]
        maker = False
        if order.type == "market" or (order.type == "stop" and rec.triggered):
            reference = bar.open
            protection = order.price_protection
            if protection is not None and (
                reference > protection if buy else reference < protection
            ):
                # The open gapped past the entry the risk budget assumed.
                self._close(rec, bar.end_at, "canceled", "price_protection")
                return None
        elif order.type == "stop":
            assert order.stop_price is not None
            touched = bar.high >= order.stop_price if buy else bar.low <= order.stop_price
            if not touched:
                return None
            rec.triggered = True
            reference = max(order.stop_price, bar.open) if buy else min(order.stop_price, bar.open)
            notes.append("stop_triggered")
        else:
            assert order.limit_price is not None
            limit = order.limit_price
            if (bar.open <= limit) if buy else (bar.open >= limit):
                reference = limit
                notes.append("marketable_limit")
            else:
                with localcontext(CONTEXT):
                    through = (
                        limit * (1 - self.model.limit_penetration_rate)
                        if buy
                        else limit * (1 + self.model.limit_penetration_rate)
                    )
                if (bar.low <= through) if buy else (bar.high >= through):
                    reference, maker = limit, True
                    notes.append("traded_through")
                else:
                    touched = bar.low <= limit if buy else bar.high >= limit
                    if touched:
                        rec.blocked += 1
                    return None
        if bar.base_volume <= 0:
            return None
        quantity, limiter = self._size(rec, bar, book, reference, volume_used, maker)
        if quantity <= 0:
            if limiter in ("nothing_to_reduce", "insufficient_cash", "insufficient_margin"):
                reason = limiter
                if limiter == "nothing_to_reduce" and not order.reduce_only and not buy:
                    asset = spec.settlement == "asset"
                    reason = "short_not_permitted" if asset else "nothing_to_reduce"
                self._close(rec, bar.end_at, "canceled", reason)
            return None
        rate = self.model.maker_fee_rate if maker else self.model.taker_fee_rate
        # The cash and margin cap was sized at the reference price; the costed price is
        # worse, so shrink the fill until the ledger can take it at that price.
        for _ in range(64):
            price = self._price(order, spec, bar, reference, quantity, book, maker)
            cap, limiter = self.ledger.max_fill(order.key, order.side, price, rate, reference)
            if order.reduce_only:
                position = self.ledger.quantity(order.key)
                held = max(-position, _ZERO) if buy else max(position, _ZERO)
                cap = min(cap, held)
            if quantity <= _floor(cap, spec.lot_size):
                break
            quantity = _floor(cap, spec.lot_size)
            if quantity <= 0:
                self._close(rec, bar.end_at, "canceled", limiter)
                return None
        else:
            raise SimulationError("could not fit the fill inside cash and margin")
        with localcontext(CONTEXT):
            fee = quantity * price * rate
        sequence = rec.fills + 1
        digest = hashlib.sha256(
            f"{order.order_id}|{bar.open_at.isoformat()}|{sequence}".encode()
        ).hexdigest()
        fill = Fill(
            fill_id=digest[:32],
            order_id=order.order_id,
            venue=order.venue,
            market=order.market,
            instrument=order.instrument,
            side=order.side,
            quantity=quantity,
            price=price,
            reference_price=reference,
            liquidity="maker" if maker else "taker",
            fee=fee,
            filled_at=bar.end_at,
            known_at=bar.available_at,
            bar_open_at=bar.open_at,
            risk_decision_id=order.risk_decision_id,
            model_fingerprint=self._fingerprint,
            notes=tuple(notes),
        )
        self.ledger.apply_fill(fill)
        rec.fills = sequence
        rec.filled += quantity
        rec.notional += quantity * price
        rec.fees += fee
        status: OrderStatus = "filled" if rec.remaining == 0 else "partially_filled"
        self._event(rec, bar.end_at, status, None, quantity)
        return fill

    def _size(
        self,
        rec: _Record,
        bar: IndicatorBar,
        book: BookState | None,
        reference: Decimal,
        volume_used: Decimal,
        maker: bool,
    ) -> tuple[Decimal, str]:
        order = rec.order
        spec = self.specs[order.key]
        lot = spec.lot_size
        with localcontext(CONTEXT):
            caps: list[tuple[Decimal, str]] = [
                (rec.remaining, "order"),
                (
                    max(self.model.max_participation * bar.base_volume - volume_used, _ZERO),
                    "volume",
                ),
            ]
            if book is not None:
                caps.append((book.depth_notional * self.model.max_book_share / reference, "book"))
            position = self.ledger.quantity(order.key)
            if order.reduce_only:
                closing = max(-position, _ZERO) if order.side == "buy" else max(position, _ZERO)
                caps.append((closing, "nothing_to_reduce"))
            rate = self.model.maker_fee_rate if maker else self.model.taker_fee_rate
            ledger_cap, ledger_reason = self.ledger.max_fill(order.key, order.side, reference, rate)
            caps.append((ledger_cap, ledger_reason))
            binding = min(caps, key=lambda item: item[0])
            return _floor(binding[0], lot), binding[1]

    def _price(
        self,
        order: Order,
        spec: InstrumentSpec,
        bar: IndicatorBar,
        reference: Decimal,
        quantity: Decimal,
        book: BookState | None,
        maker: bool,
    ) -> Decimal:
        if maker or order.type == "limit":
            return reference
        buy = order.side == "buy"
        with localcontext(CONTEXT):
            half_spread = (
                max(book.spread_rate / 2, self.model.half_spread_rate)
                if book is not None
                else self.model.half_spread_rate
            )
            share = quantity / bar.base_volume
            move = half_spread + self.model.slippage_rate + self.model.impact_rate * share
            raw = reference * (1 + move) if buy else reference * (1 - move)
        price = _round_price(raw, spec.tick_size, order.side)
        if price <= 0:
            raise SimulationError("a fill price must be positive")
        return price

    def _check_liquidation(self, bar: IndicatorBar) -> None:
        if not self.ledger.keys():
            return
        marks = dict(self.marks)
        if self.model.intrabar == "adverse":
            # A wick can liquidate a leveraged holder even when the close recovers: the
            # position of this bar's series is tested at its adverse extreme.
            key = next((k for k, v in self._last_open.items() if v == bar.open_at), None)
            held = self.ledger.quantity(key) if key is not None else _ZERO
            if key is not None and held != 0:
                marks[key] = bar.low if held > 0 else bar.high
        entries = self.ledger.liquidate(marks, bar.end_at)
        for entry in entries:
            self.liquidations.append(entry)
            for rec in list(self._records.values()):
                if rec.order.key == entry.key and rec.live:
                    self._close(rec, bar.end_at, "canceled", "liquidated")

    # ---------------------------------------------------------------- utilities

    def snapshot(self) -> SimulatorSnapshot:
        return SimulatorSnapshot(
            model_fingerprint=self._fingerprint,
            require_risk_approval=self.require_risk_approval,
            clock=self.clock,
            marks=tuple(sorted(self.marks.items())),
            last_open=tuple(sorted(self._last_open.items())),
            records=tuple(
                RecordSnapshot(
                    order=rec.order,
                    status=rec.status,
                    active_at=rec.active_at,
                    filled=rec.filled,
                    notional=rec.notional,
                    fees=rec.fees,
                    triggered=rec.triggered,
                    reserved=rec.reserved,
                    cancel_at=rec.cancel_at,
                    blocked=rec.blocked,
                    fills=rec.fills,
                    events=tuple(rec.events),
                )
                for rec in self._records.values()
            ),
            approvals=tuple(
                ApprovalSnapshot(
                    decision_id=decision_id,
                    key=item.key,
                    side=item.side,
                    quantity=item.quantity,
                    as_of=item.as_of,
                    used=item.used,
                )
                for decision_id, item in sorted(self._approvals.items())
            ),
            liquidations=tuple(self.liquidations),
        )

    @classmethod
    def restore(
        cls,
        snapshot: SimulatorSnapshot,
        model: ExecutionModel,
        specs: Sequence[InstrumentSpec],
        ledger: Ledger,
    ) -> Self:
        """Rebuild a simulator over an already restored ledger; the model must be the same."""

        if snapshot.model_fingerprint != model.fingerprint():
            raise SimulationError("the snapshot was taken under another execution model")
        sim = cls(model, specs, ledger, require_risk_approval=snapshot.require_risk_approval)
        sim.clock = snapshot.clock
        sim.marks = dict(snapshot.marks)
        sim._last_open = dict(snapshot.last_open)
        sim.liquidations = list(snapshot.liquidations)
        for item in snapshot.records:
            sim._records[item.order.order_id] = _Record(
                order=item.order,
                status=item.status,
                active_at=item.active_at,
                filled=item.filled,
                notional=item.notional,
                fees=item.fees,
                triggered=item.triggered,
                reserved=item.reserved,
                cancel_at=item.cancel_at,
                blocked=item.blocked,
                fills=item.fills,
                events=list(item.events),
            )
        for approval in snapshot.approvals:
            sim._approvals[approval.decision_id] = _Approval(
                approval.key, approval.side, approval.quantity, approval.as_of, approval.used
            )
        return sim

    def fingerprint(self) -> str:
        digest = hashlib.sha256(self._fingerprint.encode())
        for report in self.reports():
            digest.update(report.model_dump_json().encode())
        digest.update(self.ledger.fingerprint().encode())
        return digest.hexdigest()


def _multiple(value: Decimal, step: Decimal) -> bool:
    with localcontext(CONTEXT):
        return value % step == 0
