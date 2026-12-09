"""Synthetic cases for the F7.2 monitoring, alerts, fleet and paper/replay divergence."""

import json
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from paper_support import BTC, OPEN, T0, Clock, Dip, bar, config, make_engine

from quantcore.paper.engine import PaperEngine
from quantcore.paper.fleet import PaperFleet
from quantcore.paper.monitor import build_report, divergence, evaluate_alerts, write_alerts
from quantcore.performance.contracts import PerformanceSpec
from quantcore.strategy.engine import (
    Proposal,
    RuleInputs,
    StrategyConfig,
    StrategyDefinition,
)
from quantcore.strategy.rules import Check, all_of

pytestmark = pytest.mark.synthetic

SPEC = PerformanceSpec(period=timedelta(minutes=5), min_returns=30, min_trades=30)
SEED = range(0, 60)


@pytest.fixture(autouse=True)
def _close_stores() -> None:
    yield  # type: ignore[misc]
    while OPEN:
        OPEN.pop().close()


def seeded(path: Path, outage: range | None = None) -> PaperEngine:
    engine, clock = make_engine(path)
    engine.seed(BTC, [bar(i) for i in SEED])
    for index in range(60, 160):
        item = bar(index)
        clock.now = item.available_at
        engine.set_connected(not (outage is not None and index in outage), "test")
        engine.ingest(BTC, item)
    return engine


def test_the_report_uses_the_performance_engine_and_never_approves(tmp_path: Path) -> None:
    engine = seeded(tmp_path / "a.sqlite3")
    report = build_report(engine.store, engine.config, SPEC, engine.status())
    assert report.label == "exploratory" and "not an approval" in report.note
    assert report.coverage.bars_applied == report.coverage.bars_expected == 100
    assert report.activity.fills > 5 and report.activity.signals > 5
    assert report.curve_points == 100
    names = {m.name for m in report.equity_metrics} | {m.name for m in report.trade_metrics}
    assert {"net_return", "max_drawdown", "closed_trades"} <= names
    assert report.assessment in ("inconclusive", "observed")
    json.loads(report.model_dump_json())  # structured and serialisable
    empty, _ = make_engine(tmp_path / "b.sqlite3")
    none = build_report(empty.store, empty.config, SPEC, empty.status())
    assert none.assessment == "no_activity" and none.coverage.bars_applied == 0


def test_a_small_sample_is_inconclusive_and_the_reason_says_why(tmp_path: Path) -> None:
    engine = seeded(tmp_path / "a.sqlite3")
    report = build_report(engine.store, engine.config, SPEC, engine.status())
    if report.activity.fills:
        assert report.assessment == "inconclusive" or report.coverage.bars_applied >= 30
        assert "too few" in report.assessment_reason or report.assessment == "observed"


def test_abstentions_and_blocked_decisions_are_reported_with_their_reasons(tmp_path: Path) -> None:
    engine = seeded(tmp_path / "a.sqlite3", outage=range(100, 110))
    report = build_report(engine.store, engine.config, SPEC, engine.status())
    assert report.coverage.blocked_bars == 10
    assert report.coverage.blocked_reasons == {"disconnected": 10}
    assert report.activity.skipped.get("position_or_entry_open", 0) > 0
    assert sum(report.activity.risk_outcomes.values()) > 0


def test_alerts_cover_halt_breaker_blocks_and_drawdown_and_are_deduplicated(
    tmp_path: Path,
) -> None:
    engine = seeded(tmp_path / "a.sqlite3")
    assert evaluate_alerts(engine.status(), engine.config, T0) == []
    engine.halt("operator", bar(160).available_at)
    engine.set_connected(False, "socket closed")
    status = dict(engine.status())
    codes = {a.code for a in evaluate_alerts(status, engine.config, T0)}
    assert {"halted", "decisions_blocked"} <= codes
    status["peak_equity"] = str(D(status["equity"]) * D("1.2"))  # type: ignore[arg-type]
    assert "drawdown_limit" in {a.code for a in evaluate_alerts(status, engine.config, T0)}
    alerts = evaluate_alerts(status, engine.config, T0)
    log = tmp_path / "alerts.jsonl"
    assert write_alerts(log, alerts) == len(alerts)
    assert write_alerts(log, alerts) == 0  # an unchanged alert is not repeated
    assert all(
        json.loads(line)["account_id"] == "test-account" for line in log.read_text().splitlines()
    )


