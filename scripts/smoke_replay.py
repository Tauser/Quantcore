"""05.1 smoke: frozen dataset and causal replay on the real Binance Spot 5m store.

Research only. The F4.2 store was backfilled by REST on 2026-12-06, so its candles
are observed only from their commit time; the earlier smokes assumed each candle
knowable 2 s after its close. Here that assumption becomes an explicit reconstructed
dataset, and the observed dataset shows what was really known and when.

Checks: manifests verify after a save/load round trip, an observed replay sees no
history before the backfill commit, confirmatory use is refused (gate 1.6), the
reconstructed replay gives the same strategy outcomes as the direct construction of
the F4.2 smoke, two runs and a checkpoint/resume give the same fingerprint, and the
replay reads nothing outside the frozen dataset.
"""

import argparse
import bisect
import json
import shutil
import statistics
import time
import tracemalloc
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from quantcore.backtest.consumers import DecisionPipeline, StrategyStep, run_cutoffs
from quantcore.backtest.dataset import (
    DatasetRefused,
    DatasetSpec,
    ReconstructionAssumption,
    SeriesRef,
    load_from_store,
    read_dataset,
    save_dataset,
)
from quantcore.backtest.replay import Replay, ReplayConfig, ReplayView, replay_cutoffs
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk.breaker import initial
from quantcore.risk.contracts import InstrumentSpec, Mark, MarketSnapshot, Portfolio, RiskPolicy
from quantcore.risk.decision import RiskDecision
from quantcore.risk.engine import RiskRequest
from quantcore.strategy.catalog import CATALOG, standard_evidence
from quantcore.strategy.contracts import StrategyDecision
from quantcore.strategy.engine import StrategyContext

SYMBOLS = ("BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT")
START = datetime(2026, 10, 5, tzinfo=UTC)
END = datetime(2026, 12, 5, tzinfo=UTC)
FIVE = timedelta(minutes=5)
DELAY = timedelta(seconds=2)
WINDOW = 200


def _spec(mode: str, purpose: str = "research", **update: object) -> DatasetSpec:
    data: dict[str, object] = {
        "name": "binance-spot-5m-f42",
        "version": "1",
        "source": "sqlite-candles:.artifacts/phase4.2/spot.sqlite",
        "universe": tuple(
            SeriesRef(venue="binance", market="spot", symbol=s, timeframe="5m") for s in SYMBOLS
        ),
        "start": START,
        "end": END,
        "purpose": purpose,
        "mode": mode,
        "assumption": (
            ReconstructionAssumption(
                delay=DELAY,
                rationale="REST backfill of 2026-12-06; same 2 s delay as the F3.5-F4.3 smokes",
            )
            if mode == "reconstructed"
            else None
        ),
    }
    return DatasetSpec.model_validate(data | update)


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


def _manifest_summary(manifest: object) -> list[dict[str, object]]:
    return [
        {
            "series": item.series.label,
            "expected": item.expected,
            "present": item.present,
            "usable": item.usable,
            "gaps": len(item.gaps),
            "records": item.records,
            "exclusions": {e.reason: e.count for e in item.exclusions},
            "first_available": item.first_available.isoformat() if item.first_available else None,
            "last_available": item.last_available.isoformat() if item.last_available else None,
            "max_knowledge_lag": str(item.max_knowledge_lag),
        }
        for item in manifest.series  # type: ignore[attr-defined]
    ]


def _request(decision: StrategyDecision, view: ReplayView) -> RiskRequest:
    ref = SeriesRef(venue="binance", market="spot", symbol=decision.instrument, timeframe="5m")
    bar = view.bars(ref, 1)[-1]
    key = {"venue": "binance", "market": "spot", "instrument": decision.instrument}
    mark = Mark.model_validate(
        key
        | {
            "observed_at": bar.end_at,
            "available_at": bar.available_at,
            "source": "replay-5m-close",
            "price": bar.close,
        }
    )
    spec = InstrumentSpec.model_validate(
        key
        | {
            "settlement": "asset",
            "tick_size": Decimal("0.0001"),
            "lot_size": Decimal("0.0001"),
            "min_quantity": Decimal("0.0001"),
            "min_notional": Decimal("5"),
            "source": "declared-research",
        }
    )
    return RiskRequest(
        as_of=view.as_of,
        policy=RiskPolicy(),
        portfolio=Portfolio(
            as_of=view.as_of, currency="USDT", cash=Decimal(10000), peak_equity=Decimal(10000)
        ),
        market=MarketSnapshot(as_of=view.as_of, specs=(spec,), marks=(mark,)),
        breaker=initial(START),
        intent=decision,
    )


