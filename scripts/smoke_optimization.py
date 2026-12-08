"""F6 smoke: the search and validation harness on the frozen real replay (research only).

The dataset is the reconstructed Binance Spot 5m BTC/USDT history of the 05.1 smoke (premise
of 2 s, never confirmatory). The evaluator is a *toy* dual-SMA long/flat rule with a flat cost
per switch: it is not a QuantCore strategy and says nothing about any edge. It exists to
exercise the harness on real, noisy prices and to show how it behaves: grid and random search
at one budget, walk-forward, the single-touch holdout, robustness and the verdict, a
repetition for determinism, and the time and memory of the run. Nothing is approved here.
"""

import argparse
import json
import time
import tracemalloc
from bisect import bisect_left
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from quantcore.backtest.dataset import read_dataset
from quantcore.optimization.compare import compare_methods
from quantcore.optimization.contracts import (
    Budget,
    EvaluationContext,
    Gate,
    Objective,
    ObjectiveSpec,
    Scenario,
    SearchProtocol,
    TrialOutcome,
)
from quantcore.optimization.search import run_search
from quantcore.optimization.space import OrderConstraint, ParameterSpace, int_range
from quantcore.validation.decision import decide
from quantcore.validation.protocol import ApprovalCriteria, ValidationProtocol, freeze_validation
from quantcore.validation.walk_forward import (
    HoldoutLedger,
    evaluate_holdout,
    freeze_selection,
    run_walk_forward,
)

COST = Decimal("0.0010")  # 10 bps per switch (fee plus slippage), flat, declared


