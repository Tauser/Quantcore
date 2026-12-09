"""Idempotent cash and position ledger of the historical portfolio (F5.2).

Net position per instrument with average cost (rounded to ``AVG_QUANTUM``, so the
position carries no hidden basis), realized and unrealized PnL, fees, perpetual funding,
simulated margin and a declared liquidation model. ``asset`` instruments pay and receive
the full notional in cash and cannot be shorted; ``margin`` instruments move only
realized PnL, fees and funding through cash and are valued at ``qty * (mark - entry)``,
the convention of the Risk Engine, so the exported portfolio is read back by it without
conversion.

Every entry has an id: posting the same entry twice is a no-op, and posting the same id
with other content is an error. Entries are time ordered. ``reconcile`` replays the
journal into a fresh ledger and checks the cash, position and PnL identities. Margin,
funding and liquidation follow the declared model, not an exchange: they are not
claimed to match a venue.
"""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.execution.model import CONTEXT, ExecutionModel
from quantcore.execution.orders import Fill
from quantcore.risk.contracts import InstrumentSpec, Portfolio, Position, Positive, Text

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
_ZERO = Decimal(0)
AVG_QUANTUM = Decimal("1e-12")

type EntryKind = Literal["fill", "funding", "liquidation"]


class LedgerError(RuntimeError):
    """The ledger was asked for something that would break its accounting."""


class FundingEvent(BaseModel):
    """Perpetual funding settled at ``funding_time`` on the position held then.

    ``rate`` is signed: positive means longs pay shorts. The payment is
    ``-position * mark_price * rate``.
    """

    model_config = _Frozen

    event_id: Text
    venue: Text
    market: Text
    instrument: Text
    funding_time: UTCTimestamp
    rate: ExactDecimal
    mark_price: Positive
    known_at: UTCTimestamp

    @model_validator(mode="after")
    def validate_event(self) -> Self:
        if not -1 < self.rate < 1:
            raise ValueError("funding rate must lie in (-1, 1)")
        if self.known_at < self.funding_time:
            raise ValueError("funding cannot be known before it is settled")
        return self

    @property
    def key(self) -> str:
        return f"{self.venue}|{self.market}|{self.instrument}"


class LedgerEntry(BaseModel):
    model_config = _Frozen

    entry_id: Text
    kind: EntryKind
    at: UTCTimestamp
    key: Text
    quantity: ExactDecimal
    price: ExactDecimal | None
    fee: ExactDecimal
    realized: ExactDecimal
    funding: ExactDecimal
    cash_delta: ExactDecimal
    cash_after: ExactDecimal
    position_after: ExactDecimal
    average_after: ExactDecimal
    note: Text | None = None

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class Valuation(BaseModel):
    """Marked state of the book; margin figures exist only for margin instruments."""

    model_config = _Frozen

    as_of: UTCTimestamp
    cash: ExactDecimal
    unrealized: ExactDecimal
    equity: ExactDecimal
    gross: ExactDecimal
    net: ExactDecimal
    leverage: ExactDecimal | None
    used_margin: ExactDecimal
    maintenance_margin: ExactDecimal
    free_margin: ExactDecimal
    unmarked: tuple[Text, ...] = ()


class Reconciliation(BaseModel):
    model_config = _Frozen

    ok: bool
    issues: tuple[str, ...]
    entries: int
    ledger_fingerprint: str


class PositionSnapshot(BaseModel):
    model_config = _Frozen

    key: Text
    quantity: ExactDecimal
    average: ExactDecimal
    opened_at: UTCTimestamp | None
    reference: str


class LedgerSnapshot(BaseModel):
    """Whole state of a ledger, restorable and checked by ``reconcile`` on restore."""

    model_config = _Frozen

    initial_cash: ExactDecimal
    currency: Text
    cash: ExactDecimal
    peak: ExactDecimal
    realized: ExactDecimal
    fees: ExactDecimal
    funding: ExactDecimal
    last_at: UTCTimestamp | None
    positions: tuple[PositionSnapshot, ...]
    entries: tuple[LedgerEntry, ...]
    digests: tuple[tuple[Text, Text], ...]


class _Pos:
    __slots__ = ("average", "opened_at", "quantity", "reference")

    def __init__(self) -> None:
        self.quantity = _ZERO
        self.average = _ZERO
        self.opened_at: datetime | None = None
        self.reference = ""


def _sign(value: Decimal) -> int:
    return (value > 0) - (value < 0)