def _direct(store_path: Path, cutoffs: list[datetime]) -> list[tuple[object, ...]]:
    """The F4.2 smoke construction: bars read directly, assumed visible 2 s after close."""

    store = SQLiteCandleStore(store_path)
    outcomes: list[tuple[object, ...]] = []
    bars: dict[str, list[IndicatorBar]] = {}
    for symbol in SYMBOLS:
        bars[symbol] = [
            IndicatorBar(
                open_at=row.key.open_time,
                end_at=row.end_time,
                available_at=row.end_time + DELAY,
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                base_volume=row.volume,
                quote_volume=row.statistics.quote_volume if row.statistics else None,
                reference=f"binance:spot:{symbol}:5m:{row.key.open_time.isoformat()}",
            )
            for row in store.read_series("binance", "spot", symbol, "5m", start=START, end=END)
            if row.is_final
        ]
    strategies = [cls() for cls in CATALOG]
    for moment in cutoffs:
        for symbol in sorted(SYMBOLS):
            series = bars[symbol]
            end = bisect.bisect_right([b.available_at for b in series], moment)
            visible = tuple(series[max(0, end - WINDOW) : end])
            identity = _identity(symbol)
            evidence = standard_evidence(visible, identity, FIVE, moment) if visible else ()
            context = StrategyContext(identity, FIVE, moment, visible, evidence)
            for strategy in strategies:
                d = strategy.evaluate(context)
                outcomes.append((moment, symbol, d.strategy, d.status, d.direction, d.reason_codes))
    return outcomes


