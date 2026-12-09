"""Synthetic controlled cases for the F7.1 paper engine: ledger, recovery and fail-closed."""

import ast
import json
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from paper_support import (
    BTC,
    DELAY,
    ETH,
    FIVE,
    MARGIN,
    OPEN,
    T0,
    Clock,
    Dip,
    bar,
    config,
    make_engine,
    run_bars,
    spec,
)

import quantcore.paper as paper_package
from quantcore.execution.ledger import FundingEvent
from quantcore.paper.config import GuardPolicy, PaperConfig
from quantcore.paper.engine import (
    AdmissionError,
    EngineFailed,
    PaperEngine,
    PaperError,
    RecoveryError,
    bar_hash,
)
from quantcore.paper.store import NewEvent, PaperStore, SimulatedCrash, StoreError
from quantcore.risk.breaker import trip
from quantcore.risk.contracts import BookState, RiskPolicy
from quantcore.strategy.engine import StrategyConfig

pytestmark = pytest.mark.synthetic


@pytest.fixture(autouse=True)
def _close_stores() -> Iterator[None]:
    yield
    while OPEN:
        OPEN.pop().close()


SEED = range(0, 60)
LIVE = range(60, 150)


def _store(path: Path) -> PaperStore:
    store = PaperStore(path)
    OPEN.append(store)
    return store


def seeded(
    path: Path, cfg: PaperConfig | None = None, fault: object = None
) -> tuple[PaperEngine, Clock]:
    engine, clock = make_engine(path, cfg, fault)  # type: ignore[arg-type]
    engine.seed(BTC, [bar(i) for i in SEED])
    return engine, clock


def fingerprints(engine: PaperEngine) -> tuple[str, str]:
    return engine.ledger.fingerprint(), engine.sim.fingerprint()


def kinds(engine: PaperEngine) -> Counter[str]:
    return Counter(e.kind for e in engine.store.events() if e.kind != "bar_late")


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    engine, clock = seeded(tmp_path_factory.mktemp("ref") / "ref.sqlite3")
    run_bars(engine, clock, LIVE)
    result = {
        "fingerprints": fingerprints(engine),
        "kinds": kinds(engine),
        "status": engine.status(),
    }
    engine.close()
    return result


# --- accounting and reuse ---------------------------------------------------------------


def test_the_account_trades_reconciles_and_is_deterministic(
    tmp_path: Path, reference: dict[str, object]
) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    statuses = run_bars(engine, clock, LIVE)
    assert set(statuses) == {"processed"}
    assert fingerprints(engine) == reference["fingerprints"]
    counts = kinds(engine)
    assert counts["fill"] > 5 and counts["fill"] == counts["ledger"]
    assert counts["order"] >= 3 and counts["risk"] == counts["signal"]
    assert engine.reconcile() == {"ok": True, "issues": [], "entries": counts["ledger"]}
    status = engine.status()
    assert status["mode"] == "paper" and status["label"] == "exploratory"
    assert status["units"] == len(LIVE) + 1  # the baseline and one unit per bar
    # The journal never carries a candle: only identity and content hash.
    for event in engine.store.events("bar_applied"):
        assert set(event.payload) <= {
            "key",
            "open_at",
            "hash",
            "fills",
            "decided",
            "equity",
            "gross",
            "signals",
            "orders",
            "skipped",
            "blocked_by",
        }


