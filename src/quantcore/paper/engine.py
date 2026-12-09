"""Paper trading engine: real-time candles into a simulated, recoverable account (F7.1).

The engine reuses the Strategy Engine, the Risk Engine and the F5.2 execution simulator
unchanged. What it adds is the discipline of a process that runs for a long time and can
die at any moment:

- one candle is one *unit of work*: simulator step, decisions, orders and the journal
  events and checkpoint that describe them are committed together or not at all;
- redelivery is harmless (a bar already processed is recognised by its identity and
  content hash), a late bar is ignored and journaled, a bar that skips ahead waits in a
  bounded buffer for the missing one, and a revision of an already processed candle halts
  that series;
- every new decision is gated by the data guard, the breaker and the halt flag, and a
  blocked decision is journaled with its reasons; fills, stops and funding keep running;
- any error inside a unit poisons the engine: its memory may no longer match the store,
  so the only way forward is to reopen it, which restores the last commit.

Nothing here talks to a venue. The account is a ledger and orders are hypotheses.
"""

import hashlib
import json
import statistics
from collections import Counter, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import BaseModel

from quantcore.backtest.consumers import StrategyStep
from quantcore.backtest.dataset import SeriesRef
from quantcore.execution.ledger import FundingEvent, Ledger, LedgerEntry, LedgerError
from quantcore.execution.links import bracket_from_decision
from quantcore.execution.model import CONTEXT
from quantcore.execution.orders import Fill
from quantcore.execution.simulator import ExecutionSimulator, SimulationError
from quantcore.paper.config import PaperConfig
from quantcore.paper.guards import DataGuard
from quantcore.paper.state import PaperState
from quantcore.paper.store import NewEvent, PaperStore, StoreError
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk.breaker import BreakerState, initial
from quantcore.risk.contracts import BookState, Mark, MarketSnapshot, Volatility
from quantcore.risk.decision import RiskDecision
from quantcore.risk.engine import RiskRequest, evaluate, reset_breaker
from quantcore.strategy.catalog import standard_evidence
from quantcore.strategy.contracts import StrategyDecision
from quantcore.strategy.engine import Strategy
from quantcore.validation.registry import ModelRegistry, RegistryError

_ZERO = Decimal(0)

# Events that describe what was refused or deferred; they change no account state, so they
# are committed without a checkpoint and may legitimately follow the last one.
INFORMATIONAL = frozenset({"bar_late", "bar_rejected", "bar_buffered", "funding_rejected"})

type Status = Literal[
    "processed",
    "duplicate",
    "late",
    "buffered",
    "conflict",
    "off_grid",
    "unknown_series",
    "cross_series_late",
    "halted_series",
]


class PaperError(RuntimeError):
    """The engine was used against its contract."""


class RecoveryError(PaperError):
    """The saved account does not match what the journal or the configuration says."""


class AdmissionError(PaperError):
    """A strategy is not cleared to run in this paper account."""


class EngineFailed(PaperError):
    """An earlier unit failed: reopen the engine to restore the last committed state."""


@dataclass(frozen=True, slots=True)
class IngestResult:
    status: Status
    key: str
    open_at: datetime
    processed: int = 0
    fills: tuple[Fill, ...] = ()
    signals: int = 0
    orders: int = 0
    blocked: tuple[str, ...] = ()


@dataclass(slots=True)
class _Pending:
    bar: IndicatorBar
    decide: bool


@dataclass(slots=True)
class _Unit:
    events: list[NewEvent] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    signals: int = 0
    orders: int = 0
    blocked: tuple[str, ...] = ()
    skipped: Counter[str] = field(default_factory=Counter)


def bar_hash(bar: IndicatorBar) -> str:
    """Identity of a candle's content, blind to when it was received."""

    body = (
        f"{bar.open_at.isoformat()}|{bar.end_at.isoformat()}|{bar.open}|{bar.high}|{bar.low}"
        f"|{bar.close}|{bar.base_volume}"
    )
    return hashlib.sha256(body.encode()).hexdigest()


def _dump(model: BaseModel) -> dict[str, object]:
    return json.loads(model.model_dump_json())  # type: ignore[no-any-return]


def _load[M: BaseModel](model: type[M], payload: dict[str, object]) -> M:
    return model.model_validate_json(json.dumps(payload))


class _LiveView:
    """The bars known now, as a ``BarView`` for the shared strategy step."""

    def __init__(self, engine: PaperEngine, as_of: datetime) -> None:
        self._engine = engine
        self.as_of = as_of

    def bars(self, series: SeriesRef, window: int | None = None) -> tuple[IndicatorBar, ...]:
        key = self._engine._key_of[series]
        bars = tuple(self._engine._windows[key])
        return bars if window is None else bars[-window:]

    def aggregate(
        self, series: SeriesRef, step: timedelta, window: int | None = None
    ) -> tuple[IndicatorBar, ...]:
        raise PaperError("the paper engine reads the series step, not aggregates")


