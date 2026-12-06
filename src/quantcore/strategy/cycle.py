"""Signal life cycle: open, repeat, reverse, expire and invalidate, idempotently.

The cycle is an immutable value. ``apply`` consumes decisions in cutoff order per
key (strategy version, parameter set, series); resubmitting a processed decision is
a no-op. ``observe`` consumes closed bars: a bar that touches the simulated stop
after the decision and before it expires invalidates the signal at the bar's
availability. Expiry inside ``apply`` only touches the decision's own key, so the
interleaving of keys does not change the result. Policy v1: a repeated signal keeps
the original record, validity and references (it is not renewed). Signals are
simulated research objects: nothing here is an order.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.strategy.contracts import StrategyDecision

type RecordStatus = Literal["active", "expired", "invalidated", "reversed"]
type EventKind = Literal[
    "opened", "duplicate", "repeated", "reversed", "expired", "invalidated", "kept", "ignored"
]
type Key = tuple[object, ...]


@dataclass(frozen=True, slots=True)
class SignalRecord:
    decision: StrategyDecision
    status: RecordStatus = "active"
    closed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CycleEvent:
    at: datetime
    kind: EventKind
    decision_id: str
    detail: str


@dataclass(frozen=True, slots=True)
class SignalCycle:
    records: tuple[SignalRecord, ...] = ()
    processed: frozenset[str] = frozenset()
    last_cutoff: tuple[tuple[Key, datetime], ...] = ()

    def active(self, key: Key) -> SignalRecord | None:
        for record in self.records:
            if record.status == "active" and record.decision.key == key:
                return record
        return None

    def _close(self, record: SignalRecord, status: RecordStatus, at: datetime) -> SignalCycle:
        closed = replace(record, status=status, closed_at=at)
        return replace(
            self, records=tuple(closed if item is record else item for item in self.records)
        )

    def expire(
        self, as_of: datetime, key: Key | None = None
    ) -> tuple[SignalCycle, tuple[CycleEvent, ...]]:
        """Close active signals (of ``key``, or all) whose validity ended by ``as_of``."""

        cycle: SignalCycle = self
        events: list[CycleEvent] = []
        for record in self.records:
            until = record.decision.valid_until
            if key is not None and record.decision.key != key:
                continue
            if record.status == "active" and until is not None and until <= as_of:
                cycle = cycle._close(record, "expired", until)
                events.append(
                    CycleEvent(until, "expired", record.decision.decision_id, "validity ended")
                )
        return cycle, tuple(events)

    def observe(
        self, series: SeriesId, bar: IndicatorBar
    ) -> tuple[SignalCycle, tuple[CycleEvent, ...]]:
        """Invalidate active signals of ``series`` whose stop the bar touched while current."""

        cycle: SignalCycle = self
        events: list[CycleEvent] = []
        for record in self.records:
            decision = record.decision
            references, bars = decision.references, decision.bars
            if record.status != "active" or references is None or bars is None:
                continue
            if bars.series != series:
                continue
            if bar.open_at < bars.window_end or decision.valid_until is None:
                continue
            if bar.available_at >= decision.valid_until:
                continue
            touched = (
                bar.low <= references.stop
                if decision.direction == "long"
                else bar.high >= references.stop
            )
            if touched:
                cycle = cycle._close(record, "invalidated", bar.available_at)
                events.append(
                    CycleEvent(
                        bar.available_at,
                        "invalidated",
                        decision.decision_id,
                        f"bar {bar.reference} touched stop {references.stop}",
                    )
                )
        return cycle, tuple(events)

    def apply(self, decision: StrategyDecision) -> tuple[SignalCycle, tuple[CycleEvent, ...]]:
        """Consume one decision; identical resubmission changes nothing."""

        identifier = decision.decision_id
        if identifier in self.processed:
            return self, (CycleEvent(decision.as_of, "duplicate", identifier, "already applied"),)
        key = decision.key
        last = dict(self.last_cutoff).get(key)
        if last is not None and decision.as_of <= last:
            raise ValueError("decisions of one key must arrive in strictly increasing cutoffs")
        cycle, events = self.expire(decision.as_of, key)
        events_list = list(events)
        current = cycle.active(key)
        if decision.status != "signal":
            kind: EventKind = "kept" if current is not None else "ignored"
            events_list.append(CycleEvent(decision.as_of, kind, identifier, decision.status))
        elif current is not None and current.decision.direction == decision.direction:
            events_list.append(
                CycleEvent(
                    decision.as_of,
                    "repeated",
                    identifier,
                    f"same direction as active {current.decision.decision_id}",
                )
            )
        else:
            if current is not None:
                cycle = cycle._close(current, "reversed", decision.as_of)
                events_list.append(
                    CycleEvent(
                        decision.as_of,
                        "reversed",
                        current.decision.decision_id,
                        f"replaced by {identifier}",
                    )
                )
            cycle = replace(cycle, records=(*cycle.records, SignalRecord(decision)))
            events_list.append(
                CycleEvent(decision.as_of, "opened", identifier, str(decision.direction))
            )
        cutoffs = dict(cycle.last_cutoff) | {key: decision.as_of}
        cycle = replace(
            cycle,
            processed=cycle.processed | {identifier},
            last_cutoff=tuple(sorted(cutoffs.items(), key=lambda item: repr(item[0]))),
        )
        return cycle, tuple(events_list)

    def run(
        self, decisions: Iterable[StrategyDecision]
    ) -> tuple[SignalCycle, tuple[CycleEvent, ...]]:
        cycle: SignalCycle = self
        events: list[CycleEvent] = []
        for decision in decisions:
            cycle, produced = cycle.apply(decision)
            events.extend(produced)
        return cycle, tuple(events)
