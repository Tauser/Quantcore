"""05.3 smoke: Performance Engine on the frozen real replay (research only).

Same dataset and scenario as the 05.2 smoke (reconstructed Binance Spot 5m, five symbols,
premise of 2 s; never confirmatory), now measured by ``quantcore.performance``. Three runs
under the *same* execution model:

* ``market_default``: market entries, the default risk policy (the 05.2 finding);
* ``market_aligned``: the same, with the policy costs set from the execution model;
* ``limit_aligned``: limit entries under the aligned policy.

Every run becomes an experiment (manifest, report, hash), reproduced from its inputs, and
the default and aligned runs are compared. The figures are simulated and measure nothing
about real performance or predictive value; no strategy is approved here.
"""

import argparse
import json
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import smoke_execution
from smoke_execution import (
    CASH,
    DELAY,
    END,
    FIVE,
    Scenario,
    _key,
)

from quantcore.backtest.dataset import read_dataset
from quantcore.backtest.replay import Replay, ReplayConfig, ReplayView, replay_cutoffs
from quantcore.execution.links import aligned_risk_policy, risk_cost_gap
from quantcore.execution.model import ExecutionModel
from quantcore.performance.contracts import BarExtreme, EquityPoint, PerformanceSpec
from quantcore.performance.experiment import (
    ExperimentInputs,
    ExperimentManifest,
    ExperimentReport,
    compare_reports,
    reproduces,
    run_experiment,
    undefined_metrics,
)
from quantcore.performance.trades import build_trades
from quantcore.risk.contracts import RiskPolicy
from quantcore.risk.decision import RiskDecision
from quantcore.risk.engine import RiskRequest
from quantcore.strategy.catalog import CATALOG

SIZED: dict[str, RiskDecision] = {}
DRIFT: dict[str, list[Decimal]] = {}
EXPECTED_PARTICIPATION = Decimal("0.001")
SPEC = PerformanceSpec(
    period=timedelta(hours=1),
    min_annualization_window=timedelta(days=30),
    min_returns=30,
    min_trades=30,
    resamples=1000,
    seed=20261208,
)


class Recorder:
    """Wrap a scenario step and keep what the experiment needs from each cutoff."""

    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.points: list[EquityPoint] = []
        self.marks: dict[str, list[Decimal]] = {}
        self.bars: dict[str, dict[datetime, BarExtreme]] = {}

    def __call__(self, view: ReplayView) -> None:
        scenario = self.scenario
        scenario(view)
        marks = scenario._marks(view)
        valuation = scenario.ledger.valuation(marks, view.as_of)
        self.points.append(
            EquityPoint(as_of=view.as_of, equity=valuation.equity, gross=valuation.gross)
        )
        for key, price in marks.items():
            self.marks.setdefault(key, []).append(price)
        for ref, key in scenario.refs.items():
            for bar in view.bars(ref, 13):
                self.bars.setdefault(key, {})[bar.open_at] = BarExtreme(
                    open_at=bar.open_at, end_at=bar.end_at, high=bar.high, low=bar.low
                )


def _spy_evaluate() -> None:
    """Keep each approved decision so the sized entry can be compared with the fill."""

    original = smoke_execution.evaluate

    def spy(request: RiskRequest) -> RiskDecision:
        result = original(request)
        if result.outcome in ("approve", "reduce"):
            prefix = (
                f"{request.intent.instrument}:{request.as_of.isoformat()}:{request.intent.strategy}"
            )
            SIZED[prefix] = result
        return result

    smoke_execution.evaluate = spy  # type: ignore[assignment]


def run(
    dataset: object, model: ExecutionModel, entry: str, policy: RiskPolicy, cutoffs: list[datetime]
) -> Recorder:
    scenario = Scenario(dataset, model, entry)
    scenario.policy = policy
    recorder = Recorder(scenario)
    replay = Replay(dataset, ReplayConfig(purpose="research"))  # type: ignore[arg-type]
    for cutoff in cutoffs:
        replay.advance_to(cutoff)
        recorder(replay.view())
    return recorder