def test_every_order_leaves_the_engine_only_as_a_simulated_ledger_entry(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    run_bars(engine, clock, LIVE)
    approved = {e.payload["outcome"] for e in engine.store.events("risk")}
    assert approved <= {"approve", "reduce", "reject", "abstain"}
    for event in engine.store.events("order"):
        if not event.payload["reduce_only"]:
            assert event.payload["risk_decision_id"] is not None  # no order without approval


def test_materialized_state_equals_the_journal_after_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "a.sqlite3"
    engine, clock = seeded(path)
    run_bars(engine, clock, range(60, 110))
    before = fingerprints(engine)
    engine.close()
    reopened, _ = make_engine(path)
    assert fingerprints(reopened) == before
    assert reopened.reconcile()["ok"] is True
    ledger = [e.payload["entry_id"] for e in reopened.store.events("ledger")]
    assert ledger == [e.entry_id for e in reopened.ledger.entries]


# --- redelivery, order and gaps ------------------------------------------------------------


def test_redelivery_and_late_bars_change_nothing(
    tmp_path: Path, reference: dict[str, object]
) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    for index in LIVE:
        item = bar(index)
        clock.now = item.available_at
        assert engine.ingest(BTC, item).status == "processed"
        assert engine.ingest(BTC, item).status == "duplicate"  # same bar again
        assert engine.ingest(BTC, bar(index - 3)).status in ("late", "duplicate")
    assert fingerprints(engine) == reference["fingerprints"]
    assert kinds(engine) == reference["kinds"]


def test_bars_that_arrive_out_of_order_wait_for_the_missing_one(
    tmp_path: Path, reference: dict[str, object]
) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    order = []
    for block in range(60, 150, 3):
        order += [block + 1, block, block + 2]  # each triple arrives scrambled
    statuses = []
    for index in order:
        item = bar(index)
        clock.now = max(clock.now, item.available_at)
        statuses.append(engine.ingest(BTC, item))
    assert statuses[0].status == "buffered" and statuses[1].processed == 2
    # Every bar was applied in its own order. A bar released by a later one is older than
    # the decision age, so it settles orders but opens nothing: that is not the in-order run.
    assert engine.status()["last_open"][BTC] == bar(149).open_at.isoformat()
    applied = engine.store.events("bar_applied")
    assert len(applied) == len(LIVE)
    assert any("bar_too_old" in e.payload.get("blocked_by", ()) for e in applied)  # type: ignore[operator]
    assert engine.status()["blocked_series"] == {} and engine.reconcile()["ok"] is True
    assert reference["fingerprints"]


def test_a_gap_larger_than_the_buffer_blocks_decisions_until_it_is_filled(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    run_bars(engine, clock, range(60, 70))
    orders_before = engine.store.count()
    results = []
    for index in range(75, 82):  # 70..74 missing: 7 bars exceed the buffer of 4
        clock.now = bar(index).available_at
        results.append(engine.ingest(BTC, bar(index)))
    assert results[-1].blocked == ("gap_unrecovered",)
    assert engine.status()["blocked_series"] == {BTC: "gap_unrecovered"}
    assert engine.status()["last_open"][BTC] == bar(69).open_at.isoformat()
    assert engine.store.count() > orders_before
    for index in range(70, 76):  # the feed backfills: decisions stay off for catch-up bars
        clock.now = bar(75).available_at
        result = engine.ingest(BTC, bar(index), decide=False)
        assert result.status == "processed"
    assert engine.status()["blocked_series"] == {}
    assert engine.reconcile()["ok"] is True


def test_a_revised_candle_halts_the_series_until_an_operator_clears_it(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    run_bars(engine, clock, range(60, 70))
    original = bar(69)
    revised = original.model_copy(update={"close": original.close + D("0.5")})
    revised = type(original).model_validate(
        revised.model_dump() | {"high": max(revised.high, revised.close)}
    )
    assert bar_hash(revised) != bar_hash(original)
    result = engine.ingest(BTC, revised)
    assert result.status == "conflict"
    follow = bar(70)
    clock.now = follow.available_at
    assert engine.ingest(BTC, follow).status == "processed"  # fills and stops keep running
    last = engine.store.events("bar_applied")[-1].payload
    assert "series_blocked:revision_conflict" in last["blocked_by"]  # type: ignore[operator]
    engine.clear_block(BTC, "reviewed the revision", follow.available_at)
    assert engine.status()["blocked_series"] == {}


def test_off_grid_and_unknown_series_are_refused_and_journaled(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    item = bar(60)
    shifted = type(item).model_validate(
        item.model_dump()
        | {
            "open_at": item.open_at + timedelta(minutes=1),
            "end_at": item.end_at + timedelta(minutes=1),
            "available_at": item.available_at + timedelta(minutes=1),
        }
    )
    assert engine.ingest(BTC, shifted).status == "off_grid"
    assert engine.ingest("other|spot|X/Y", item).status == "unknown_series"
    assert Counter(e.kind for e in engine.store.events())["bar_rejected"] == 1
    assert clock.now == T0


# --- crash and recovery ---------------------------------------------------------------------


class CrashAt:
    """Fault hook: die at a named point of the n-th commit."""

    def __init__(self, commit: int, point: str) -> None:
        self.commit, self.point, self.seen = commit, point, 0

    def __call__(self, point: str) -> None:
        if point == "begin":
            self.seen += 1
        if self.seen == self.commit and point == self.point:
            raise SimulatedCrash(f"{point} of commit {self.commit}")


def resume(path: Path) -> tuple[PaperEngine, Clock]:
    """Reopen after a death, rebuild the window from the feed and redeliver from the past."""

    engine, clock = make_engine(path)
    last = engine._last_open[BTC]
    done = int((last - T0) / FIVE)
    engine.warm_up(BTC, [bar(i) for i in range(0, done + 1)])
    for index in range(done - 4, 150):  # redelivery overlaps what was already committed
        item = bar(index)
        clock.now = item.available_at
        result = engine.ingest(BTC, item)
        assert result.status in ("processed", "duplicate", "late")
    return engine, clock


@pytest.mark.parametrize("point", ["begin", "after_events", "before_commit", "after_commit"])
@pytest.mark.parametrize("commit", [3, 9, 27, 51, 80])
def test_a_death_at_any_point_of_a_unit_recovers_to_the_uninterrupted_account(
    tmp_path: Path, reference: dict[str, object], commit: int, point: str
) -> None:
    path = tmp_path / "a.sqlite3"
    engine, clock = make_engine(path, fault=CrashAt(commit, point))
    with pytest.raises(SimulatedCrash):
        engine.seed(BTC, [bar(i) for i in SEED])
        run_bars(engine, clock, LIVE)
    with pytest.raises(EngineFailed):  # the poisoned engine refuses to go on
        engine.ingest(BTC, bar(1))
    engine.close()
    recovered, _ = resume(path) if commit > 2 else _restart_from_nothing(path)
    assert fingerprints(recovered) == reference["fingerprints"]
    assert kinds(recovered) == reference["kinds"]
    assert recovered.reconcile()["ok"] is True
    assert recovered.store.verify_chain() == recovered.store.count()


def _restart_from_nothing(path: Path) -> tuple[PaperEngine, Clock]:
    engine, clock = make_engine(path)
    engine.seed(BTC, [bar(i) for i in SEED])
    for index in LIVE:
        item = bar(index)
        clock.now = item.available_at
        engine.ingest(BTC, item)
    return engine, clock


def test_a_killed_process_leaves_a_consistent_account(
    tmp_path: Path, reference: dict[str, object]
) -> None:
    path = tmp_path / "killed.sqlite3"
    script = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(Path(__file__).parent)!r})\n"
        "from paper_support import *\n"
        "seen = [0]\n"
        "def fault(point):\n"
        "    if point == 'begin':\n"
        "        seen[0] += 1\n"
        "    if seen[0] == 40 and point == 'before_commit':\n"
        "        os._exit(9)\n"
        f"engine, clock = make_engine(__import__('pathlib').Path({str(path)!r}), fault=fault)\n"
        "engine.seed(BTC, [bar(i) for i in range(0, 60)])\n"
        "run_bars(engine, clock, range(60, 150))\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=300)
    assert done.returncode == 9, done.stderr.decode()
    recovered, _ = resume(path)
    assert fingerprints(recovered) == reference["fingerprints"]
    assert recovered.reconcile()["ok"] is True


def test_the_journal_detects_edits_removals_and_a_checkpoint_from_the_past(
    tmp_path: Path,
) -> None:
    path = tmp_path / "a.sqlite3"
    engine, clock = seeded(path)
    run_bars(engine, clock, range(60, 100))
    engine.close()
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        old = db.execute("SELECT event_seq, state, state_hash FROM checkpoint").fetchone()
    engine, clock = make_engine(path)
    engine.warm_up(BTC, [bar(i) for i in range(0, 100)])
    run_bars(engine, clock, range(100, 130))
    engine.close()
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        current = db.execute("SELECT event_seq, state, state_hash FROM checkpoint").fetchone()
        db.execute("UPDATE checkpoint SET event_seq = ?, state = ?, state_hash = ?", old)
    with pytest.raises(RecoveryError, match="ahead of the checkpoint"):
        make_engine(path)  # the journal moved on and the checkpoint did not
    with closing(
        sqlite3.connect(path, isolation_level=None)
    ) as db:  # an old state under the current position
        db.execute(
            "UPDATE checkpoint SET event_seq = ?, state = ?, state_hash = ?",
            (current[0], old[1], old[2]),
        )
    with pytest.raises(RecoveryError, match="differs"):
        make_engine(path)


def test_tampering_with_an_event_or_the_checkpoint_is_found(tmp_path: Path) -> None:
    path = tmp_path / "a.sqlite3"
    engine, clock = seeded(path)
    run_bars(engine, clock, range(60, 100))
    engine.close()
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("UPDATE events SET payload = replace(payload, '\"fills\":0', '\"fills\":7')")
    with pytest.raises(RecoveryError):
        make_engine(path)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("UPDATE checkpoint SET state = state || ' '")
    with pytest.raises(StoreError, match="checkpoint"):
        _store(path).checkpoint()


def test_an_event_id_cannot_be_reused_with_other_content(tmp_path: Path) -> None:
    store = _store(tmp_path / "s.sqlite3")
    event = NewEvent("e1", "note", T0, {"a": 1})
    assert store.commit([event], None) == (1, 0)
    assert store.commit([event], None) == (0, 1)
    with pytest.raises(StoreError, match="other content"):
        store.commit([NewEvent("e1", "note", T0, {"a": 2})], None)
    assert store.count() == 1  # the refused unit left nothing behind
    assert store.verify_chain() == 1


def test_a_store_belongs_to_one_configuration(tmp_path: Path) -> None:
    path = tmp_path / "a.sqlite3"
    engine, _ = seeded(path)
    engine.close()
    other = config(capital=D(20000))
    with pytest.raises(RecoveryError, match="configuration"):
        make_engine(path, other)


# --- fail-closed -----------------------------------------------------------------------------


def _orders_after(engine: PaperEngine, seq: int) -> int:
    return sum(1 for e in engine.store.events("order") if e.seq > seq)


def test_decisions_are_blocked_without_a_connection_but_stops_keep_running(
    tmp_path: Path,
) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    engine.set_connected(False, "socket closed")
    seq = engine.store.count()
    statuses = run_bars(engine, clock, range(60, 100))
    assert set(statuses) == {"processed"}
    assert _orders_after(engine, seq) == 0
    blocked = [e for e in engine.store.events("bar_applied") if e.payload.get("blocked_by")]
    assert blocked and "disconnected:socket closed" in blocked[0].payload["blocked_by"]  # type: ignore[operator]
    engine.set_connected(True, "back")
    run_bars(engine, clock, range(100, 130))
    assert _orders_after(engine, seq) > 0


def test_a_stale_series_and_an_old_bar_open_no_position(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    seq = engine.store.count()
    for index in range(60, 100):
        item = bar(index)
        clock.now = item.available_at + timedelta(minutes=3)  # delivered late
        engine.ingest(BTC, item)
    assert _orders_after(engine, seq) == 0
    applied = engine.store.events("bar_applied")[-1].payload
    assert "bar_too_old" in applied["blocked_by"]  # type: ignore[operator]
    clock.now = bar(100).available_at + timedelta(minutes=30)
    assert any(r.startswith("stale:") for r in engine.guard.reasons())


def test_a_series_that_never_produced_a_bar_blocks_the_account(tmp_path: Path) -> None:
    cfg = config(spec(BTC), spec(ETH))
    engine, clock = seeded(tmp_path / "a.sqlite3", cfg)
    seq = engine.store.count()
    run_bars(engine, clock, range(60, 100))
    assert _orders_after(engine, seq) == 0
    assert any(r.startswith("no_data:") for r in engine.guard.reasons())


def test_an_invalid_book_blocks_decisions_and_a_valid_one_lifts_it(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    engine.report_book(None, BTC, "crossed")
    seq = engine.store.count()
    run_bars(engine, clock, range(60, 100))
    assert _orders_after(engine, seq) == 0
    assert "book_invalid:synthetic|spot|BTC/USDT:crossed" in engine.guard.reasons()
    last = bar(99)
    good = BookState(
        venue="synthetic",
        market="spot",
        instrument="BTC/USDT",
        observed_at=last.end_at,
        available_at=last.end_at,
        source="synthetic-book",
        spread_rate=D("0.0001"),
        depth_notional=D(1_000_000),
    )
    engine.report_book(good, BTC)
    assert not [r for r in engine.guard.reasons() if r.startswith("book_invalid")]
    with pytest.raises(PaperError, match="another series"):
        engine.report_book(good, ETH)


def test_a_halt_blocks_decisions_and_resume_needs_a_reconciled_ledger(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    run_bars(engine, clock, range(60, 80))
    engine.halt("operator stop", clock.now)
    seq = engine.store.count()
    run_bars(engine, clock, range(80, 110))
    assert _orders_after(engine, seq) == 0
    assert engine.status()["halted"] == "operator stop"
    engine.close()
    reopened, clock = make_engine(tmp_path / "a.sqlite3")
    assert reopened.status()["halted"] == "operator stop"  # a halt survives a restart
    reopened.warm_up(BTC, [bar(i) for i in range(0, 110)])
    reopened.resume("reviewed", bar(109).available_at)
    assert reopened.status()["halted"] is None
    run_bars(reopened, clock, range(110, 140))
    assert _orders_after(reopened, seq) > 0


def test_a_tripped_breaker_stops_new_positions_and_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "a.sqlite3"
    engine, clock = seeded(path)
    run_bars(engine, clock, range(60, 70))
    engine.breaker = trip(engine.breaker, clock.now, "test:trip")
    engine._operator("trip", "test", clock.now)
    seq = engine.store.count()
    run_bars(engine, clock, range(70, 110))
    assert _orders_after(engine, seq) == 0
    outcomes = {e.payload["outcome"] for e in engine.store.events("risk") if e.seq > seq}
    assert outcomes and outcomes <= {"reject", "abstain"}
    engine.close()
    reopened, _ = make_engine(path)
    assert reopened.status()["breaker"] == "tripped"


def test_a_failed_reconciliation_halts_the_account(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    run_bars(engine, clock, range(60, 100))
    engine.ledger.cash += D(1)  # a corrupted balance
    run_bars(engine, clock, range(100, 106))
    assert engine.status()["halted"] == "reconcile_failed"
    with pytest.raises(PaperError, match="does not reconcile"):
        engine.resume("not while corrupted", clock.now)


def test_an_error_inside_a_unit_poisons_the_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    run_bars(engine, clock, range(60, 70))

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("simulator exploded")

    monkeypatch.setattr(engine.sim, "on_bar", boom)
    with pytest.raises(RuntimeError, match="exploded"):
        engine.ingest(BTC, bar(70))
    with pytest.raises(EngineFailed):
        engine.ingest(BTC, bar(71))
    reopened, _ = make_engine(tmp_path / "a.sqlite3")
    assert reopened._last_open[BTC] == bar(69).open_at  # the failed unit left nothing


# --- cancel, partial fills, funding, gaps accepted ---------------------------------------


def test_partial_fills_and_cancels_survive_a_restart(tmp_path: Path) -> None:
    cfg = config(model=config().model.model_copy(update={"max_participation": D("0.002")}))
    path = tmp_path / "a.sqlite3"
    engine, clock = seeded(path, cfg)
    statuses = Counter()
    for index in range(60, 110):
        clock.now = bar(index).available_at
        engine.ingest(BTC, bar(index))
        for order in engine.sim.live_orders():
            if order.parent_id is None and engine.sim.report(order.order_id).filled > 0:
                engine.cancel(order.order_id, clock.now)
    for report in engine.sim.reports():
        statuses[report.status] += 1
    assert statuses["partially_filled"] + statuses["canceled"] > 0
    assert Counter(e.kind for e in engine.store.events())["cancel_requested"] > 0
    expected = fingerprints(engine)
    engine.close()
    reopened, _ = make_engine(path, cfg)
    assert fingerprints(reopened) == expected
    assert reopened.reconcile()["ok"] is True
    with pytest.raises(PaperError, match="unknown order"):
        reopened.cancel("nope", clock.now)


def test_funding_settles_once_and_is_journaled(tmp_path: Path) -> None:
    key = MARGIN
    cfg = config(spec(key, "margin"))
    engine, clock = make_engine(tmp_path / "m.sqlite3", cfg)
    engine.seed(key, [bar(i) for i in SEED])
    for index in range(60, 100):
        item = bar(index)
        clock.now = item.available_at
        engine.ingest(key, item)
    event = FundingEvent(
        event_id="f1",
        venue="synthetic",
        market="usd-m",
        instrument="BTC/USDT",
        funding_time=clock.now,
        rate=D("0.0001"),
        mark_price=D(100),
        known_at=clock.now,
    )
    held = engine.ledger.quantity(key)
    applied = engine.apply_funding(event)
    assert applied is (held != 0)
    before = fingerprints(engine)
    engine.apply_funding(event)  # redelivery: nothing changes
    assert fingerprints(engine) == before
    stale = event.model_copy(update={"event_id": "f0", "funding_time": T0, "known_at": T0})
    assert engine.apply_funding(stale) is False
    assert engine.store.events("funding_rejected")
    assert engine.reconcile()["ok"] is True


def test_accepting_a_gap_is_explicit_and_counted(tmp_path: Path) -> None:
    engine, clock = seeded(tmp_path / "a.sqlite3")
    run_bars(engine, clock, range(60, 70))
    with pytest.raises(PaperError):
        engine.accept_gap(BTC, bar(60).open_at, "backwards", clock.now)
    engine.accept_gap(BTC, bar(74).open_at, "feed lost five minutes of bars", clock.now)
    assert engine.status()["unobserved_bars"] == 5
    clock.now = bar(75).available_at
    assert engine.ingest(BTC, bar(75)).status == "processed"


def test_a_series_that_lags_behind_the_account_clock_is_blocked_not_applied(
    tmp_path: Path,
) -> None:
    cfg = config(spec(BTC), spec(ETH))
    engine, clock = make_engine(tmp_path / "a.sqlite3", cfg)
    engine.seed(BTC, [bar(i) for i in SEED])
    engine.seed(ETH, [bar(i, 0.0, 50.0) for i in SEED])
    statuses = []
    for index in range(60, 80):
        item = bar(index)
        clock.now = item.available_at
        engine.ingest(BTC, item)
        statuses.append(engine.ingest(ETH, bar(index - 1, 0.0, 50.0)).status)  # one bar late
    assert statuses[0] == "duplicate"  # the seeded baseline
    assert statuses[1] == "cross_series_late" and "processed" not in statuses[1:]
    assert ETH in engine.status()["blocked_series"]
    assert engine.reconcile()["ok"] is True
    assert engine.store.events("bar_rejected")
    engine.close()
    reopened, _ = make_engine(tmp_path / "a.sqlite3", cfg)
    assert ETH in reopened.status()["blocked_series"]


def test_catch_up_applies_all_series_in_availability_order_without_deciding(
    tmp_path: Path,
) -> None:
    cfg = config(spec(BTC), spec(ETH))
    path = tmp_path / "a.sqlite3"
    engine, clock = make_engine(path, cfg)
    both = {BTC: (0.0, 100.0), ETH: (0.5, 50.0)}
    for key, (phase, base) in both.items():
        engine.seed(key, [bar(i, phase, base) for i in SEED])
    for index in range(60, 90):
        for key, (phase, base) in both.items():
            item = bar(index, phase, base)
            clock.now = item.available_at
            engine.ingest(key, item)
    engine.close()
    reopened, _ = make_engine(path, cfg)
    history = {k: [bar(i, p, b) for i in range(0, 120)] for k, (p, b) in both.items()}
    seq = reopened.store.count()
    assert reopened.catch_up(history) == 2 * 30
    assert _orders_after(reopened, seq) == 0
    assert reopened.status()["blocked_series"] == {}
    assert reopened.reconcile()["ok"] is True


# --- admission, configuration, boundaries ------------------------------------------------------


def test_a_registry_approved_account_needs_an_approved_model(tmp_path: Path) -> None:
    cfg = config(label="registry_approved")
    with pytest.raises(AdmissionError, match="registry"):
        PaperEngine(cfg, _store(tmp_path / "a.sqlite3"), [Dip()])


def test_configuration_refuses_inconsistent_guards_and_duplicate_instruments() -> None:
    with pytest.raises(ValueError, match="stale"):
        config(guard=GuardPolicy(stale_after=timedelta(minutes=5)))
    with pytest.raises(ValueError, match="older than one step"):
        config(guard=GuardPolicy(max_decision_age=timedelta(minutes=5)))
    with pytest.raises(ValueError, match="one spec"):
        config(spec(BTC), spec(BTC))
    with pytest.raises(ValueError):
        PaperConfig.model_validate(config().model_dump() | {"mode": "live"})


def test_engine_requires_a_strategy_and_known_series(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="strategy"):
        PaperEngine(config(), _store(tmp_path / "a.sqlite3"), [])
    engine, _ = make_engine(tmp_path / "b.sqlite3")
    with pytest.raises(PaperError, match="unknown series"):
        engine.seed("x|y|z", [bar(1)])
    engine.seed(BTC, [bar(i) for i in range(0, 30)])
    with pytest.raises(PaperError, match="last processed"):
        engine.seed(BTC, [bar(40)])


def test_warm_up_catches_up_without_deciding(tmp_path: Path) -> None:
    path = tmp_path / "a.sqlite3"
    engine, clock = seeded(path)
    run_bars(engine, clock, range(60, 80))
    engine.close()
    reopened, clock = make_engine(path)
    seq = reopened.store.count()
    processed = reopened.warm_up(BTC, [bar(i) for i in range(0, 110)])
    assert processed == 30
    assert _orders_after(reopened, seq) == 0  # catch-up bars never open positions
    assert reopened.reconcile()["ok"] is True


# --- no route to a venue ------------------------------------------------------------------------


PACKAGE = Path(paper_package.__file__).parent
FORBIDDEN_IMPORTS = ("httpx", "websockets", "requests", "aiohttp", "fastapi", "quantcore.api")


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_the_core_imports_no_network_client_and_no_market_data_adapter() -> None:
    for path in PACKAGE.glob("*.py"):
        if path.name == "live.py":
            continue  # the one module that may read public candles, checked below
        imports = _imports(path)
        for name in imports:
            assert not name.startswith(FORBIDDEN_IMPORTS), (path.name, name)
            assert not name.startswith("quantcore.market_data"), (path.name, name)


def test_no_module_of_the_package_can_reach_an_order_endpoint_or_hold_a_credential() -> None:
    words = re.compile(
        r"api[_-]?key|secret|signature|newOrder|/api/v3/order|fapi/v1/order|X-MBX|listenKey|"
        r"os\.environ|getenv|password",
        re.IGNORECASE,
    )
    for path in PACKAGE.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not words.search(text), path.name
    live = PACKAGE / "live.py"
    if live.exists():
        assert {n for n in _imports(live) if n.startswith("quantcore.")} <= {
            "quantcore.domain.ohlcv",
            "quantcore.market_data.binance",
            "quantcore.market_data.websocket",
            "quantcore.quantitative.indicator_types",
            "quantcore.paper.engine",
        }
        assert "httpx" not in _imports(live)  # public REST goes through the existing client


def test_the_paper_label_is_the_only_mode_and_the_default_risk_policy_needs_a_book() -> None:
    assert PaperConfig.model_fields["mode"].annotation.__args__ == ("paper",)  # type: ignore[union-attr]
    assert RiskPolicy().require_book is True  # without a book the default policy abstains
    assert json.loads(config().model_dump_json())["mode"] == "paper"
    assert timedelta(seconds=2) == DELAY and StrategyConfig().validity_bars == 3