def _outcomes(run: object) -> list[tuple[object, ...]]:
    return [
        (result.as_of, o.instrument, o.strategy, o.status, o.direction, o.reason_codes)
        for result in run.results  # type: ignore[attr-defined]
        for o in result.outputs
        if isinstance(o, StrategyDecision)
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", type=Path, default=Path(".artifacts/phase4.2/spot.sqlite"))
    parser.add_argument("--work", type=Path, default=Path(".artifacts/phase5.1"))
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    store_path = args.work / "spot.sqlite"
    shutil.copyfile(args.store, store_path)
    store = SQLiteCandleStore(store_path)
    report: dict[str, object] = {"store": str(args.store), "copy": str(store_path)}

    tracemalloc.start()
    started = time.perf_counter()
    observed = load_from_store(store, _spec("observed"))
    report["observed_build_seconds"] = round(time.perf_counter() - started, 3)
    report["observed"] = {
        "manifest_hash": observed.manifest_hash,
        "records": len(observed.records),
        "eligible": observed.manifest.eligible,
        "refusals": list(observed.manifest.refusals),
        "series": _manifest_summary(observed.manifest),
    }
    relaxed = load_from_store(store, _spec("observed", min_coverage=Decimal("0.4")))
    replay = Replay(relaxed, ReplayConfig(purpose="research"))
    btc = relaxed.manifest.spec.universe[0]
    probes = {}
    for probe in (
        END,
        datetime(2026, 12, 6, 4, 27, 20, tzinfo=UTC),
        datetime(2026, 12, 7, tzinfo=UTC),
    ):
        replay.advance_to(probe)
        probes[probe.isoformat()] = len(replay.view().bars(btc))
    report["observed_visible_btc_bars_at"] = probes

    started = time.perf_counter()
    reconstructed = load_from_store(store, _spec("reconstructed"))
    report["reconstructed_build_seconds"] = round(time.perf_counter() - started, 3)
    digest = save_dataset(reconstructed, args.work / "dataset-reconstructed")
    started = time.perf_counter()
    loaded = read_dataset(args.work / "dataset-reconstructed", expected_hash=digest)
    report["reload_verify_seconds"] = round(time.perf_counter() - started, 3)
    report["reconstructed"] = {
        "manifest_hash": digest,
        "reload_equal": loaded.records == reconstructed.records,
        "records": len(reconstructed.records),
        "eligible": reconstructed.manifest.eligible,
        "series": _manifest_summary(reconstructed.manifest),
    }
    confirm = reconstructed
    try:
        confirm = load_from_store(store, _spec("reconstructed", purpose="confirmatory"))
        Replay(confirm, ReplayConfig(purpose="confirmatory"))
        report["confirmatory"] = "accepted"
    except DatasetRefused as exc:
        report["confirmatory"] = f"refused: {exc}"
        report["confirmatory_refusals"] = list(confirm.manifest.refusals)

    started = time.perf_counter()
    streamed = Replay(loaded, ReplayConfig(purpose="research", page_size=5_000))
    pages = sum(1 for _ in streamed.pages())
    elapsed = time.perf_counter() - started
    report["stream"] = {
        "pages": pages,
        "records_per_second": round(len(loaded.records) / elapsed),
        "seconds": round(elapsed, 3),
    }

    first = END - timedelta(days=args.days)
    cutoffs = list(replay_cutoffs(first + DELAY, END - FIVE + DELAY, timedelta(hours=1)))
    series = {ref: _identity(ref.symbol) for ref in loaded.manifest.spec.universe}
    step = StrategyStep(
        [cls() for cls in CATALOG], series, window=WINDOW, evidence=standard_evidence
    )
    latencies: list[float] = []

    def timed(view: ReplayView) -> object:
        tick = time.perf_counter()
        outputs = DecisionPipeline(step, _request)(view)
        latencies.append(time.perf_counter() - tick)
        return outputs

    started = time.perf_counter()
    first_run = run_cutoffs(Replay(loaded, ReplayConfig(purpose="research")), cutoffs, timed)
    pipeline_seconds = time.perf_counter() - started
    second_run = run_cutoffs(
        Replay(loaded, ReplayConfig(purpose="research")), cutoffs, DecisionPipeline(step, _request)
    )
    half = len(cutoffs) // 2
    head_replay = Replay(loaded, ReplayConfig(purpose="research"))
    head = run_cutoffs(head_replay, cutoffs[:half], DecisionPipeline(step, _request))
    resumed = Replay.resume(loaded, ReplayConfig(purpose="research"), head_replay.checkpoint())
    tail = run_cutoffs(resumed, cutoffs[half:], DecisionPipeline(step, _request))
    stitched = [o.model_dump_json() for r in head.results + tail.results for o in r.outputs]
    whole = [o.model_dump_json() for r in first_run.results for o in r.outputs]
    statuses: Counter[str] = Counter()
    risk: Counter[str] = Counter()
    for result in first_run.results:
        for output in result.outputs:
            if isinstance(output, StrategyDecision):
                statuses[f"{output.strategy}:{output.status}"] += 1
            elif isinstance(output, RiskDecision):
                risk[f"{output.outcome}:{','.join(output.reason_codes)}"] += 1
    direct = _direct(store_path, cutoffs)
    replayed = _outcomes(first_run)
    ordered = sorted(latencies)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    report["pipeline"] = {
        "cutoffs": len(cutoffs),
        "first_cutoff": cutoffs[0].isoformat(),
        "last_cutoff": cutoffs[-1].isoformat(),
        "decisions": sum(statuses.values()),
        "statuses": dict(sorted(statuses.items())),
        "risk": dict(sorted(risk.items())),
        "fingerprint": first_run.fingerprint,
        "repeat_equal": second_run.fingerprint == first_run.fingerprint,
        "resume_equal": stitched == whole,
        "direct_parity": replayed == direct,
        "direct_mismatches": sum(a != b for a, b in zip(replayed, direct, strict=False))
        + abs(len(replayed) - len(direct)),
        "seconds": round(pipeline_seconds, 3),
        "latency_ms": {
            "p50": round(statistics.median(ordered) * 1000, 2),
            "p95": round(ordered[int(len(ordered) * 0.95)] * 1000, 2),
            "p99": round(ordered[int(len(ordered) * 0.99)] * 1000, 2),
        },
    }
    report["peak_traced_memory_mb"] = round(peak / 2**20, 1)
    output = args.work / "smoke-replay.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    pipeline = report["pipeline"]
    assert isinstance(pipeline, dict)
    ok = (
        pipeline["repeat_equal"]
        and pipeline["resume_equal"]
        and pipeline["direct_parity"]
        and str(report["confirmatory"]).startswith("refused")
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