def experiment(
    name: str, recorder: Recorder, model: ExecutionModel, policy: RiskPolicy, dataset_hash: str
) -> tuple[ExperimentManifest, ExperimentInputs]:
    scenario = recorder.scenario
    strategies = tuple(f"{c.definition.name}@{c.definition.version}" for c in CATALOG)
    universe = tuple(sorted(_key(ref.symbol) for ref in scenario.refs))
    manifest = ExperimentManifest(
        name=name,
        dataset_mode="reconstructed",
        dataset_manifest_hash=dataset_hash,
        strategy_versions=strategies,
        risk_policy_fingerprint=policy.fingerprint(),
        feature_version="standard_evidence/f3.1",
        execution_model_fingerprint=model.fingerprint(),
        parameters=(("entry", scenario.entry), ("replay_delay", "2s")),
        universe=universe,
        window_start=recorder.points[0].as_of,
        window_end=recorder.points[-1].as_of,
        initial_cash=CASH,
        regime_vocabulary=tuple(sorted(strategies)),
        regime_rule="label = the strategy that emitted the signal, known at the entry decision",
        spec=SPEC,
    )
    # the strategy name rides in the order id prefix "<symbol>:<cutoff>:<strategy>"
    labels: dict[str, str] = {}
    budgets: dict[str, Decimal] = {}
    drift: list[Decimal] = []
    opened = {
        f"{f.key}@{f.filled_at.isoformat()}": f
        for f in sorted(scenario.fills, key=lambda f: (f.filled_at, f.fill_id))
    }
    for trade in build_trades(scenario.fills).trades:
        entry = opened.get(f"{trade.key}@{trade.opened_at.isoformat()}")
        if entry is None:
            continue
        prefix = entry.order_id.rsplit(":", 1)[0]
        name = prefix.rsplit(":", 1)[-1]
        for strategy in strategies:
            if strategy.startswith(name):
                labels[trade.trade_id] = strategy
        planned = scenario.trades.get(prefix)
        if planned is not None:
            budgets[trade.trade_id] = planned["budget"]  # type: ignore[assignment]
        sized = SIZED.get(prefix)
        if sized is not None and sized.sizing is not None and trade.side == "long":
            drift.append((entry.reference_price - sized.sizing.entry) / sized.sizing.entry)
    DRIFT[manifest.name] = drift
    inputs = ExperimentInputs(
        points=tuple(recorder.points),
        fills=tuple(scenario.fills),
        marks={k: tuple(v) for k, v in recorder.marks.items()},
        bars={k: tuple(v[t] for t in sorted(v)) for k, v in recorder.bars.items()},
        regimes=labels,
        budgets=budgets,
    )
    return manifest, inputs