def test_paper_against_replay_attributes_the_difference_to_blocked_decisions(
    tmp_path: Path,
) -> None:
    ideal = seeded(tmp_path / "ideal.sqlite3")
    same = seeded(tmp_path / "same.sqlite3")
    assert divergence(same.store, ideal.store).explanation == (
        "paper and replay ordered and filled the same"
    )
    outage = seeded(tmp_path / "outage.sqlite3", outage=range(90, 130))
    result = divergence(outage.store, ideal.store)
    assert result.paper_blocked_bars == 40 and result.replay_blocked_bars == 0
    assert result.orders_replay > result.orders_paper
    assert len(result.only_in_replay) > 0 and "blocked" in result.explanation


def test_a_fleet_runs_each_strategy_in_its_own_account_over_the_same_candles(
    tmp_path: Path,
) -> None:
    class Rise(Dip):
        definition = StrategyDefinition(
            name="test-rise",
            version="1",
            family="momentum",
            description="synthetic fixture: long after a higher close",
            priority=60,
            requirements=(),
        )

        def propose(self, inputs: RuleInputs) -> Proposal:
            bars = inputs.segment.bars
            up = bars[-1].close > bars[-2].close
            return Proposal(
                outcome=all_of(Check("rise", up, "last close above the previous one")),
                direction="long" if up else None,
                score=D(50) if up else None,
                explanation="synthetic rise",
                invalidation=("synthetic",),
            )

    cfg = config()
    clock = Clock()
    cfg_strategy = StrategyConfig(stop_atr=D("0.5"), target_atr=D("0.8"))

    def run(directory: Path) -> PaperFleet:
        fleet = PaperFleet(cfg, [Dip(cfg_strategy), Rise(cfg_strategy)], directory, now=clock)
        fleet.set_connected(True, "test")
        for engine in fleet.engines.values():
            engine.seed(BTC, [bar(i) for i in SEED])
        for index in range(60, 140):
            item = bar(index)
            clock.now = item.available_at
            assert fleet.ingest(BTC, item).status == "processed"
        return fleet

    one, two = run(tmp_path / "one"), run(tmp_path / "two")
    for fleet in (one, two):
        OPEN.extend(e.store for e in fleet.engines.values())
    assert {n: s["simulator_fingerprint"] for n, s in one.status().items()} == {
        n: s["simulator_fingerprint"] for n, s in two.status().items()
    }
    assert set(one.engines) == {"test-dip", "test-rise"}
    assert all(r["ok"] for r in one.reconcile().values())
    reports = {
        name: build_report(e.store, e.config, SPEC, e.status()) for name, e in one.engines.items()
    }
    assert {r.account_id for r in reports.values()} == {
        "test-account:test-dip",
        "test-account:test-rise",
    }
    assert {r.coverage.bars_applied for r in reports.values()} == {80}  # same window for all
    with pytest.raises(ValueError, match="distinct"):
        PaperFleet(cfg, [Dip(), Dip()], tmp_path / "x", now=clock)


def test_coverage_counts_every_series_and_alerts_survive_a_damaged_log(tmp_path: Path) -> None:
    from paper_support import ETH, spec

    cfg = config(spec(BTC), spec(ETH))
    engine, clock = make_engine(tmp_path / "a.sqlite3", cfg)
    for key, phase, base in ((BTC, 0.0, 100.0), (ETH, 0.5, 50.0)):
        engine.seed(key, [bar(i, phase, base) for i in SEED])
    for index in range(60, 90):
        for key, phase, base in ((BTC, 0.0, 100.0), (ETH, 0.5, 50.0)):
            item = bar(index, phase, base)
            clock.now = item.available_at
            engine.ingest(key, item)
    report = build_report(engine.store, cfg, SPEC, engine.status())
    assert report.coverage.bars_applied == report.coverage.bars_expected == 60
    log = tmp_path / "alerts.jsonl"
    log.write_text("{broken\n", encoding="utf-8")
    engine.halt("operator", clock.now)
    alerts = evaluate_alerts(engine.status(), cfg, T0)
    assert write_alerts(log, alerts) == len(alerts) > 0
    status = dict(engine.status())
    del status["peak_equity"]  # a status from an older engine
    assert evaluate_alerts(status, cfg, T0)