def _is_multiple(value: Decimal, step: Decimal) -> bool:
    with localcontext(CONTEXT):
        return value % step == 0


class Ledger:
    """Cash, positions and PnL; the single place where accounting happens."""

    def __init__(
        self,
        initial_cash: Decimal,
        currency: str,
        specs: Sequence[InstrumentSpec],
        model: ExecutionModel,
    ) -> None:
        if not initial_cash.is_finite() or initial_cash <= 0:
            raise ValueError("initial cash must be positive")
        if not currency.strip():
            raise ValueError("currency is required")
        self.initial_cash = initial_cash
        self.currency = currency
        self.model = model
        self.specs = {spec.key: spec for spec in specs}
        if len(self.specs) != len(specs):
            raise ValueError("one spec per instrument")
        self.cash = initial_cash
        self.peak = initial_cash
        self.realized = _ZERO
        self.fees = _ZERO
        self.funding = _ZERO
        self._positions: dict[str, _Pos] = {}
        self._entries: list[LedgerEntry] = []
        self._by_id: dict[str, LedgerEntry] = {}
        self._digests: dict[str, str] = {}
        self._last_at: datetime | None = None

    # ------------------------------------------------------------------ queries

    @property
    def entries(self) -> tuple[LedgerEntry, ...]:
        return tuple(self._entries)

    @property
    def last_at(self) -> datetime | None:
        """Time of the newest entry; later entries may not be older than it."""

        return self._last_at

    def quantity(self, key: str) -> Decimal:
        position = self._positions.get(key)
        return _ZERO if position is None else position.quantity

    def average(self, key: str) -> Decimal:
        position = self._positions.get(key)
        return _ZERO if position is None else position.average

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(key for key, pos in self._positions.items() if pos.quantity != 0))

    def spec(self, key: str) -> InstrumentSpec:
        spec = self.specs.get(key)
        if spec is None:
            raise LedgerError(f"no instrument spec for {key}")
        return spec

    def _value(self, key: str, pos: _Pos, mark: Decimal) -> Decimal:
        if self.spec(key).settlement == "asset":
            return pos.quantity * mark
        return pos.quantity * (mark - pos.average)

    def valuation(self, marks: Mapping[str, Decimal], as_of: datetime) -> Valuation:
        """Equity at ``marks``; a position without a mark is valued at its entry."""

        with localcontext(CONTEXT):
            unrealized = _ZERO
            gross = net = used = maintenance = _ZERO
            unmarked: list[str] = []
            asset_value = _ZERO
            for key in self.keys():
                pos = self._positions[key]
                mark = marks.get(key)
                if mark is None:
                    unmarked.append(key)
                    mark = pos.average
                notional = pos.quantity * mark
                gross += abs(notional)
                net += notional
                if self.spec(key).settlement == "asset":
                    asset_value += notional
                else:
                    unrealized += pos.quantity * (mark - pos.average)
                    used += abs(notional) * self.model.initial_margin_rate
                    maintenance += abs(notional) * self.model.maintenance_margin_rate
            equity = self.cash + asset_value + unrealized
            return Valuation(
                as_of=as_of,
                cash=self.cash,
                unrealized=unrealized + asset_value - self._asset_cost(),
                equity=equity,
                gross=gross,
                net=net,
                leverage=None if equity <= 0 else gross / equity,
                used_margin=used,
                maintenance_margin=maintenance,
                free_margin=equity - used,
                unmarked=tuple(unmarked),
            )

    def _asset_cost(self) -> Decimal:
        with localcontext(CONTEXT):
            return sum(
                (
                    pos.quantity * pos.average
                    for key, pos in self._positions.items()
                    if pos.quantity != 0 and self.spec(key).settlement == "asset"
                ),
                _ZERO,
            )

    def observe(self, marks: Mapping[str, Decimal], as_of: datetime) -> Valuation:
        """Value the book and raise the high-water mark; it never falls."""

        valuation = self.valuation(marks, as_of)
        self.peak = max(self.peak, valuation.equity)
        return valuation

    def portfolio(self, marks: Mapping[str, Decimal], as_of: datetime) -> Portfolio:
        """The book in the Risk Engine's own terms."""

        self.observe(marks, as_of)
        positions = []
        for key in self.keys():
            pos = self._positions[key]
            assert pos.opened_at is not None
            spec = self.spec(key)
            positions.append(
                Position(
                    venue=spec.venue,
                    market=spec.market,
                    instrument=spec.instrument,
                    quantity=pos.quantity,
                    entry_price=pos.average,
                    opened_at=pos.opened_at,
                    reference=pos.reference or "ledger",
                )
            )
        return Portfolio(
            as_of=as_of,
            currency=self.currency,
            cash=self.cash,
            peak_equity=self.peak,
            positions=tuple(positions),
        )

    # ------------------------------------------------------------- admissibility

    def max_fill(
        self, key: str, side: str, price: Decimal, fee_rate: Decimal, mark: Decimal | None = None
    ) -> tuple[Decimal, str]:
        """Largest quantity the book can take at ``price`` and the limit that binds.

        ``mark`` is the price the margin is valued at (default ``price``): a fill paid
        above it loses that difference at once. Reduce-only logic stays with the caller;
        this bounds cash and margin only.
        """

        spec = self.spec(key)
        mark = price if mark is None else mark
        with localcontext(CONTEXT):
            position = self.quantity(key)
            if spec.settlement == "asset":
                if side == "sell":
                    return max(position, _ZERO), "nothing_to_reduce"
                return self.cash / (price * (1 + fee_rate)), "insufficient_cash"
            # Margin: closing risk is always allowed; opening needs free margin.
            closing = max(-position, _ZERO) if side == "buy" else max(position, _ZERO)
            adverse = max(price - mark, _ZERO) if side == "buy" else max(mark - price, _ZERO)
            free = self._free_margin({key: mark})
            unit = price * fee_rate + mark * self.model.initial_margin_rate + adverse
            return closing + max(free, _ZERO) / unit, "insufficient_margin"

    def _free_margin(self, marks: Mapping[str, Decimal]) -> Decimal:
        with localcontext(CONTEXT):
            equity = self.cash
            used = _ZERO
            for key in self.keys():
                pos = self._positions[key]
                mark = marks.get(key, pos.average)
                if self.spec(key).settlement == "asset":
                    equity += pos.quantity * mark
                else:
                    equity += pos.quantity * (mark - pos.average)
                    used += abs(pos.quantity * mark) * self.model.initial_margin_rate
            return equity - used

    # ------------------------------------------------------------------ posting

    def _post(
        self,
        entry_id: str,
        kind: EntryKind,
        at: datetime,
        key: str,
        delta: Decimal,
        price: Decimal | None,
        fee: Decimal,
        funding: Decimal,
        note: str | None,
        reference: str,
        digest: str | None = None,
    ) -> LedgerEntry:
        spec = self.spec(key)
        if self._last_at is not None and at < self._last_at:
            raise LedgerError("ledger entries are time ordered")
        with localcontext(CONTEXT):
            pos = self._positions.get(key) or _Pos()
            before = pos.quantity
            realized = _ZERO
            average = pos.average
            opened_at, ref = pos.opened_at, pos.reference
            after = before + delta
            if delta != 0:
                assert price is not None
                if before == 0 or _sign(before) == _sign(delta):
                    average = (abs(before) * pos.average + abs(delta) * price) / abs(after)
                    average = average.quantize(AVG_QUANTUM, rounding=ROUND_HALF_EVEN)
                    if before == 0:
                        opened_at, ref = at, reference
                else:
                    closed = min(abs(delta), abs(before))
                    realized = closed * (price - pos.average) * _sign(before)
                    if after == 0:
                        average = _ZERO
                    elif _sign(after) != _sign(before):
                        average, opened_at, ref = price, at, reference
            if spec.settlement == "asset":
                if after < 0:
                    raise LedgerError("an asset instrument cannot be sold short")
                cash_delta = -delta * (price if price is not None else _ZERO) - fee
            else:
                cash_delta = realized - fee + funding
            cash_after = self.cash + cash_delta
            if spec.settlement == "asset" and cash_after < 0:
                raise LedgerError("cash cannot go negative on an asset instrument")
            entry = LedgerEntry(
                entry_id=entry_id,
                kind=kind,
                at=at,
                key=key,
                quantity=delta,
                price=price,
                fee=fee,
                realized=realized,
                funding=funding,
                cash_delta=cash_delta,
                cash_after=cash_after,
                position_after=after,
                average_after=average,
                note=note,
            )
        pos.quantity, pos.average, pos.opened_at, pos.reference = after, average, opened_at, ref
        if after == 0:
            pos.opened_at, pos.reference = None, ""
        self._positions[key] = pos
        self.cash = cash_after
        self.realized += realized
        self.fees += fee
        self.funding += funding
        self._last_at = at
        self._entries.append(entry)
        self._by_id[entry_id] = entry
        self._digests[entry_id] = (
            digest
            or hashlib.sha256(
                f"{kind}|{at.isoformat()}|{key}|{delta}|{price}|{fee}|{funding}".encode()
            ).hexdigest()
        )
        return entry

    def _existing(self, entry_id: str, content: str) -> LedgerEntry | None:
        previous = self._by_id.get(entry_id)
        if previous is None:
            return None
        if self._digests[entry_id] != content:
            raise LedgerError(f"entry {entry_id} was posted with different content")
        return previous

    def apply_fill(self, fill: Fill) -> LedgerEntry:
        """Post a fill; the same fill twice returns the first entry unchanged."""

        entry_id = f"fill:{fill.fill_id}"
        delta = fill.signed_quantity
        content = hashlib.sha256(fill.model_dump_json().encode()).hexdigest()
        previous = self._existing(entry_id, content)
        if previous is not None:
            return previous
        return self._post(
            entry_id,
            "fill",
            fill.filled_at,
            fill.key,
            delta,
            fill.price,
            fill.fee,
            _ZERO,
            None,
            fill.order_id,
            content,
        )

    def apply_funding(self, event: FundingEvent) -> LedgerEntry | None:
        """Settle funding on the position opened strictly before the funding time."""

        spec = self.spec(event.key)
        if spec.settlement != "margin":
            raise LedgerError("only margin instruments have funding")
        entry_id = f"funding:{event.event_id}"
        content = hashlib.sha256(event.model_dump_json().encode()).hexdigest()
        previous = self._existing(entry_id, content)
        if previous is not None:
            return previous
        position = self._positions.get(event.key)
        with localcontext(CONTEXT):
            held = (
                position is not None
                and position.quantity != 0
                and position.opened_at is not None
                and position.opened_at < event.funding_time
            )
            quantity = position.quantity if held and position is not None else _ZERO
            payment = -quantity * event.mark_price * event.rate
        if quantity == 0:
            return None
        return self._post(
            entry_id,
            "funding",
            event.funding_time,
            event.key,
            _ZERO,
            event.mark_price,
            _ZERO,
            payment,
            f"rate {event.rate}",
            f"funding:{event.event_id}",
            content,
        )

    def liquidate(self, marks: Mapping[str, Decimal], at: datetime) -> tuple[LedgerEntry, ...]:
        """Close every margin position when equity falls to the maintenance margin.

        Declared model: the position closes at the mark moved against the holder by
        half spread and slippage, with the liquidation fee on its notional. Not the
        procedure of any exchange.
        """

        valuation = self.valuation(marks, at)
        margin_keys = [k for k in self.keys() if self.spec(k).settlement == "margin"]
        if not margin_keys or valuation.unmarked:
            return ()
        if valuation.equity > valuation.maintenance_margin:
            return ()
        entries = []
        for key in margin_keys:
            pos = self._positions[key]
            mark = marks[key]
            with localcontext(CONTEXT):
                move = self.model.half_spread_rate + self.model.slippage_rate
                price = mark * (1 - move) if pos.quantity > 0 else mark * (1 + move)
                fee = abs(pos.quantity) * mark * self.model.liquidation_fee_rate
                delta = -pos.quantity
            entries.append(
                self._post(
                    f"liquidation:{at.isoformat()}:{key}",
                    "liquidation",
                    at,
                    key,
                    delta,
                    price,
                    fee,
                    _ZERO,
                    "modeled liquidation, not an exchange procedure",
                    "liquidation",
                )
            )
        return tuple(entries)

    # --------------------------------------------------------------- audit trail

    def snapshot(self) -> LedgerSnapshot:
        """Serialisable state; restoring it yields an identical ledger (same fingerprint)."""

        return LedgerSnapshot(
            initial_cash=self.initial_cash,
            currency=self.currency,
            cash=self.cash,
            peak=self.peak,
            realized=self.realized,
            fees=self.fees,
            funding=self.funding,
            last_at=self._last_at,
            positions=tuple(
                PositionSnapshot(
                    key=key,
                    quantity=pos.quantity,
                    average=pos.average,
                    opened_at=pos.opened_at,
                    reference=pos.reference,
                )
                for key, pos in sorted(self._positions.items())
            ),
            entries=tuple(self._entries),
            digests=tuple(sorted(self._digests.items())),
        )

    @classmethod
    def restore(
        cls, snapshot: LedgerSnapshot, specs: Sequence[InstrumentSpec], model: ExecutionModel
    ) -> Self:
        """Rebuild a ledger from a snapshot; refuse one that does not reconcile."""

        ledger = cls(snapshot.initial_cash, snapshot.currency, specs, model)
        ledger.cash = snapshot.cash
        ledger.peak = snapshot.peak
        ledger.realized = snapshot.realized
        ledger.fees = snapshot.fees
        ledger.funding = snapshot.funding
        ledger._last_at = snapshot.last_at
        for item in snapshot.positions:
            if item.key not in ledger.specs:
                raise LedgerError(f"snapshot holds {item.key} without an instrument spec")
            pos = _Pos()
            pos.quantity, pos.average = item.quantity, item.average
            pos.opened_at, pos.reference = item.opened_at, item.reference
            ledger._positions[item.key] = pos
        ledger._entries = list(snapshot.entries)
        ledger._by_id = {entry.entry_id: entry for entry in snapshot.entries}
        ledger._digests = dict(snapshot.digests)
        if len(ledger._by_id) != len(snapshot.entries):
            raise LedgerError("snapshot journal repeats an entry id")
        check = ledger.reconcile()
        if not check.ok:
            raise LedgerError(f"snapshot does not reconcile: {'; '.join(check.issues)}")
        return ledger

    def fingerprint(self) -> str:
        digest = hashlib.sha256(f"{self.initial_cash}|{self.currency}".encode())
        for entry in self._entries:
            digest.update(entry.digest().encode())
        return digest.hexdigest()

    def reconcile(self) -> Reconciliation:
        """Replay the journal into a fresh ledger and check the accounting identities."""

        issues: list[str] = []
        fresh = Ledger(self.initial_cash, self.currency, tuple(self.specs.values()), self.model)
        for entry in self._entries:
            replayed = fresh._post(
                entry.entry_id,
                entry.kind,
                entry.at,
                entry.key,
                entry.quantity,
                entry.price,
                entry.fee,
                entry.funding,
                entry.note,
                "replay",
            )
            if replayed != entry:
                issues.append(f"{entry.entry_id}: replay differs from the journal")
        with localcontext(CONTEXT):
            if self.cash != self.initial_cash + sum((e.cash_delta for e in self._entries), _ZERO):
                issues.append("cash differs from initial cash plus journal cash flows")
            if self.cash != fresh.cash:
                issues.append("cash differs from the replayed cash")
            if self.realized != sum((e.realized for e in self._entries), _ZERO):
                issues.append("realized PnL differs from the journal")
            if self.fees != sum((e.fee for e in self._entries), _ZERO):
                issues.append("fees differ from the journal")
            if self.funding != sum((e.funding for e in self._entries), _ZERO):
                issues.append("funding differs from the journal")
            for key, pos in self._positions.items():
                other = fresh._positions.get(key)
                if other is None or (pos.quantity, pos.average, pos.opened_at) != (
                    other.quantity,
                    other.average,
                    other.opened_at,
                ):
                    issues.append(f"{key}: quantity, average cost or opening differ from replay")
            per_key: dict[str, Decimal] = {}
            for entry in self._entries:
                per_key[entry.key] = per_key.get(entry.key, _ZERO) + entry.quantity
            for key, quantity in per_key.items():
                if self.quantity(key) != quantity:
                    issues.append(f"{key}: position differs from the sum of its fills")
            margin_only = all(self.spec(e.key).settlement == "margin" for e in self._entries)
            if margin_only and self.cash != (
                self.initial_cash + self.realized - self.fees + self.funding
            ):
                issues.append("margin cash is not initial + realized - fees + funding")
        for key in self.keys():
            if self.spec(key).settlement == "asset" and self.quantity(key) < 0:
                issues.append(f"{key}: negative asset position")
        if any(self.spec(k).settlement == "asset" for k in self.specs) and self.cash < 0:
            asset_only = all(self.spec(e.key).settlement == "asset" for e in self._entries)
            if asset_only:
                issues.append("negative cash on an asset-only ledger")
        return Reconciliation(
            ok=not issues,
            issues=tuple(issues),
            entries=len(self._entries),
            ledger_fingerprint=self.fingerprint(),
        )