def _drift(values: list[Decimal]) -> dict[str, object]:
    """Fill reference over the entry the Risk Engine sized, for long entries."""

    if not values:
        return {"trades": 0}
    ordered = sorted(values)
    return {
        "trades": len(values),
        "mean": str(sum(values, Decimal(0)) / len(values)),
        "median": str(ordered[len(ordered) // 2]),
        "max": str(ordered[-1]),
        "min": str(ordered[0]),
    }


def digest(report: ExperimentReport) -> dict[str, object]:
    def table(metrics: tuple) -> dict[str, object]:  # type: ignore[type-arg]
        return {
            m.name: (str(m.value) if m.value is not None else f"undefined: {m.undefined_reason}")
            for m in metrics
        }

    return {
        "report_hash": report.report_hash,
        "manifest_id": report.manifest_id,
        "equity": table(report.equity),
        "trades": table(report.trades),
        "activity": table(report.activity),
        "risk_budget": table(report.risk_budget),
        "intervals": [i.model_dump(mode="json") for i in report.intervals],
        "benchmarks": {
            b.name: {
                "net_return": str(next(m.value for m in b.metrics if m.name == "net_return")),
                "comparison": table(b.comparison),
                "excess_interval": b.excess_interval.model_dump(mode="json"),
            }
            for b in report.benchmarks
        },
        "groups": [
            {
                "dimension": g.dimension,
                "group": g.group,
                "trades": g.trades,
                "metrics": table(g.metrics),
            }
            for g in report.groups
        ],
        "comparisons": report.comparisons,
        "decomposition_residual": str(report.decomposition_residual),
        "open_positions": list(report.open_positions),
        "undefined": list(undefined_metrics(report)),
        "caveats": list(report.caveats),
        "approval": report.approval,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, default=Path(".artifacts/phase5.1"))
    parser.add_argument(
        "--out", type=Path, default=Path(".artifacts/phase5.3/smoke-performance.json")
    )
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args()
    previous = json.loads((args.work / "smoke-replay.json").read_text(encoding="utf-8"))
    expected = previous["reconstructed"]["manifest_hash"]
    dataset = read_dataset(args.work / "dataset-reconstructed", expected_hash=expected)
    first = END - timedelta(days=args.days)
    cutoffs = list(replay_cutoffs(first + DELAY, END - FIVE + DELAY, timedelta(hours=1)))
    model = ExecutionModel()
    default = RiskPolicy(name="smoke-research-no-book", require_book=False)
    aligned = aligned_risk_policy(default, model, expected_participation=EXPECTED_PARTICIPATION)
    # Diagnostic only, never a candidate: with costs budgeted honestly every signal fails the
    # reward-to-risk floor, so the floor is relaxed here just to check the sizing against costs.
    diagnostic = RiskPolicy(
        **{
            **aligned.model_dump(),
            "name": "diagnostic-rr-0.5",
            "min_reward_to_risk": Decimal("0.5"),
        }
    )
    plan = (
        ("market_default", "market", default),
        ("market_aligned", "market", aligned),
        ("limit_aligned", "limit", aligned),
        ("market_aligned_diagnostic_rr_0_5", "market", diagnostic),
    )
    out: dict[str, object] = {
        "dataset_manifest": expected,
        "mode": "reconstructed (premise: 2 s delay), research only; simulated, not real",
        "cutoffs": len(cutoffs),
        "execution_model_fingerprint": model.fingerprint(),
        "risk_cost_gap_default": str(risk_cost_gap(default, model)),
        "risk_cost_gap_aligned_vs_max_participation": str(risk_cost_gap(aligned, model)),
        "expected_participation": str(EXPECTED_PARTICIPATION),
        "default_policy_costs": {
            "fee_rate": str(default.fee_rate),
            "slippage_rate": str(default.slippage_rate),
        },
        "aligned_policy_costs": {
            "fee_rate": str(aligned.fee_rate),
            "slippage_rate": str(aligned.slippage_rate),
        },
    }
    _spy_evaluate()
    reports: dict[str, ExperimentReport] = {}
    runs: dict[str, object] = {}
    ok = True
    for name, entry, policy in plan:
        recorder = run(dataset, model, entry, policy, cutoffs)
        manifest, inputs = experiment(name, recorder, model, policy, expected)
        report = run_experiment(manifest, inputs, model)
        again = run_experiment(manifest, inputs, model)
        repro = reproduces(report, inputs, model) and again.report_hash == report.report_hash
        summary = recorder.scenario.summary()
        ok = ok and repro and bool(summary["reconciled"])
        ok = ok and abs(report.decomposition_residual) < Decimal("1e-30")
        runs[name] = {
            "reproduced": repro,
            "execution_summary": {
                k: summary[k]
                for k in (
                    "signals",
                    "risk",
                    "fills",
                    "closed_trades",
                    "trades_above_budget_by_gap_and_costs",
                    "worst_loss_over_budget",
                    "reconciled",
                    "fees",
                    "slippage_cost_vs_reference",
                    "realized",
                    "final_equity",
                )
            },
            "report": digest(report),
            "entry_drift_long": _drift(DRIFT[name]),
        }
        reports[name] = report
        print(f"{name}: hash {report.report_hash[:12]} reproduced={repro}", file=sys.stderr)
    out["runs"] = runs
    comparison = compare_reports(reports["market_default"], reports["market_aligned"])
    out["market_default_vs_aligned"] = comparison.model_dump(mode="json")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
