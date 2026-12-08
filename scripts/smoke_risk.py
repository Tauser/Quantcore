"""F4.3 smoke: Risk Engine over strategy intents on frozen real Binance Spot 5m.

Research and simulation only: Spot candles stay blocked for confirmatory use (gate
1.6), no order exists, and the hypothetical book below only exercises the limits and
the breaker. Intents come from the F4.2 registry and composition (abstain policy)
without the Market Fusion, which blocks every signal on this data (F4.2 smoke).

Inputs the engine reads, all computed from candles visible at the cutoff:
- mark: last visible 5m close;
- volatility: sample stdev of the last 48 simple 5m returns scaled by sqrt(horizon/5m);
- correlation: Pearson of the last 200 5m returns between the intent and each held
  instrument;
- book: none (no simultaneous book on this data), so the default policy abstains.

Instrument tick, lot and minimum notional are declared premises, not fetched. Open
hypothetical positions are marked at the visible close and closed at the first cutoff
after the intent's validity at the visible close net of the policy's per-side costs.
This is not an execution simulation (F5) and no figure here measures performance.
"""

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from smoke_strategies_f42 import _FIVE, _WINDOW, SYMBOLS, _registry, _Symbol  # noqa: E402

from quantcore.risk.breaker import BreakerState, initial  # noqa: E402
from quantcore.risk.contracts import (  # noqa: E402
    CorrelationReading,
    InstrumentSpec,
    Mark,
    MarketSnapshot,
    Portfolio,
    Position,
    RiskPolicy,
    Volatility,
    series_key,
)
from quantcore.risk.decision import RiskDecision  # noqa: E402
from quantcore.risk.engine import RiskRequest, evaluate  # noqa: E402
from quantcore.strategy.composition import compose, composition_spec  # noqa: E402
from quantcore.strategy.contracts import CONTEXT  # noqa: E402
from quantcore.strategy.engine import PeerSeries, StrategyContext  # noqa: E402

_DELAY = timedelta(seconds=2)
_VOL_RETURNS = 48
_CORR_RETURNS = 200
# Declared simulation premises (not fetched from the venue).
_SPECS = {
    "BTC/USDT": ("0.01", "0.00001"),
    "ETH/USDT": ("0.01", "0.0001"),
    "SOL/USDT": ("0.01", "0.001"),
    "BNB/USDT": ("0.01", "0.001"),
    "XRP/USDT": ("0.0001", "0.1"),
}


def _key(symbol: str) -> str:
    return series_key("binance", "spot", symbol)


def _spec(symbol: str) -> InstrumentSpec:
    tick, lot = _SPECS[symbol]
    return InstrumentSpec(
        venue="binance",
        market="spot",
        instrument=symbol,
        settlement="asset",
        tick_size=Decimal(tick),
        lot_size=Decimal(lot),
        min_quantity=Decimal(lot),
        min_notional=Decimal(5),
        source="declared-simulation-premise",
    )


def _returns(symbol: _Symbol, as_of: datetime, count: int) -> list[Decimal]:
    visible = symbol.visible(as_of)[-(count + 1) :]
    with localcontext(CONTEXT):
        return [b.close / a.close - 1 for a, b in zip(visible, visible[1:], strict=False)]


def _volatility(symbol: _Symbol, as_of: datetime, horizon: timedelta) -> Volatility:
    returns = _returns(symbol, as_of, _VOL_RETURNS)
    last = symbol.visible(as_of)[-1]
    with localcontext(CONTEXT):
        value = statistics.stdev(returns) * (Decimal(horizon // _FIVE)).sqrt()
    return Volatility(
        venue="binance",
        market="spot",
        instrument=symbol.symbol,
        observed_at=last.end_at,
        available_at=last.available_at,
        source="smoke:stdev-5m-returns",
        value=value,
        horizon=horizon,
        method=f"sample-stdev-{_VOL_RETURNS}x5m-sqrt-scaled",
    )


def _correlation(left: _Symbol, right: _Symbol, as_of: datetime) -> CorrelationReading:
    a, b = _returns(left, as_of, _CORR_RETURNS), _returns(right, as_of, _CORR_RETURNS)
    n = min(len(a), len(b))
    a, b = a[-n:], b[-n:]
    with localcontext(CONTEXT):
        ma, mb = sum(a) / n, sum(b) / n
        cov = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True))
        var = sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)
        value = max(Decimal(-1), min(Decimal(1), cov / var.sqrt())) if var > 0 else Decimal(0)
    last = max(left.visible(as_of)[-1].available_at, right.visible(as_of)[-1].available_at)
    window_end = max(left.visible(as_of)[-1].end_at, right.visible(as_of)[-1].end_at)
    return CorrelationReading(
        left=_key(left.symbol),
        right=_key(right.symbol),
        value=value,
        window_end=window_end,
        available_at=last,
        method=f"pearson-{_CORR_RETURNS}x5m-returns",
    )


