"""05.2 smoke: Strategy -> Risk -> execution simulator -> ledger on the frozen real replay.

Research and simulation only. The dataset is the *reconstructed* Binance Spot 5m
dataset frozen by the 05.1 smoke (premise: each candle knowable 2 s after its close);
it is never confirmatory. No order exists: orders are hypotheses filled by the model of
``quantcore.execution`` against candles that were already known, and no figure here
measures performance or predictive value.

The Risk Engine reads the ledger's own portfolio, so cash, positions and the
high-water mark are those the simulated fills produced. Entry is a limit at the Risk
Engine's reference (queue unknown, price must trade through) or a market order, with a
protective stop and a target as reduce-only children (one cancels the other). One open
position or entry per instrument at a time.

Checks: every ledger reconciles, two runs give the same fingerprint, a trade never
loses more than the risk budget except by the declared gap and costs (counted), no
order is filled before its activation, and the intrabar sensitivity (adverse vs
favorable) is reported as the stated uncertainty of the candle.
"""

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

from quantcore.backtest.consumers import StrategyStep
from quantcore.backtest.dataset import SeriesRef, read_dataset
from quantcore.backtest.replay import Replay, ReplayConfig, ReplayView, replay_cutoffs
from quantcore.execution.ledger import Ledger
from quantcore.execution.links import BarFeed, bracket_from_decision, run_sensitivity
from quantcore.execution.model import CONTEXT, ExecutionModel
from quantcore.execution.orders import Fill
from quantcore.execution.simulator import ExecutionSimulator
from quantcore.quantitative.contracts import SeriesId
from quantcore.risk.breaker import BreakerState, initial
from quantcore.risk.contracts import (
    InstrumentSpec,
    Mark,
    MarketSnapshot,
    RiskPolicy,
    Volatility,
    series_key,
)
from quantcore.risk.engine import RiskRequest, evaluate
from quantcore.strategy.catalog import CATALOG, standard_evidence

SYMBOLS = ("BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT")
END = datetime(2026, 12, 5, tzinfo=UTC)
FIVE = timedelta(minutes=5)
DELAY = timedelta(seconds=2)
WINDOW = 200
VOL_RETURNS = 48
CASH = Decimal(10000)


def _key(symbol: str) -> str:
    return series_key("binance", "spot", symbol)


def _spec(symbol: str) -> InstrumentSpec:
    return InstrumentSpec(
        venue="binance",
        market="spot",
        instrument=symbol,
        settlement="asset",
        tick_size=Decimal("0.0001"),
        lot_size=Decimal("0.0001"),
        min_quantity=Decimal("0.0001"),
        min_notional=Decimal(5),
        source="declared-simulation-premise",
    )


def _identity(symbol: str) -> SeriesId:
    return SeriesId(
        venue="binance",
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset="final-ohlcv-5m",
        version="1",
        unit=symbol.split("/")[1],
    )