class PaperEngine:
    """One simulated account, restored from its store when one exists."""

    def __init__(
        self,
        config: PaperConfig,
        store: PaperStore,
        strategies: Sequence[Strategy],
        *,
        registry: ModelRegistry | None = None,
        model_ref: tuple[str, int] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not strategies:
            raise ValueError("a paper account needs at least one strategy")
        self.config = config
        self.store = store
        self.strategies = tuple(strategies)
        self._now = now
        self._admit(registry, model_ref)
        self.guard = DataGuard(config.guard, config.keys, now)
        self._windows: dict[str, deque[IndicatorBar]] = {
            key: deque(maxlen=config.window) for key in config.keys
        }
        self._buffers: dict[str, dict[datetime, _Pending]] = {key: {} for key in config.keys}
        self._books: dict[str, BookState] = {}
        self._failed: BaseException | None = None
        self._refs: dict[str, SeriesRef] = {}
        self._key_of: dict[SeriesRef, str] = {}
        self._steps: dict[str, StrategyStep] = {}
        for spec in config.instruments:
            ref = SeriesRef(
                venue=spec.venue,
                market=spec.market,
                symbol=spec.instrument,
                timeframe=config.timeframe,
            )
            self._refs[spec.key] = ref
            self._key_of[ref] = spec.key
            identity = SeriesId(
                venue=spec.venue,
                market=spec.market,
                instrument=spec.instrument,
                source="live-kline-memory",
                dataset=f"final-ohlcv-{config.timeframe}",
                version="1",
                unit=spec.instrument.split("/")[-1],
            )
            self._steps[spec.key] = StrategyStep(
                self.strategies,
                {ref: identity},
                window=config.window,
                evidence=standard_evidence,
            )
        self._last_open: dict[str, datetime] = {}
        self._last_hash: dict[str, str] = {}
        self._blocked: dict[str, str] = {}
        self._units = 0
        self._since_reconcile = 0
        self._unobserved = 0
        self.halted: str | None = None
        self.breaker: BreakerState = initial(config.started_at)
        self.ledger = Ledger(config.capital, config.currency, config.instruments, config.model)
        self.sim = ExecutionSimulator(config.model, config.instruments, self.ledger)
        checkpoint = store.checkpoint()
        if checkpoint is None:
            self._start()
        else:
            self._recover(checkpoint[1], checkpoint[0])

    # ---------------------------------------------------------------- admission

    def _admit(self, registry: ModelRegistry | None, model_ref: tuple[str, int] | None) -> None:
        if self.config.label == "exploratory":
            return
        if registry is None or model_ref is None:
            raise AdmissionError("a registry-approved account needs the registry and a model")
        try:
            status = registry.status(*model_ref)
            model = registry.model(*model_ref)
        except RegistryError as exc:
            raise AdmissionError(str(exc)) from exc
        if status != "approved-for-paper":
            raise AdmissionError(f"model {model_ref} is {status}, not approved-for-paper")
        declared = set(model.strategy_versions)
        for strategy in self.strategies:
            name = f"{strategy.definition.name}@{strategy.definition.version}"
            if name not in declared:
                raise AdmissionError(f"{name} is not part of the approved model")
        if model.inputs.risk_policy_fingerprint != self.config.risk.fingerprint():
            raise AdmissionError("the risk policy differs from the one the model was approved with")
        if model.inputs.execution_model_fingerprint != self.config.model.fingerprint():
            raise AdmissionError("the execution model differs from the approved one")

    # ----------------------------------------------------------- start/recovery

    def _start(self) -> None:
        marker = self.store.meta("config_fingerprint")
        if marker not in (None, self.config.fingerprint()):
            raise RecoveryError("the store belongs to another configuration")
        events = [
            NewEvent(
                "start",
                "start",
                self.config.started_at,
                {
                    "config": _dump(self.config),
                    "fingerprint": self.config.fingerprint(),
                    "label": self.config.label,
                    "strategies": sorted(
                        f"{s.definition.name}@{s.definition.version}:{s.parameters_fingerprint()}"
                        for s in self.strategies
                    ),
                    "notes": ["paper account: simulated ledger, no order leaves the process"],
                },
            )
        ]
        self.store.set_meta("config_fingerprint", self.config.fingerprint())
        self.store.commit(events, self._state().model_dump_json())

    def _recover(self, text: str, event_seq: int) -> None:
        try:
            state = PaperState.model_validate_json(text)
        except ValueError as exc:
            raise RecoveryError(f"the checkpoint cannot be read: {exc}") from exc
        if state.config_fingerprint != self.config.fingerprint():
            raise RecoveryError("the checkpoint belongs to another configuration")
        if state.label != self.config.label:
            raise RecoveryError("the checkpoint was taken under another label")
        try:
            self.ledger = Ledger.restore(state.ledger, self.config.instruments, self.config.model)
            self.sim = ExecutionSimulator.restore(
                state.simulator, self.config.model, self.config.instruments, self.ledger
            )
            self.store.verify_chain()
        except (LedgerError, SimulationError, StoreError) as exc:
            raise RecoveryError(str(exc)) from exc
        self.breaker = state.breaker
        self._last_open = dict(state.last_open)
        self._last_hash = dict(state.last_hash)
        self._blocked = dict(state.blocked)
        self.halted = state.halted
        self._units = state.units
        self._since_reconcile = state.since_reconcile
        self._unobserved = state.unobserved_bars
        self._verify_materialized(event_seq)

    def _verify_materialized(self, event_seq: int) -> None:
        """The journal and the checkpoint must tell the same story."""

        for event in self.store.events():
            if event.seq > event_seq and event.kind not in INFORMATIONAL:
                raise RecoveryError(
                    f"the journal is ahead of the checkpoint at {event.event_id} ({event.kind})"
                )

        ledger = [e for e in self.store.events("ledger") if e.seq <= event_seq]
        journaled = tuple(_load(LedgerEntry, e.payload) for e in ledger)
        if journaled != self.ledger.entries:
            raise RecoveryError("the ledger journal differs from the checkpoint ledger")
        recorded: dict[str, int] = {}
        for event in self.store.events("order_event"):
            if event.seq <= event_seq:
                order_id = str(event.payload["order_id"])
                recorded[order_id] = recorded.get(order_id, 0) + 1
        for order_id, count in self.sim.event_counts().items():
            if recorded.get(order_id, 0) != count:
                raise RecoveryError(f"the journal of order {order_id} differs from the checkpoint")
        if self.store.count() and self.store.events("start")[0].payload["fingerprint"] != (
            self.config.fingerprint()
        ):
            raise RecoveryError("the journal starts under another configuration")

    def _state(self) -> PaperState:
        return PaperState(
            config_fingerprint=self.config.fingerprint(),
            label=self.config.label,
            ledger=self.ledger.snapshot(),
            simulator=self.sim.snapshot(),
            breaker=self.breaker,
            last_open=tuple(sorted(self._last_open.items())),
            last_hash=tuple(sorted(self._last_hash.items())),
            blocked=tuple(sorted(self._blocked.items())),
            halted=self.halted,
            units=self._units,
            since_reconcile=self._since_reconcile,
            unobserved_bars=self._unobserved,
        )

    # --------------------------------------------------------------------- utils

    def _alive(self) -> None:
        if self._failed is not None:
            raise EngineFailed(f"a unit failed ({type(self._failed).__name__}); reopen the engine")

    def _commit(self, unit: _Unit) -> None:
        self._units += 1
        self.store.commit(unit.events, self._state().model_dump_json())

    def _diff_events(
        self, unit: _Unit, at: datetime, counts: dict[str, int], ledger_before: int
    ) -> None:
        for order_id, index, event in self.sim.events_after(counts):
            unit.events.append(
                NewEvent(
                    f"order_event:{order_id}:{index}",
                    "order_event",
                    event.at,
                    {"order_id": order_id, "index": index, "event": _dump(event)},
                )
            )
        for entry in self.ledger.entries[ledger_before:]:
            unit.events.append(
                NewEvent(f"ledger:{entry.entry_id}", "ledger", entry.at, _dump(entry))
            )

    def _marks(self) -> dict[str, Decimal]:
        return dict(self.sim.marks)

    def _journal_only(self, event: NewEvent) -> None:
        """Record something that does not change the account."""

        try:
            self.store.commit([event], None)
        except BaseException as exc:
            self._failed = exc
            raise

    # ------------------------------------------------------------- seed / warm-up

    def seed(self, key: str, bars: Sequence[IndicatorBar]) -> None:
        """Fill a series' window with history the account has already accounted for.

        The history is read from the feed and never stored. On a new account the newest
        seeded bar becomes the baseline of the series; on a restored one only bars up to
        the last processed candle are accepted.
        """

        self._alive()
        if key not in self._windows:
            raise PaperError(f"unknown series {key}")
        if not bars:
            return
        self._check_series(bars)
        last = self._last_open.get(key)
        if last is not None and bars[-1].open_at > last:
            raise PaperError("seed history stops at the last processed candle; ingest the rest")
        window = self._windows[key]
        merged = {b.open_at: b for b in window} | {b.open_at: b for b in bars}
        ordered = [merged[opened] for opened in sorted(merged)]
        window.clear()
        window.extend(ordered[-self.config.window :])
        if last is None:
            baseline = bars[-1]
            self._last_open[key] = baseline.open_at
            self._last_hash[key] = bar_hash(baseline)
            self.guard.note_bar(key, baseline.available_at)
            unit = _Unit(
                [
                    NewEvent(
                        f"baseline:{key}:{baseline.open_at.isoformat()}",
                        "baseline",
                        baseline.available_at,
                        {
                            "key": key,
                            "open_at": baseline.open_at.isoformat(),
                            "hash": bar_hash(baseline),
                        },
                    )
                ]
            )
            try:
                self._commit(unit)
            except BaseException as exc:
                self._failed = exc
                raise

    def _check_series(self, bars: Sequence[IndicatorBar]) -> None:
        for older, newer in zip(bars, bars[1:], strict=False):
            if newer.open_at <= older.open_at:
                raise PaperError("history must be in increasing order")
        for bar in bars:
            if not self._on_grid(bar):
                raise PaperError("history has a bar off the series grid")

    def _on_grid(self, bar: IndicatorBar) -> bool:
        step = self.config.step
        return bar.end_at - bar.open_at == step and (
            bar.open_at - datetime(1970, 1, 1, tzinfo=UTC)
        ) % step == timedelta(0)

    def warm_up(self, key: str, bars: Sequence[IndicatorBar]) -> int:
        """Seed what is already accounted for and catch up the rest without deciding."""

        self._alive()
        last = self._last_open.get(key)
        past = [b for b in bars if last is None or b.open_at <= last]
        newer = [b for b in bars if last is not None and b.open_at > last]
        self.seed(key, past)
        processed = 0
        for bar in newer:
            result = self.ingest(key, bar, decide=False)
            processed += result.processed
        return processed

    def catch_up(self, history: Mapping[str, Sequence[IndicatorBar]]) -> int:
        """Restore every series after a restart: seed what was accounted for, replay the rest.

        The account has one clock, so the bars of all series that came after the last
        checkpoint are applied together in availability order, never series by series,
        and none of them may open a position.
        """

        self._alive()
        newer: list[tuple[datetime, str, IndicatorBar]] = []
        for key, bars in sorted(history.items()):
            last = self._last_open.get(key)
            self.seed(key, [b for b in bars if last is None or b.open_at <= last])
            newer.extend((b.end_at, key, b) for b in bars if last is not None and b.open_at > last)
        processed = 0
        for _, key, bar in sorted(newer, key=lambda item: (item[0], item[1])):
            processed += self.ingest(key, bar, decide=False).processed
        return processed

    # ------------------------------------------------------------------- ingest

    def ingest(self, key: str, bar: IndicatorBar, *, decide: bool = True) -> IngestResult:
        """Apply one closed candle; safe to call again with the same candle."""

        self._alive()
        if key not in self._windows:
            return IngestResult("unknown_series", key, bar.open_at)
        if not self._on_grid(bar):
            self._journal_only(
                NewEvent(
                    f"bar_rejected:{key}:{bar.open_at.isoformat()}:{bar_hash(bar)[:16]}",
                    "bar_rejected",
                    bar.available_at,
                    {"key": key, "reason": "off_grid", "open_at": bar.open_at.isoformat()},
                )
            )
            return IngestResult("off_grid", key, bar.open_at)
        digest = bar_hash(bar)
        last = self._last_open.get(key)
        if last is not None:
            if bar.open_at < last:
                self._journal_only(
                    NewEvent(
                        f"bar_late:{key}:{bar.open_at.isoformat()}:{digest[:16]}",
                        "bar_late",
                        bar.available_at,
                        {"key": key, "open_at": bar.open_at.isoformat(), "hash": digest},
                    )
                )
                return IngestResult("late", key, bar.open_at)
            if bar.open_at == last:
                if digest == self._last_hash.get(key):
                    return IngestResult("duplicate", key, bar.open_at)
                return self._conflict(key, bar, digest)
        if last is not None and bar.open_at > last + self.config.step:
            return self._buffer(key, bar, decide)
        return self._process_chain(key, bar, decide)

    def _conflict(self, key: str, bar: IndicatorBar, digest: str) -> IngestResult:
        self._blocked[key] = "revision_conflict"
        unit = _Unit(
            [
                NewEvent(
                    f"bar_conflict:{key}:{bar.open_at.isoformat()}:{digest[:16]}",
                    "bar_conflict",
                    bar.available_at,
                    {
                        "key": key,
                        "open_at": bar.open_at.isoformat(),
                        "processed_hash": self._last_hash.get(key),
                        "received_hash": digest,
                        "action": "series blocked for new decisions until an operator clears it",
                    },
                )
            ]
        )
        self._commit_or_fail(unit)
        return IngestResult("conflict", key, bar.open_at, blocked=("revision_conflict",))

    def _buffer(self, key: str, bar: IndicatorBar, decide: bool) -> IngestResult:
        if self._blocked.get(key) == "gap_unrecovered":
            # Already given up on this gap: the feed must backfill and redeliver, so a
            # bar that skips ahead is not held (nothing grows without bound).
            return IngestResult("buffered", key, bar.open_at, blocked=("gap_unrecovered",))
        buffer = self._buffers[key]
        held = buffer.get(bar.open_at)
        if held is not None:
            if bar_hash(held.bar) == bar_hash(bar):
                return IngestResult("duplicate", key, bar.open_at)
            return self._conflict(key, bar, bar_hash(bar))
        buffer[bar.open_at] = _Pending(bar, decide)
        events = [
            NewEvent(
                f"bar_buffered:{key}:{bar.open_at.isoformat()}",
                "bar_buffered",
                bar.available_at,
                {"key": key, "open_at": bar.open_at.isoformat(), "waiting_for": "earlier bars"},
            )
        ]
        if len(buffer) > self.config.guard.max_buffer:
            buffer.clear()
            self._blocked[key] = "gap_unrecovered"
            events.append(
                NewEvent(
                    f"gap_unrecovered:{key}:{bar.open_at.isoformat()}:{self._units}",
                    "gap_unrecovered",
                    bar.available_at,
                    {"key": key, "last_processed": self._last_open[key].isoformat()},
                )
            )
            self._commit_or_fail(_Unit(events))
            return IngestResult("buffered", key, bar.open_at, blocked=("gap_unrecovered",))
        self._commit_or_fail(_Unit(events), checkpoint=False)
        return IngestResult("buffered", key, bar.open_at)

    def _commit_or_fail(self, unit: _Unit, *, checkpoint: bool = True) -> None:
        try:
            if checkpoint:
                self._commit(unit)
            else:
                self.store.commit(unit.events, None)
        except BaseException as exc:
            self._failed = exc
            raise

    def _process_chain(self, key: str, bar: IndicatorBar, decide: bool) -> IngestResult:
        total = _Unit()
        count = 0
        current: _Pending | None = _Pending(bar, decide)
        while current is not None:
            unit = self._process(key, current.bar, current.decide)
            count += 1
            total.fills.extend(unit.fills)
            total.signals += unit.signals
            total.orders += unit.orders
            total.blocked = unit.blocked
            if unit.events == [] and unit.blocked:
                # A bar refused before any change (cross-series order): stop the chain.
                return IngestResult(
                    "cross_series_late",
                    key,
                    current.bar.open_at,
                    processed=count - 1,
                    blocked=unit.blocked,
                )
            following = self._last_open[key] + self.config.step
            current = self._buffers[key].pop(following, None)
        return IngestResult(
            "processed",
            key,
            bar.open_at,
            processed=count,
            fills=tuple(total.fills),
            signals=total.signals,
            orders=total.orders,
            blocked=total.blocked,
        )

    # ---------------------------------------------------------------- one candle

    def _process(self, key: str, bar: IndicatorBar, decide: bool) -> _Unit:
        exposed = self.ledger.quantity(key) != 0 or any(
            f"{o.venue}|{o.market}|{o.instrument}" == key for o in self.sim.live_orders()
        )
        last_at, clock = self.ledger.last_at, self.sim.clock
        behind_clock = clock is not None and bar.available_at < clock
        behind_ledger = exposed and last_at is not None and bar.end_at < last_at
        if behind_clock or behind_ledger:
            # The account has a single clock: a bar that became available before something
            # already applied cannot be applied after it. Refuse it before any change.
            self._blocked[key] = "cross_series_late"
            unit = _Unit(
                [
                    NewEvent(
                        f"bar_rejected:{key}:{bar.open_at.isoformat()}:cross_series:{self._units}",
                        "bar_rejected",
                        bar.available_at,
                        {
                            "key": key,
                            "reason": "cross_series_late",
                            "open_at": bar.open_at.isoformat(),
                            "simulator_clock": None if clock is None else clock.isoformat(),
                            "ledger_last_at": None if last_at is None else last_at.isoformat(),
                        },
                    )
                ]
            )
            self._commit_or_fail(unit)
            unit.events = []
            unit.blocked = ("cross_series_late",)
            return unit
        unit = _Unit()
        try:
            counts = self.sim.event_counts()
            ledger_before = len(self.ledger.entries)
            book = self._books.get(key)
            fills = self.sim.on_bar(key, bar, book)
            unit.fills.extend(fills)
            self._windows[key].append(bar)
            previous = self._last_open.get(key)
            self._last_open[key] = bar.open_at
            self._last_hash[key] = bar_hash(bar)
            if self._blocked.get(key) == "gap_unrecovered" and (
                previous is None or bar.open_at == previous + self.config.step
            ):
                del self._blocked[key]
            self.guard.note_bar(key, bar.available_at)
            marks = self._marks()
            valuation = self.ledger.observe(marks, bar.available_at)
            reasons = self._gate(key, bar, decide)
            unit.blocked = reasons
            summary: dict[str, object] = {
                "key": key,
                "open_at": bar.open_at.isoformat(),
                "hash": bar_hash(bar),
                "fills": len(fills),
                "decided": not reasons,
                "equity": str(valuation.equity),
                "gross": str(valuation.gross),
            }
            if reasons:
                summary["blocked_by"] = list(reasons)
            else:
                self._decide(key, bar, unit)
                summary["signals"] = unit.signals
                summary["orders"] = unit.orders
                if unit.skipped:
                    summary["skipped"] = dict(sorted(unit.skipped.items()))
            unit.events.insert(
                0,
                NewEvent(
                    f"bar:{key}:{bar.open_at.isoformat()}", "bar_applied", bar.available_at, summary
                ),
            )
            for fill in fills:
                unit.events.append(
                    NewEvent(f"fill:{fill.fill_id}", "fill", fill.known_at, _dump(fill))
                )
            self._diff_events(unit, bar.available_at, counts, ledger_before)
            self._since_reconcile += 1
            if self._since_reconcile >= self.config.guard.reconcile_every:
                self._since_reconcile = 0
                check = self.ledger.reconcile()
                unit.events.append(
                    NewEvent(
                        f"reconcile:{self._units + 1}",
                        "reconcile",
                        bar.available_at,
                        {"ok": check.ok, "issues": list(check.issues), "entries": check.entries},
                    )
                )
                if not check.ok:
                    self.halted = "reconcile_failed"
            self._commit(unit)
        except BaseException as exc:
            self._failed = exc
            raise
        return unit

    def _gate(self, key: str, bar: IndicatorBar, decide: bool) -> tuple[str, ...]:
        reasons: list[str] = []
        if not decide:
            reasons.append("catch_up")
        if self.halted is not None:
            reasons.append(f"halted:{self.halted}")
        if key in self._blocked:
            reasons.append(f"series_blocked:{self._blocked[key]}")
        if decide:
            reasons.extend(self.guard.reasons())
            if self._now() - bar.available_at > self.config.guard.max_decision_age:
                reasons.append("bar_too_old")
            if len(self._windows[key]) < 2:
                reasons.append("no_history")
        return tuple(reasons)

    # ------------------------------------------------------------------ decisions

    def _decide(self, key: str, bar: IndicatorBar, unit: _Unit) -> None:
        as_of = bar.available_at
        view = _LiveView(self, as_of)
        marks = self._marks()
        for decision in self._steps[key].decisions(view):
            if decision.status != "signal":
                continue
            unit.signals += 1
            if self._busy(key):
                unit.skipped["position_or_entry_open"] += 1
                continue
            volatility = self._volatility(key, decision)
            if volatility is None:
                unit.skipped["volatility_unavailable"] += 1
                continue
            market = self._market(key, as_of, volatility, marks)
            if market is None:
                unit.skipped["marks_unavailable"] += 1
                continue
            unit.events.append(
                NewEvent(f"signal:{decision.decision_id}", "signal", as_of, _dump(decision))
            )
            result = evaluate(
                RiskRequest(
                    as_of=as_of,
                    policy=self.config.risk,
                    portfolio=self.ledger.portfolio(marks, as_of),
                    market=market,
                    breaker=self.breaker,
                    intent=decision,
                )
            )
            self.breaker = result.breaker_after
            unit.events.append(NewEvent(f"risk:{result.decision_id}", "risk", as_of, _dump(result)))
            if result.outcome not in ("approve", "reduce"):
                continue
            self._place(result, decision, as_of, unit)

    def _place(
        self, result: RiskDecision, decision: StrategyDecision, as_of: datetime, unit: _Unit
    ) -> None:
        prefix = f"{decision.instrument}:{as_of.isoformat()}:{decision.strategy}"
        self.sim.register_approval(result)
        orders = bracket_from_decision(
            result, decision, prefix=prefix, submitted_at=as_of, entry=self.config.entry
        )
        for order in orders:
            self.sim.submit(order)
            unit.events.append(NewEvent(f"order:{order.order_id}", "order", as_of, _dump(order)))
        unit.orders += len(orders)

    def _busy(self, key: str) -> bool:
        return self.ledger.quantity(key) != 0 or any(
            f"{o.venue}|{o.market}|{o.instrument}" == key and o.parent_id is None
            for o in self.sim.live_orders()
        )

    def _volatility(self, key: str, decision: StrategyDecision) -> Volatility | None:
        count = self.config.volatility_returns
        bars = tuple(self._windows[key])[-(count + 1) :]
        if len(bars) < count + 1:
            return None
        step = self.config.step
        with localcontext(CONTEXT):
            returns = [b.close / a.close - 1 for a, b in zip(bars, bars[1:], strict=False)]
            value = statistics.stdev(returns) * Decimal(decision.horizon // step).sqrt()
        spec = self.ledger.spec(key)
        return Volatility(
            venue=spec.venue,
            market=spec.market,
            instrument=spec.instrument,
            observed_at=bars[-1].end_at,
            available_at=bars[-1].available_at,
            source=f"paper:stdev-{self.config.timeframe}-returns",
            value=value,
            horizon=decision.horizon,
            method=f"sample-stdev-{count}x{self.config.timeframe}-sqrt-scaled",
        )

    def _market(
        self, key: str, as_of: datetime, volatility: Volatility, marks: dict[str, Decimal]
    ) -> MarketSnapshot | None:
        held = {p.key for p in self.ledger.portfolio(marks, as_of).positions}
        keys = sorted({key, *held})
        observed: list[Mark] = []
        for item in keys:
            window = self._windows[item]
            if item not in marks or not window:
                return None
            last = window[-1]
            spec = self.ledger.spec(item)
            observed.append(
                Mark(
                    venue=spec.venue,
                    market=spec.market,
                    instrument=spec.instrument,
                    observed_at=last.end_at,
                    available_at=last.available_at,
                    source="paper-kline-close",
                    price=marks[item],
                )
            )
        books = tuple(b for k, b in sorted(self._books.items()) if k in keys)
        return MarketSnapshot(
            as_of=as_of,
            specs=tuple(self.ledger.spec(k) for k in keys),
            marks=tuple(observed),
            books=books,
            volatilities=(volatility,),
        )

    # ------------------------------------------------------- account operations

    def apply_funding(self, event: FundingEvent) -> bool:
        """Settle funding on a margin position; the same event twice changes nothing."""

        self._alive()
        last_at = self.ledger.last_at
        if last_at is not None and event.funding_time < last_at:
            self._journal_only(
                NewEvent(
                    f"funding_rejected:{event.event_id}",
                    "funding_rejected",
                    event.known_at,
                    {"event_id": event.event_id, "reason": "older than the ledger"},
                )
            )
            return False
        unit = _Unit()
        try:
            counts = self.sim.event_counts()
            before = len(self.ledger.entries)
            entry = self.ledger.apply_funding(event)
            unit.events.append(
                NewEvent(
                    f"funding:{event.event_id}",
                    "funding",
                    event.known_at,
                    {"event": _dump(event), "applied": entry is not None},
                )
            )
            self._diff_events(unit, event.known_at, counts, before)
            self._commit(unit)
        except BaseException as exc:
            self._failed = exc
            raise
        return entry is not None

    def cancel(self, order_id: str, at: datetime) -> None:
        """Ask to cancel an order; a live one stays fillable until the cancel takes effect."""

        self._alive()
        known = {o.order_id for o in self.sim.live_orders()}
        if order_id not in known and order_id not in self.sim.event_counts():
            raise PaperError(f"unknown order {order_id}")
        if order_id not in known:
            return  # already terminal: nothing to cancel
        if self.sim.clock is not None and at < self.sim.clock:
            raise PaperError("a cancel cannot be older than the simulator clock")
        unit = _Unit()
        try:
            counts = self.sim.event_counts()
            before = len(self.ledger.entries)
            self.sim.cancel(order_id, at)
            unit.events.append(
                NewEvent(
                    f"cancel_requested:{order_id}:{at.isoformat()}",
                    "cancel_requested",
                    at,
                    {"order_id": order_id},
                )
            )
            self._diff_events(unit, at, counts, before)
            self._commit(unit)
        except BaseException as exc:
            self._failed = exc
            raise

    def halt(self, reason: str, at: datetime) -> None:
        self._alive()
        if not reason.strip():
            raise PaperError("a halt needs a reason")
        if self.halted is None:
            self.halted = reason
        self._operator("halt", reason, at)

    def resume(self, reason: str, at: datetime) -> None:
        """Lift a halt after reconciling; refused while the ledger does not reconcile."""

        self._alive()
        check = self.ledger.reconcile()
        if not check.ok:
            raise PaperError(f"cannot resume: ledger does not reconcile: {check.issues}")
        self.halted = None
        self._operator("resume", reason, at)

    def clear_block(self, key: str, reason: str, at: datetime) -> None:
        self._alive()
        self._blocked.pop(key, None)
        self._operator(f"clear_block:{key}", reason, at)

    def accept_gap(self, key: str, to_open_at: datetime, reason: str, at: datetime) -> None:
        """Declare the bars up to ``to_open_at`` lost: their stops were never observed.

        The count of unobserved bars stays in the state and the report, because a
        position held across them was not protected by the simulator.
        """

        self._alive()
        last = self._last_open.get(key)
        if last is None or to_open_at <= last or not reason.strip():
            raise PaperError("a gap is accepted forward, with a reason")
        lost = int((to_open_at - last) / self.config.step)
        self._last_open[key] = to_open_at
        self._unobserved += lost
        self._blocked.pop(key, None)
        self._buffers[key].clear()
        self._windows[key].clear()  # a window across the gap would mix discontinuous bars
        self._last_hash.pop(key, None)
        self._operator(f"accept_gap:{key}", f"{reason} ({lost} bars unobserved)", at)

    def reset_breaker(self, operator: str, at: datetime) -> None:
        """Explicit breaker reset with the drawdown computed from the book."""

        self._alive()
        marks = self._marks()
        keys = sorted(self.ledger.keys())
        if any(k not in marks or not self._windows[k] for k in keys):
            raise PaperError("cannot reset the breaker without a current mark for every position")
        observed = []
        for k in keys:
            spec, last = self.ledger.spec(k), self._windows[k][-1]
            observed.append(
                Mark(
                    venue=spec.venue,
                    market=spec.market,
                    instrument=spec.instrument,
                    observed_at=last.end_at,
                    available_at=last.available_at,
                    source="paper-kline-close",
                    price=marks[k],
                )
            )
        market = MarketSnapshot(
            as_of=at, specs=tuple(self.ledger.spec(k) for k in keys), marks=tuple(observed)
        )
        self.breaker = reset_breaker(
            self.breaker, self.config.risk, at, operator, self.ledger.portfolio(marks, at), market
        )
        self._operator("reset_breaker", operator, at)

    def _operator(self, action: str, reason: str, at: datetime) -> None:
        unit = _Unit(
            [
                NewEvent(
                    f"operator:{self._units + 1}:{action}",
                    "operator",
                    at,
                    {"action": action, "reason": reason},
                )
            ]
        )
        self._commit_or_fail(unit)

    # ------------------------------------------------------------ book and feed

    def report_book(self, book: BookState | None, key: str, reason: str = "") -> None:
        """Hand the engine a visible book, or flag the book of ``key`` invalid (``None``)."""

        self._alive()
        if book is None:
            self._books.pop(key, None)
            self.guard.set_book(key, False, reason or "missing")
        else:
            if book.key != key:
                raise PaperError("the book belongs to another series")
            self._books[key] = book
            self.guard.set_book(key, True)

    def set_connected(self, connected: bool, note: str = "") -> None:
        self.guard.set_connected(connected, note)

    # ------------------------------------------------------------------- reports

    def reconcile(self) -> dict[str, object]:
        """Ledger identities plus journal-versus-state equality; halts on any failure."""

        self._alive()
        check = self.ledger.reconcile()
        issues = list(check.issues)
        try:
            self.store.verify_chain()
            seq = self.store.checkpoint()
            if seq is not None:
                self._verify_materialized(seq[0])
        except (StoreError, RecoveryError) as exc:
            issues.append(str(exc))
        return {"ok": not issues, "issues": issues, "entries": check.entries}

    def status(self) -> dict[str, object]:
        marks = self._marks()
        as_of = self.sim.clock or self.config.started_at
        valuation = self.ledger.valuation(marks, as_of)
        return {
            "account_id": self.config.account_id,
            "mode": self.config.mode,
            "label": self.config.label,
            "config_fingerprint": self.config.fingerprint(),
            "units": self._units,
            "halted": self.halted,
            "blocked_series": dict(sorted(self._blocked.items())),
            "breaker": self.breaker.status,
            "unobserved_bars": self._unobserved,
            "equity": str(valuation.equity),
            "peak_equity": str(max(self.ledger.peak, valuation.equity)),
            "cash": str(valuation.cash),
            "positions": list(self.ledger.keys()),
            "live_orders": len(self.sim.live_orders()),
            "ledger_entries": len(self.ledger.entries),
            "ledger_fingerprint": self.ledger.fingerprint(),
            "simulator_fingerprint": self.sim.fingerprint(),
            "guard": self.guard.snapshot(),
            "last_open": {k: v.isoformat() for k, v in sorted(self._last_open.items())},
        }

    def close(self) -> None:
        self.store.close()


__all__ = [
    "AdmissionError",
    "EngineFailed",
    "IngestResult",
    "PaperEngine",
    "PaperError",
    "RecoveryError",
    "bar_hash",
]