def _mark(symbol: _Symbol, as_of: datetime) -> Mark:
    last = symbol.visible(as_of)[-1]
    return Mark(
        venue="binance",
        market="spot",
        instrument=symbol.symbol,
        observed_at=last.end_at,
        available_at=last.available_at,
        source="smoke:last-visible-5m-close",
        price=last.close,
    )


class _Book:
    """Hypothetical spot book: cash, long positions, high-water mark."""

    def __init__(self, cash: Decimal) -> None:
        self.cash = cash
        self.peak = cash
        self.positions: dict[str, tuple[Decimal, Decimal, datetime, datetime]] = {}

    def portfolio(self, as_of: datetime, marks: dict[str, Decimal]) -> Portfolio:
        equity = self.cash + sum(
            (q * marks[s] for s, (q, _, _, _) in self.positions.items()), Decimal(0)
        )
        self.peak = max(self.peak, equity)
        return Portfolio(
            as_of=as_of,
            currency="USDT",
            cash=self.cash,
            peak_equity=self.peak,
            positions=tuple(
                Position(
                    venue="binance",
                    market="spot",
                    instrument=s,
                    quantity=q,
                    entry_price=e,
                    opened_at=o,
                    reference="smoke-hypothetical",
                )
                for s, (q, e, o, _) in sorted(self.positions.items())
            ),
        )

    def close_expired(self, as_of: datetime, marks: dict[str, Decimal], cost: Decimal) -> int:
        closed = 0
        for symbol, (quantity, _, _, until) in list(self.positions.items()):
            if until <= as_of:
                with localcontext(CONTEXT):
                    self.cash += quantity * marks[symbol] * (1 - cost)
                del self.positions[symbol]
                closed += 1
        return closed

    def apply(self, symbol: str, decision: RiskDecision, until: datetime) -> None:
        sizing = decision.sizing
        assert sizing is not None and decision.exposure_after is not None
        quantity, price = sizing.approved_quantity, sizing.entry
        with localcontext(CONTEXT):
            old = self.positions.get(symbol)
            if old is None:
                self.positions[symbol] = (quantity, price, decision.as_of, until)
            else:
                total = old[0] + quantity
                entry = (old[0] * old[1] + quantity * price) / total
                self.positions[symbol] = (total, entry, old[2], max(old[3], until))
        self.cash = decision.exposure_after.cash


def _invariants(decision: RiskDecision, policy: RiskPolicy, checks: Counter[str]) -> None:
    exposure, sizing = decision.exposure_after, decision.sizing
    assert exposure is not None and sizing is not None
    with localcontext(CONTEXT):
        equity = exposure.equity
        checks["leverage_within"] += exposure.leverage <= policy.max_leverage
        candidate = series_key(decision.venue, decision.market, decision.instrument)
        cap = policy.max_instrument_exposure * equity
        checks["instrument_within"] += all(
            abs(v) <= cap for k, v in exposure.by_instrument if k == candidate
        )
        # Positions admitted earlier may drift above the limit at the current mark: the
        # engine bounds what it admits, it does not force existing positions down.
        checks["other_instrument_above_limit_at_mark"] += any(
            abs(v) > cap for k, v in exposure.by_instrument if k != candidate
        )
        checks["market_within"] += all(
            v <= policy.max_market_exposure * equity for _, v in exposure.by_market_gross
        )
        checks["limits_value_within"] += all(i.value <= i.limit for i in decision.limits)
        checks["loss_within_budget"] += sizing.potential_loss <= sizing.risk_budget
        checks["cash_nonnegative"] += exposure.cash >= 0
        checks["admitted"] += 1