class Scenario:
    """One end-to-end run; state lives here so a run is a pure function of its inputs."""

    def __init__(self, dataset: object, model: ExecutionModel, entry: str) -> None:
        self.dataset = dataset
        self.model = model
        self.entry = entry
        specs = tuple(_spec(s) for s in SYMBOLS)
        self.ledger = Ledger(CASH, "USDT", specs, model)
        self.sim = ExecutionSimulator(model, specs, self.ledger)
        self.policy = RiskPolicy(name="smoke-research-no-book", require_book=False)
        self.breaker: BreakerState = initial(END - timedelta(days=30))
        self.refs = {
            ref: _key(ref.symbol)
            for ref in dataset.manifest.spec.universe  # type: ignore[attr-defined]
        }
        self.by_symbol = {ref.symbol: ref for ref in self.refs}
        self.feed = BarFeed(self.refs, window=60)
        self.step = StrategyStep(
            [cls() for cls in CATALOG],
            {ref: _identity(ref.symbol) for ref in self.refs},
            window=WINDOW,
            evidence=standard_evidence,
        )
        self.risk: Counter[str] = Counter()
        self.reasons: Counter[str] = Counter()
        self.signals = self.submitted = 0
        self.fills: list[Fill] = []
        self.trades: dict[str, dict[str, object]] = {}
        self.equity: list[tuple[datetime, Decimal]] = []

    def _marks(self, view: ReplayView) -> dict[str, Decimal]:
        return {
            _key(ref.symbol): bars[-1].close for ref in self.refs if (bars := view.bars(ref, 1))
        }

    def _volatility(self, view: ReplayView, symbol: str, horizon: timedelta) -> Volatility | None:
        bars = view.bars(self.by_symbol[symbol], VOL_RETURNS + 1)
        if len(bars) < VOL_RETURNS + 1:
            return None
        with localcontext(CONTEXT):
            returns = [b.close / a.close - 1 for a, b in zip(bars, bars[1:], strict=False)]
            value = statistics.stdev(returns) * Decimal(horizon // FIVE).sqrt()
        return Volatility(
            venue="binance",
            market="spot",
            instrument=symbol,
            observed_at=bars[-1].end_at,
            available_at=bars[-1].available_at,
            source="smoke:stdev-5m-returns",
            value=value,
            horizon=horizon,
            method=f"sample-stdev-{VOL_RETURNS}x5m-sqrt-scaled",
        )

    def _busy(self, key: str) -> bool:
        return self.ledger.quantity(key) != 0 or any(
            f"{o.venue}|{o.market}|{o.instrument}" == key and o.parent_id is None
            for o in self.sim.live_orders()
        )

    def __call__(self, view: ReplayView) -> Sequence[Fill]:
        fills = self.feed.pump(view, self.sim)
        self.fills.extend(fills)
        marks = self._marks(view)
        self.equity.append((view.as_of, self.ledger.observe(marks, view.as_of).equity))
        for decision in self.step.decisions(view):
            if decision.status != "signal":
                continue
            self.signals += 1
            key = _key(decision.instrument)
            if self._busy(key):
                self.risk["skipped:position_or_entry_open"] += 1
                continue
            volatility = self._volatility(view, decision.instrument, decision.horizon)
            if volatility is None:
                continue
            held = {p.key for p in self.ledger.portfolio(marks, view.as_of).positions}
            keys = sorted({key, *held})
            market = MarketSnapshot(
                as_of=view.as_of,
                specs=tuple(self.ledger.spec(k) for k in keys),
                marks=tuple(
                    Mark(
                        venue="binance",
                        market="spot",
                        instrument=k.split("|")[2],
                        observed_at=view.bars(self.refs_by_key(k), 1)[-1].end_at,
                        available_at=view.bars(self.refs_by_key(k), 1)[-1].available_at,
                        source="replay-5m-close",
                        price=marks[k],
                    )
                    for k in keys
                ),
                volatilities=(volatility,),
            )
            result = evaluate(
                RiskRequest(
                    as_of=view.as_of,
                    policy=self.policy,
                    portfolio=self.ledger.portfolio(marks, view.as_of),
                    market=market,
                    breaker=self.breaker,
                    intent=decision,
                )
            )
            self.breaker = result.breaker_after
            self.risk[result.outcome] += 1
            for code in result.reason_codes:
                self.reasons[code] += 1
            if result.outcome not in ("approve", "reduce"):
                continue
            prefix = f"{decision.instrument}:{view.as_of.isoformat()}:{decision.strategy}"
            self.sim.register_approval(result)
            entry, stop, target = bracket_from_decision(
                result,
                decision,
                prefix=prefix,
                submitted_at=view.as_of,
                entry="limit" if self.entry == "limit" else "market",
            )
            for order in (entry, stop, target):
                self.sim.submit(order)
            self.submitted += 1
            assert result.sizing is not None
            self.trades[prefix] = {"budget": result.sizing.risk_budget, "long": entry.side == "buy"}
        return tuple(fills)

    def refs_by_key(self, key: str) -> SeriesRef:
        return self.by_symbol[key.split("|")[2]]

    def summary(self) -> dict[str, object]:
        reports = self.sim.reports()
        statuses: Counter[str] = Counter()
        exits: Counter[str] = Counter()
        for report in reports:
            role = report.order.order_id.rsplit(":", 1)[-1]
            statuses[f"{role}:{report.status}"] += 1
            if report.status in ("filled", "partially_filled") and role in ("stop", "target"):
                exits[role] += 1
        by_trade: dict[str, list[Fill]] = {}
        for fill in self.fills:
            by_trade.setdefault(fill.order_id.rsplit(":", 1)[0], []).append(fill)
        over_budget = closed = 0
        worst = Decimal(0)
        with localcontext(CONTEXT):
            for prefix, items in by_trade.items():
                position = sum((f.signed_quantity for f in items), Decimal(0))
                if position != 0 or prefix not in self.trades:
                    continue
                closed += 1
                pnl = sum((-f.signed_quantity * f.price - f.fee for f in items), Decimal(0))
                budget = self.trades[prefix]["budget"]
                assert isinstance(budget, Decimal)
                if -pnl > budget:
                    over_budget += 1
                worst = max(worst, -pnl / budget)
        peak = self.equity[0][1]
        drawdown = Decimal(0)
        for _, equity in self.equity:
            peak = max(peak, equity)
            drawdown = max(drawdown, 1 - equity / peak)
        reconciliation = self.ledger.reconcile()
        slippage = sum((f.slippage_cost for f in self.fills), Decimal(0))
        return {
            "signals": self.signals,
            "risk": dict(sorted(self.risk.items())),
            "risk_reasons": dict(sorted(self.reasons.items())),
            "orders": dict(sorted(statuses.items())),
            "exits": dict(exits),
            "fills": len(self.fills),
            "partial_fills": sum(r.status == "partially_filled" for r in reports),
            "queue_blocked_bars": sum(r.queue_blocked_bars for r in reports),
            "fees": str(self.ledger.fees),
            "slippage_cost_vs_reference": str(slippage),
            "closed_trades": closed,
            "trades_above_budget_by_gap_and_costs": over_budget,
            "worst_loss_over_budget": str(worst),
            "realized": str(self.ledger.realized),
            "final_cash": str(self.ledger.cash),
            "open_positions": list(self.ledger.keys()),
            "final_equity": str(self.equity[-1][1]),
            "drawdown_of_equity_curve": str(drawdown),
            "reconciled": reconciliation.ok,
            "reconciliation_issues": list(reconciliation.issues),
            "ledger_entries": reconciliation.entries,
            "ledger_fingerprint": reconciliation.ledger_fingerprint,
            "simulator_fingerprint": self.sim.fingerprint(),
            "fill_before_activation": sum(f.bar_open_at < self._activation(f) for f in self.fills),
        }

    def _activation(self, fill: Fill) -> datetime:
        report = self.sim.report(fill.order_id)
        order = report.order
        if order.parent_id is None:
            return order.submitted_at + self.model.latency
        return order.submitted_at


def run(dataset: object, model: ExecutionModel, entry: str, cutoffs: list[datetime]) -> Scenario:
    scenario = Scenario(dataset, model, entry)
    replay = Replay(dataset, ReplayConfig(purpose="research"))  # type: ignore[arg-type]
    for cutoff in cutoffs:
        replay.advance_to(cutoff)
        scenario(replay.view())
    return scenario


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, default=Path(".artifacts/phase5.1"))
    parser.add_argument(
        "--out", type=Path, default=Path(".artifacts/phase5.2/smoke-execution.json")
    )
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args()
    previous = json.loads((args.work / "smoke-replay.json").read_text(encoding="utf-8"))
    expected = previous["reconstructed"]["manifest_hash"]
    dataset = read_dataset(args.work / "dataset-reconstructed", expected_hash=expected)
    first = END - timedelta(days=args.days)
    cutoffs = list(replay_cutoffs(first + DELAY, END - FIVE + DELAY, timedelta(hours=1)))
    adverse, favorable = ExecutionModel(), ExecutionModel(intrabar="favorable")
    report: dict[str, object] = {
        "dataset_manifest": expected,
        "mode": "reconstructed (premise: 2 s delay), research only",
        "cutoffs": len(cutoffs),
        "first_cutoff": cutoffs[0].isoformat(),
        "last_cutoff": cutoffs[-1].isoformat(),
        "model": adverse.model_dump(mode="json"),
        "model_fingerprint": adverse.fingerprint(),
        "cash": str(CASH),
    }
    runs: dict[str, Scenario] = {}
    timings: dict[str, float] = {}
    for name, model, entry in (
        ("limit_adverse", adverse, "limit"),
        ("market_adverse", adverse, "market"),
        ("market_favorable", favorable, "market"),
        ("limit_adverse_repeat", adverse, "limit"),
    ):
        started = time.perf_counter()
        runs[name] = run(dataset, model, entry, cutoffs)
        timings[name] = round(time.perf_counter() - started, 1)
        print(f"{name}: {timings[name]}s", file=sys.stderr, flush=True)
    summaries = {name: scenario.summary() for name, scenario in runs.items()}
    report["scenarios"] = {k: v for k, v in summaries.items() if not k.endswith("_repeat")}
    report["seconds"] = timings
    report["repeat_equal"] = (
        summaries["limit_adverse"]["simulator_fingerprint"]
        == summaries["limit_adverse_repeat"]["simulator_fingerprint"]
    )
    sensitivity = run_sensitivity(
        {"adverse": adverse, "favorable": favorable},
        lambda model: Decimal(
            str(
                summaries["market_adverse" if model.conservative else "market_favorable"][
                    "final_equity"
                ]
            )
        ),
    )
    report["intrabar_sensitivity_market_entry"] = sensitivity.model_dump(mode="json")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    ok = report["repeat_equal"] and all(s["reconciled"] for s in summaries.values())
    ok = ok and all(s["fill_before_activation"] == 0 for s in summaries.values())
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