class Toy:
    def __init__(self, opens: list[datetime], closes: list[Decimal]) -> None:
        self.opens, self.closes = opens, closes
        self.prefix = [Decimal(0)]
        for value in closes:
            self.prefix.append(self.prefix[-1] + value)

    def sma(self, i: int, n: int) -> Decimal | None:
        return None if i + 1 < n else (self.prefix[i + 1] - self.prefix[i + 1 - n]) / n

    def __call__(self, ctx: EvaluationContext) -> TrialOutcome:
        point = dict(ctx.point)
        fast, slow = int(point["fast"]), int(point["slow"])
        lo = bisect_left(self.opens, ctx.window_start)
        hi = bisect_left(self.opens, ctx.window_end)
        cost = COST * ctx.scenario.cost_multiplier
        equity, peak, drawdown, position, trades = Decimal(1), Decimal(1), Decimal(0), 0, 0
        curve = [equity]
        for i in range(lo + slow, hi):
            if position:
                equity *= self.closes[i] / self.closes[i - 1]
            f, s = self.sma(i, fast), self.sma(i, slow)
            target = 1 if f is not None and s is not None and f > s else 0
            if target != position:
                equity *= 1 - cost
                trades += target  # a round trip is counted when it opens
                position = target
            peak = max(peak, equity)
            drawdown = max(drawdown, 1 - equity / peak)
            curve.append(equity)
        blocks = 4
        edges = [round(k * (len(curve) - 1) / blocks) for k in range(blocks + 1)]
        wins = sum(1 for a, b in zip(edges, edges[1:], strict=False) if curve[b] >= curve[a])
        return TrialOutcome(
            metrics=(
                ("net_return", equity - 1),
                ("max_drawdown", drawdown),
                ("stability", Decimal(wins) / blocks),
                ("closed_trades", Decimal(trades)),
            ),
            window_start=ctx.window_start,
            window_end=ctx.window_end,
            scenario=ctx.scenario.name,
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, default=Path(".artifacts/phase5.1"))
    parser.add_argument(
        "--out", type=Path, default=Path(".artifacts/phase6/smoke-optimization.json")
    )
    parser.add_argument("--trials", type=int, default=12)
    args = parser.parse_args()
    previous = json.loads((args.work / "smoke-replay.json").read_text(encoding="utf-8"))
    expected = previous["reconstructed"]["manifest_hash"]
    dataset = read_dataset(args.work / "dataset-reconstructed", expected_hash=expected)
    bars: dict[datetime, tuple[int, Decimal]] = {}
    for record in dataset.records:
        if record.kind == "bar" and record.bar and record.series.symbol.startswith("BTC"):
            known = bars.get(record.open_time)
            if known is None or record.revision >= known[0]:
                bars[record.open_time] = (record.revision, record.bar.close)
    opens = sorted(bars)
    toy = Toy(opens, [bars[t][1] for t in opens])
    first, last = opens[0], opens[-1] + timedelta(minutes=5)
    dev_end = datetime(2026, 11, 20, tzinfo=UTC)
    holdout_start = dev_end + timedelta(days=2)
    objectives = ObjectiveSpec(
        objectives=(
            Objective(metric="net_return", family="net_return", direction="maximize"),
            Objective(metric="max_drawdown", family="drawdown", direction="minimize"),
            Objective(metric="stability", family="stability", direction="maximize"),
        ),
        gates=(Gate(metric="max_drawdown", op="le", threshold=Decimal("0.2")),),
        sample_metric="closed_trades",
        min_sample=5,
    )
    search = SearchProtocol(
        name="toy-sma-real-btc",
        evaluator_id="toy-dual-sma@1",
        dataset_manifest_hash=expected,
        dataset_mode="reconstructed",
        space=ParameterSpace(
            parameters=(int_range("fast", 6, 48, 6), int_range("slow", 72, 576, 72)),
            constraints=(OrderConstraint(smaller="fast", larger="slow"),),
        ),
        objectives=objectives,
        budget=Budget(max_trials=args.trials),
        window_start=first,
        development_end=dev_end,
        embargo=timedelta(days=1),
        holdout_start=holdout_start,
        holdout_end=last,
        seed=20261208,
    )
    report: dict[str, object] = {
        "dataset_manifest": expected,
        "mode": "reconstructed (premise: 2 s delay), research only, toy evaluator",
        "bars": len(opens),
        "window": [first.isoformat(), last.isoformat()],
        "space_points": sum(1 for _ in search.space.grid()),
        "budget_trials": args.trials,
    }
    began = time.perf_counter()
    comparison = compare_methods(search, toy, seeds=[1, 2, 3, 4, 5])
    report["method_comparison"] = json.loads(comparison.model_dump_json())
    report["method_comparison_seconds"] = time.perf_counter() - began

    protocol = ValidationProtocol(
        name="toy-walk-forward",
        search=search.model_copy(update={"budget": Budget(max_trials=200)}),
        method="grid",
        mode="rolling",
        train_length=timedelta(days=20),
        validation_length=timedelta(days=5),
        step=timedelta(days=5),
        label_horizon=timedelta(days=1),
        universe=("BTC/USDT",),
        universe_hash="0" * 64,
        benchmarks=("buy_and_hold", "cash"),
        stress=(Scenario(name="costly2x", cost_multiplier=Decimal(2)),),
        criteria=ApprovalCriteria(min_folds=4, min_oos_trades=20, min_holdout_trades=5),
        resamples=5000,
        seed=20261208,
    )
    frozen_at = datetime(2026, 12, 8, 12, tzinfo=UTC)
    frozen = freeze_validation(protocol, frozen_at)
    tracemalloc.start()
    began = time.perf_counter()
    wf = run_walk_forward(frozen, toy)
    final = run_search(frozen.protocol.search, "grid", toy)
    selection = freeze_selection(frozen, final, wf, frozen_at + timedelta(minutes=1))
    ledger = HoldoutLedger()
    holdout = (
        evaluate_holdout(frozen, selection, toy, ledger, frozen_at + timedelta(minutes=2))
        if selection.point is not None
        else None
    )
    verdict = decide(frozen, wf, final, selection, holdout, ledger)
    report["walk_forward_seconds"] = time.perf_counter() - began
    report["peak_traced_memory_mb"] = tracemalloc.get_traced_memory()[1] / 1e6
    tracemalloc.stop()
    again = run_walk_forward(frozen, toy)
    report["walk_forward_reproduces"] = again.result_hash == wf.result_hash
    report["folds"] = len(wf.folds)
    report["folds_with_selection"] = sum(1 for f in wf.folds if f.selected_point is not None)
    report["selected_point"] = selection.point
    report["verdict"] = verdict.verdict
    report["checks"] = [
        {"name": c.name, "status": c.status, "value": str(c.value), "note": c.note}
        for c in verdict.checks
    ]
    report["caveats"] = list(verdict.caveats)
    report["ledger_phases"] = [e.phase for e in ledger.entries]
    report["holdout_net_return"] = (
        str(holdout.base.outcome.as_dict()["net_return"])
        if holdout and holdout.base.outcome
        else None
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("verdict", "folds", "folds_with_selection")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