def run(path: Path, every: timedelta, policy: RiskPolicy) -> dict[str, object]:
    registry = _registry()
    symbols = [_Symbol(path, symbol) for symbol in SYMBOLS]
    by_name = {s.symbol: s for s in symbols}
    first = max(s.bars[0].open_at for s in symbols) + _FIVE * (_WINDOW + 10)
    moment = first.replace(minute=0, second=0, microsecond=0) + _DELAY
    last = min(s.bars[-1].available_at for s in symbols)
    spec = composition_spec(registry, moment)
    book = _Book(Decimal(10000))
    state: BreakerState = initial(moment)
    cost = policy.fee_rate + policy.slippage_rate
    outcomes: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    by_strategy: Counter[str] = Counter()
    checks: Counter[str] = Counter()
    transitions: Counter[str] = Counter()
    timings: list[float] = []
    cutoffs = intents = closed = 0
    max_drawdown = Decimal(0)
    while moment <= last:
        cutoffs += 1
        marks = {s.symbol: s.visible(moment)[-1].close for s in symbols}
        closed += book.close_expired(moment, marks, cost)
        windows = {s.symbol: s.visible(moment) for s in symbols}
        for symbol in symbols:
            peers = tuple(
                PeerSeries(o.series, windows[o.symbol]) for o in symbols if o is not symbol
            )
            context = StrategyContext(
                symbol.series,
                _FIVE,
                moment,
                windows[symbol.symbol],
                symbol.evidence(moment),
                peers=peers,
            )
            decisions = registry.evaluate(context)
            composed = compose(spec, registry, decisions)
            if composed.resolution.status != "selected":
                continue
            chosen = next(d for d in decisions if d.decision_id == composed.resolution.selected)
            intents += 1
            held = [by_name[s] for s in book.positions if s != symbol.symbol]
            keys = {symbol.symbol, *book.positions}
            market = MarketSnapshot(
                as_of=moment,
                specs=tuple(_spec(s) for s in sorted(keys)),
                marks=tuple(_mark(by_name[s], moment) for s in sorted(keys)),
                volatilities=(_volatility(symbol, moment, chosen.horizon),),
                correlations=tuple(_correlation(symbol, other, moment) for other in held),
            )
            request = RiskRequest(
                as_of=moment,
                policy=policy,
                portfolio=book.portfolio(moment, marks),
                market=market,
                breaker=state,
                intent=chosen,
                resolution=composed.resolution,
            )
            started = time.perf_counter()
            decision = evaluate(request)
            timings.append(time.perf_counter() - started)
            replay = evaluate(RiskRequest.model_validate_json(request.model_dump_json()))
            checks["replay_equal"] += replay.decision_id == decision.decision_id
            checks["evaluated"] += 1
            outcomes[decision.outcome] += 1
            by_strategy[f"{decision.strategy}:{decision.outcome}"] += 1
            for code in decision.reason_codes:
                reasons[code] += 1
            if decision.exposure_after is not None:
                max_drawdown = max(max_drawdown, decision.exposure_after.drawdown)
                _invariants(decision, policy, checks)
                assert chosen.valid_until is not None
                book.apply(symbol.symbol, decision, chosen.valid_until)
            for item in decision.breaker_after.transitions[len(state.transitions) :]:
                transitions[f"{item.source}->{item.target}:{item.reason}"] += 1
            state = decision.breaker_after
        moment += every
    ordered = sorted(timings)
    return {
        "policy": policy.model_dump(mode="json"),
        "policy_fingerprint": policy.fingerprint(),
        "registry_fingerprint": registry.fingerprint(),
        "composition_fingerprint": spec.fingerprint(),
        "cadence": str(every),
        "cutoffs": cutoffs,
        "intents_selected": intents,
        "outcomes": dict(sorted(outcomes.items())),
        "reasons": dict(sorted(reasons.items())),
        "by_strategy": dict(sorted(by_strategy.items())),
        "breaker_transitions": dict(sorted(transitions.items())),
        "breaker_final": state.status,
        "hypothetical_positions_closed": closed,
        "max_drawdown_seen_by_engine": str(max_drawdown),
        "checks": dict(checks),
        "evaluate_seconds": {
            "count": len(ordered),
            "p50": statistics.median(ordered) if ordered else None,
            "p95": ordered[int(0.95 * (len(ordered) - 1))] if ordered else None,
            "p99": ordered[int(0.99 * (len(ordered) - 1))] if ordered else None,
        },
        "notes": [
            "research and simulation only; Spot candles blocked for confirmatory use",
            "no order exists; the hypothetical book only exercises limits and breaker",
            "tick, lot and minimum notional are declared premises, not fetched",
            "drawdown here is an input of the breaker, not a performance measure",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, required=True)
    parser.add_argument("--every-minutes", type=int, default=60)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    every = timedelta(minutes=args.every_minutes)
    report = {
        "default_policy": run(args.candles, every, RiskPolicy()),
        "research_policy_without_book": run(
            args.candles, every, RiskPolicy(name="smoke-research-no-book", require_book=False)
        ),
    }
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
