"""Synthetic fixtures for the 05.1 frozen dataset and causal replay contracts."""

import json
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from quantcore.backtest.consumers import (
    DecisionPipeline,
    FeatureStep,
    StrategyStep,
    run_cutoffs,
)
from quantcore.backtest.dataset import (
    Dataset,
    DatasetRefused,
    DatasetSpec,
    ReconstructionAssumption,
    ReplayRecord,
    SeriesRef,
    build_dataset,
    load_from_store,
    read_dataset,
    save_dataset,
    verify_dataset,
)
from quantcore.backtest.replay import (
    Replay,
    ReplayCheckpoint,
    ReplayConfig,
    ReplayError,
    replay_cutoffs,
)
from quantcore.domain.ohlcv import OHLCVCandleV3
from quantcore.market_data.sqlite import SQLiteCandleStore, StoredConflict, StoredRevision
from quantcore.quantitative.contracts import MetricParameters, SeriesId
from quantcore.quantitative.feature_engine import FeatureEngine
from quantcore.risk.breaker import initial
from quantcore.risk.contracts import InstrumentSpec, Mark, MarketSnapshot, Portfolio, RiskPolicy
from quantcore.risk.decision import RiskDecision
from quantcore.risk.engine import RiskRequest
from quantcore.strategy.catalog import TrendFollowing, standard_evidence
from quantcore.strategy.contracts import StrategyDecision

pytestmark = pytest.mark.synthetic

T0 = datetime(2026, 3, 2, tzinfo=UTC)
STEP = timedelta(minutes=1)
BTC = SeriesRef(venue="binance", market="spot", symbol="BTC/USDT", timeframe="1m")
ETH = SeriesRef(venue="binance", market="spot", symbol="ETH/USDT", timeframe="1m")
LAG = timedelta(seconds=2)
ASSUME = ReconstructionAssumption(delay=LAG, rationale="synthetic: knowable 2 s after close")


def candle(
    series: SeriesRef,
    index: int,
    close: D | int,
    *,
    collected: timedelta = LAG,
    final: bool = True,
    volume: str = "1",
) -> OHLCVCandleV3:
    step = series.step
    opened = T0 + step * index
    price = D(close)
    return OHLCVCandleV3.model_validate(
        {
            "key": {
                "venue": series.venue,
                "market": series.market,
                "symbol": series.symbol,
                "timeframe": series.timeframe,
                "open_time": opened,
            },
            "end_time": opened + step,
            "open": price,
            "high": price + 1,
            "low": price - 1,
            "close": price,
            "volume": D(volume),
            "is_final": final,
            "event_at": None,
            "available_at": opened + step + collected,
            "clock_qualified": True,
            "provenance": {
                "source_symbol": series.symbol.replace("/", ""),
                "resource": "/api/v3/klines",
                "transport": "rest",
                "collected_at": opened + step + collected if final else opened,
            },
        }
    )


def stored(
    series: SeriesRef,
    index: int,
    close: D | int = 100,
    *,
    committed: timedelta | None = LAG,
    order: int = 0,
    final: bool = True,
    volume: str = "1",
) -> StoredRevision:
    row = candle(series, index, close, collected=committed or LAG, final=final, volume=volume)
    stamp = row.end_time + committed if committed is not None and final else None
    status = "qualified" if stamp else ("clock_unqualified" if final else "provisional")
    return StoredRevision(row, stamp, status, False, order)


def spec(
    *,
    mode: str = "observed",
    purpose: str = "research",
    bars: int = 10,
    universe: tuple[SeriesRef, ...] = (BTC,),
    **update: object,
) -> DatasetSpec:
    data: dict[str, object] = {
        "name": "synthetic-replay",
        "version": "1",
        "source": "synthetic-fixture",
        "universe": universe,
        "start": T0,
        "end": T0 + STEP * bars,
        "purpose": purpose,
        "mode": mode,
        "assumption": ASSUME if mode == "reconstructed" else None,
    }
    return DatasetSpec.model_validate(data | update)


def dataset(
    revisions: list[StoredRevision],
    conflicts: tuple[StoredConflict, ...] = (),
    **kwargs: object,
) -> Dataset:
    definition = spec(**kwargs)  # type: ignore[arg-type]
    histories = {
        ref: (
            [r for r in revisions if r.observation.key.symbol == ref.symbol],
            [c for c in conflicts if ref is BTC],
        )
        for ref in definition.universe
    }
    return build_dataset(definition, histories)


def full(series: SeriesRef = BTC, bars: int = 10, **kwargs: object) -> list[StoredRevision]:
    return [stored(series, i, 100 + i, **kwargs) for i in range(bars)]  # type: ignore[arg-type]


def replay(data: Dataset, **config: object) -> Replay:
    return Replay(data, ReplayConfig.model_validate({"purpose": "research"} | config))


def closes(replay_: Replay, series: SeriesRef = BTC) -> list[D]:
    return [bar.close for bar in replay_.view().bars(series)]


def test_observed_knowledge_is_the_commit_time_never_the_candle_date() -> None:
    late = timedelta(days=30)
    data = dataset(full(committed=late))
    assert {r.knowledge for r in data.records} == {"observed"}
    assert all(r.available_at == r.end_time + late for r in data.records)
    run = replay(data)
    run.advance_to(T0 + STEP * 10 + LAG)
    assert closes(run) == []
    run.advance_to(T0 + STEP * 10 + late)
    assert len(closes(run)) == 10
    summary = data.manifest.series[0]
    assert summary.max_knowledge_lag == late


def test_unqualified_or_provisional_revisions_are_excluded_from_observed() -> None:
    revisions = [*full(bars=8), stored(BTC, 8, committed=None), stored(BTC, 9, final=False)]
    data = dataset(revisions, min_coverage=D("0.8"))
    exclusions = {e.reason: e.count for e in data.manifest.series[0].exclusions}
    assert exclusions == {"clock_unqualified": 1, "provisional": 1}
    assert data.manifest.series[0].present == 8
    assert data.manifest.eligible


def test_reconstructed_history_declares_its_assumption_and_stays_labelled() -> None:
    data = dataset(full(committed=timedelta(days=30)), mode="reconstructed")
    assert {r.knowledge for r in data.records} == {"reconstructed"}
    assert all(r.available_at == r.end_time + LAG for r in data.records)
    assert data.manifest.spec.assumption == ASSUME
    with pytest.raises(ValidationError):
        spec(mode="reconstructed", assumption=None)
    with pytest.raises(ValidationError):
        spec(mode="observed", assumption=ASSUME)
    disguised = tuple(
        ReplayRecord.model_validate(r.model_dump() | {"knowledge": "observed"})
        for r in data.records
    )
    with pytest.raises(DatasetRefused, match="knowledge differs"):
        verify_dataset(Dataset(data.manifest, disguised))


def test_reconstruction_collapses_revisions_and_leaves_out_untimed_conflicts() -> None:
    revisions = [
        *full(bars=10),
        stored(BTC, 3, 150, order=1),
    ]
    conflict = StoredConflict(T0 + STEP * 5, T0 + STEP * 9, "conflict", "a" * 64)
    data = dataset(revisions, (conflict,), mode="reconstructed", min_coverage=D("0.8"))
    exclusions = {e.reason: e.count for e in data.manifest.series[0].exclusions}
    assert exclusions == {"conflict_untimed": 1, "revision_collapsed": 1}
    bars = {r.open_time: r.bar for r in data.records}
    assert bars[T0 + STEP * 3] is not None and bars[T0 + STEP * 3].close == 150
    assert T0 + STEP * 5 not in bars


@pytest.mark.parametrize(
    ("kwargs", "refusal"),
    [
        ({"mode": "reconstructed", "purpose": "confirmatory"}, "reconstructed_history"),
        ({"purpose": "confirmatory"}, "consumption_blocked:binance:spot:BTC/USDT:1m:gate-1.6"),
        ({"min_coverage": D(1), "drop": 1}, "coverage_below_minimum:binance:spot:BTC/USDT:1m"),
        ({"universe": (BTC, ETH)}, "series_empty:binance:spot:ETH/USDT:1m"),
    ],
)
def test_ineligible_datasets_are_refused_by_the_replay(
    kwargs: dict[str, object], refusal: str
) -> None:
    revisions = full()
    if kwargs.pop("drop", None):
        revisions = revisions[:-1]
    data = dataset(revisions, **kwargs)  # type: ignore[arg-type]
    assert any(item.startswith(refusal) for item in data.manifest.refusals)
    assert not data.manifest.eligible
    with pytest.raises(DatasetRefused):
        Replay(data, ReplayConfig(purpose=data.manifest.spec.purpose))


def test_usdm_and_unknown_markets_are_not_confirmatory() -> None:
    usdm = SeriesRef(venue="binance", market="usdm", symbol="BTC/USDT", timeframe="1m")
    other = SeriesRef(venue="kraken", market="spot", symbol="BTC/USD", timeframe="1m")
    data = build_dataset(
        spec(purpose="confirmatory", universe=(usdm, other)),
        {
            usdm: ([], []),
            other: ([], []),
        },
    )
    assert "consumption_blocked:binance:usdm:BTC/USDT:1m:adr-0008:usdm_research_only" in (
        data.manifest.refusals
    )
    assert "consumption_blocked:kraken:spot:BTC/USD:1m:market_unqualified" in (
        data.manifest.refusals
    )


def test_purpose_of_the_replay_must_match_the_frozen_dataset() -> None:
    data = dataset(full())
    with pytest.raises(DatasetRefused, match="frozen for research"):
        Replay(data, ReplayConfig(purpose="confirmatory"))


def test_manifest_round_trip_and_tampering_is_refused(tmp_path) -> None:
    data = dataset(full())
    digest = save_dataset(data, tmp_path)
    loaded = read_dataset(tmp_path, expected_hash=digest)
    assert loaded.manifest_hash == digest == data.manifest_hash
    assert loaded.records == data.records
    lines = (tmp_path / "records.jsonl").read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[3])
    tampered["bar"]["close"] = "999"
    tampered["bar"]["high"] = "1000"
    lines[3] = json.dumps(tampered)
    (tmp_path / "records.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(DatasetRefused, match="manifest does not match"):
        read_dataset(tmp_path, expected_hash=digest)
    save_dataset(data, tmp_path)
    payload = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    payload["manifest"]["spec"]["min_coverage"] = "0.5"
    (tmp_path / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(DatasetRefused, match="manifest hash mismatch"):
        read_dataset(tmp_path, expected_hash=digest)


def test_records_out_of_replay_order_are_refused() -> None:
    data = dataset(full())
    swapped = (data.records[1], data.records[0], *data.records[2:])
    with pytest.raises(DatasetRefused, match="strict replay order"):
        verify_dataset(Dataset(data.manifest, swapped))


def test_order_is_stable_and_independent_of_input_order() -> None:
    revisions = [*full(BTC), *full(ETH)]
    first = dataset(revisions, universe=(BTC, ETH))
    shuffled = revisions[:]
    random.Random(7).shuffle(shuffled)
    second = dataset(shuffled, universe=(BTC, ETH))
    assert first.manifest_hash == second.manifest_hash
    assert first.records == second.records
    # Same availability instant: the series key breaks the tie (BTC before ETH).
    assert [r.series.symbol for r in first.records[:2]] == ["BTC/USDT", "ETH/USDT"]


def test_timestamps_must_be_aware_and_the_clock_monotonic() -> None:
    with pytest.raises(ValidationError):
        spec(start=datetime(2026, 3, 2))
    with pytest.raises(ValidationError):
        spec(end=T0 + timedelta(seconds=90))
    run = replay(dataset(full()))
    run.advance_to(T0 + STEP * 5)
    view = run.view()
    with pytest.raises(ReplayError, match="backwards"):
        run.advance_to(T0 + STEP * 4)
    run.advance_to(T0 + STEP * 6)
    with pytest.raises(ReplayError, match="expired"):
        view.bars(BTC)
    with pytest.raises(ReplayError, match="outside the dataset"):
        run.view().bars(ETH)


def test_gaps_are_frozen_in_the_manifest_and_visible_in_the_replay() -> None:
    revisions = [r for r in full() if r.observation.key.open_time != T0 + STEP * 4]
    data = dataset(revisions, min_coverage=D("0.9"))
    summary = data.manifest.series[0]
    assert [(g.start, g.end) for g in summary.gaps] == [(T0 + STEP * 4, T0 + STEP * 5)]
    run = replay(data)
    run.advance_to(T0 + STEP * 10 + LAG)
    opens = [bar.open_at for bar in run.view().bars(BTC)]
    assert T0 + STEP * 4 not in opens and len(opens) == 9


def test_late_event_is_invisible_until_it_is_known() -> None:
    revisions = full()
    revisions[5] = stored(BTC, 5, 105, committed=timedelta(minutes=10))
    run = replay(dataset(revisions))
    run.advance_to(T0 + STEP * 8)
    opens = [bar.open_at for bar in run.view().bars(BTC)]
    assert T0 + STEP * 5 not in opens and T0 + STEP * 6 in opens
    run.advance_to(T0 + STEP * 16)
    assert [bar.open_at for bar in run.view().bars(BTC)] == [T0 + STEP * i for i in range(10)]


def test_conflict_discovered_later_does_not_rewrite_the_past() -> None:
    detected = T0 + STEP * 9
    conflict = StoredConflict(T0 + STEP * 3, T0, "conflict", "b" * 64, detected)
    run = replay(dataset(full(), (conflict,), min_coverage=D("0.8")))
    run.advance_to(detected - timedelta(seconds=1))
    before = run.view()
    assert T0 + STEP * 3 in [bar.open_at for bar in before.bars(BTC)]
    assert all(s.quality == "valid" for s in before.samples(BTC))
    run.advance_to(detected)
    after = run.view()
    assert T0 + STEP * 3 not in [bar.open_at for bar in after.bars(BTC)]
    quality = {s.end_at: s.quality for s in after.samples(BTC) if s.quality != "valid"}
    assert quality == {T0 + STEP * 4: "conflict"}


def test_revision_known_later_replaces_the_bar_only_from_its_commit() -> None:
    revisions = [*full(), stored(BTC, 2, 300, committed=timedelta(minutes=5), order=1)]
    run = replay(dataset(revisions))
    run.advance_to(T0 + STEP * 7)
    assert closes(run)[2] == 102
    run.advance_to(T0 + STEP * 8)
    assert closes(run)[2] == 300
    values = [s.value for s in run.view().samples(BTC) if s.end_at == T0 + STEP * 3]
    assert values == [D(102), D(300)]
    assert dataset(revisions).manifest.series[0].revisions == 1


def test_incomplete_larger_candle_is_never_shown() -> None:
    five = timedelta(minutes=5)
    revisions = full()
    revisions[4] = stored(BTC, 4, 104, committed=timedelta(minutes=3))
    run = replay(dataset(revisions))
    run.advance_to(T0 + STEP * 6)
    assert run.view().aggregate(BTC, five) == ()
    run.advance_to(T0 + STEP * 8)
    (bar,) = run.view().aggregate(BTC, five)
    assert (bar.open_at, bar.end_at, bar.available_at) == (T0, T0 + five, T0 + five + 3 * STEP)
    assert (bar.open, bar.close, bar.high, bar.low) == (D(100), D(104), D(105), D(99))
    assert bar.base_volume == D(5)
    run.advance_to(T0 + STEP * 11)
    assert len(run.view().aggregate(BTC, five)) == 2
    with pytest.raises(ValueError):
        run.view().aggregate(BTC, timedelta(seconds=90))


def test_quarantined_constituent_drops_the_larger_candle() -> None:
    conflict = StoredConflict(T0 + STEP * 2, T0, "conflict", "c" * 64, T0 + STEP * 6)
    run = replay(dataset(full(), (conflict,), min_coverage=D("0.8")))
    run.advance_to(T0 + STEP * 5 + LAG)
    assert len(run.view().aggregate(BTC, timedelta(minutes=5))) == 1
    run.advance_to(T0 + STEP * 6)
    assert run.view().aggregate(BTC, timedelta(minutes=5)) == ()


def _bars_consumer(view):  # type: ignore[no-untyped-def]
    return view.bars(BTC)


def test_checkpoint_resume_reproduces_the_continuous_run() -> None:
    data = dataset(full(bars=10), mode="reconstructed")
    cutoffs = replay_cutoffs(T0, T0 + STEP * 10 + LAG, timedelta(seconds=30))
    whole = run_cutoffs(replay(data), cutoffs, _bars_consumer)
    first = replay(data)
    head = run_cutoffs(first, cutoffs[:9], _bars_consumer)
    saved = ReplayCheckpoint.model_validate_json(first.checkpoint().model_dump_json())
    resumed = Replay.resume(data, ReplayConfig(purpose="research"), saved)
    tail = run_cutoffs(resumed, cutoffs[9:], _bars_consumer)
    assert [r.outputs for r in head.results + tail.results] == [r.outputs for r in whole.results]
    assert run_cutoffs(replay(data), cutoffs, _bars_consumer).fingerprint == whole.fingerprint
    with pytest.raises(ReplayError, match="state hash"):
        Replay.resume(
            data,
            ReplayConfig(purpose="research"),
            saved.model_copy(update={"state_hash": "0" * 64}),
        )
    with pytest.raises(ReplayError, match="configuration"):
        Replay.resume(data, ReplayConfig(purpose="research", seed=1), saved)
    with pytest.raises(ReplayError, match="left out records"):
        Replay.resume(
            data,
            ReplayConfig(purpose="research"),
            saved.model_copy(update={"clock": T0 + STEP * 20, "state_hash": saved.state_hash}),
        )


def test_pages_stream_without_splitting_an_instant() -> None:
    data = dataset([*full(BTC), *full(ETH)], universe=(BTC, ETH))
    run = replay(data, page_size=3)
    pages = list(run.pages())
    assert all(len({r.available_at for r in page} - {page[-1].available_at}) <= 2 for page in pages)
    assert [r for page in pages for r in page] == list(data.records)
    for page in pages:
        assert page[-1].available_at <= (run.clock or T0)
    assert run.done and run.clock == data.records[-1].available_at
    instants = [page[-1].available_at for page in pages]
    assert all(
        not any(r.available_at == end for r in later)
        for end, later in zip(instants, pages[1:], strict=False)
    )


def test_seeded_generators_are_deterministic_per_consumer() -> None:
    data = dataset(full())
    a, b, c = replay(data, seed=5), replay(data, seed=5), replay(data, seed=6)
    assert a.rng("fill").random() == b.rng("fill").random()
    assert a.rng("fill").random() != c.rng("fill").random()
    assert a.rng("fill").random() != a.rng("other").random()


SERIES = {
    BTC: SeriesId(
        venue="binance",
        market="spot",
        instrument="BTC/USDT",
        source="synthetic",
        dataset="replay-ohlcv-1m",
        version="1",
        unit="USDT",
    )
}


def _request(decision: StrategyDecision, view) -> RiskRequest:  # type: ignore[no-untyped-def]
    bar = view.bars(BTC, 1)[-1]
    key = {"venue": "binance", "market": "spot", "instrument": "BTC/USDT"}
    mark = Mark.model_validate(
        key
        | {
            "observed_at": bar.end_at,
            "available_at": bar.available_at,
            "source": "replay-close",
            "price": bar.close,
        }
    )
    spec_ = InstrumentSpec.model_validate(
        key
        | {
            "settlement": "asset",
            "tick_size": D("0.01"),
            "lot_size": D("0.001"),
            "min_quantity": D("0.001"),
            "min_notional": D("5"),
            "source": "declared-synthetic",
        }
    )
    return RiskRequest(
        as_of=view.as_of,
        policy=RiskPolicy(),
        portfolio=Portfolio(as_of=view.as_of, currency="USDT", cash=D(10000), peak_equity=D(10000)),
        market=MarketSnapshot(as_of=view.as_of, specs=(spec_,), marks=(mark,)),
        breaker=initial(T0),
        intent=decision,
    )


def test_strategy_and_risk_consume_only_the_known_past() -> None:
    bars = 80
    revisions = [stored(BTC, i, 100 + i) for i in range(bars)]
    data = dataset(revisions, bars=bars, mode="reconstructed")
    step = StrategyStep([TrendFollowing()], SERIES, window=60, evidence=standard_evidence)
    cutoffs = replay_cutoffs(T0 + STEP * 70 + LAG, T0 + STEP * 80 + LAG, STEP)
    first = run_cutoffs(replay(data), cutoffs, DecisionPipeline(step, _request))
    second = run_cutoffs(replay(data), cutoffs, DecisionPipeline(step, _request))
    assert first.fingerprint == second.fingerprint
    assert first.knowledge == "reconstructed"
    decisions = [o for r in first.results for o in r.outputs if isinstance(o, StrategyDecision)]
    risks = [o for r in first.results for o in r.outputs if isinstance(o, RiskDecision)]
    assert decisions and any(d.status == "signal" for d in decisions)
    assert len(risks) == sum(d.status == "signal" for d in decisions)
    for result in first.results:
        for output in result.outputs:
            if isinstance(output, StrategyDecision):
                assert output.as_of == result.as_of
                assert output.bars is not None and output.bars.available_at <= result.as_of


def test_evidence_from_the_future_is_refused() -> None:
    data = dataset(full(bars=10), bars=10, mode="reconstructed")

    def future(bars, series, step, as_of):  # type: ignore[no-untyped-def]
        return standard_evidence(bars, series, step, as_of + STEP)

    step = StrategyStep([TrendFollowing()], SERIES, window=10, evidence=future)
    with pytest.raises(ReplayError, match="later than the cutoff"):
        run_cutoffs(replay(data), [T0 + STEP * 10 + LAG], step)


def test_feature_step_reads_the_complete_revision_set() -> None:
    conflict = StoredConflict(T0 + STEP * 8, T0, "conflict", "d" * 64, T0 + STEP * 10)
    data = dataset(full(bars=10), (conflict,), min_coverage=D("0.8"))
    parameters = MetricParameters(window_size=5, min_samples=5, step=STEP)
    feature = FeatureStep(FeatureEngine(), SERIES, parameters=parameters, metrics=("mean",))
    run = run_cutoffs(replay(data), [T0 + STEP * 9 + LAG, T0 + STEP * 10 + LAG], feature)
    (before,), (after,) = (r.outputs for r in run.results)
    assert before.features[0].quality == "valid"  # type: ignore[attr-defined]
    assert after.features[0].quality == "conflict"  # type: ignore[attr-defined]


def test_store_history_keeps_archived_revisions_and_conflict_times(tmp_path) -> None:
    written = T0 + STEP * 30
    store = SQLiteCandleStore(tmp_path / "candles.sqlite", clock=lambda: written)
    first = candle(BTC, 0, 100)
    store.write_observations([first])
    store.certify_candles([first], first.available_at)
    other = candle(BTC, 1, 101)
    store.write_observations([other])
    store.certify_candles([other], other.available_at)
    # A later WebSocket delivery with another close replaces the REST revision, which
    # moves to the archive with its commit evidence, and records a conflict.
    changed = OHLCVCandleV3.model_validate(
        first.model_dump()
        | {
            "close": D("100.5"),
            "event_at": first.end_time,
            "available_at": first.available_at + 2 * STEP,
            "provenance": first.provenance.model_dump()
            | {
                "collected_at": first.available_at + 2 * STEP,
                "transport": "websocket",
                "resource": "btcusdt@kline_1m",
            },
        }
    )
    store.write_observations([changed])
    revisions, conflicts = store.revision_history(BTC.key, start=T0, end=T0 + STEP * 2)
    assert [(r.order, r.archived, r.status) for r in revisions] == [
        (0, True, "qualified"),
        (1, False, "clock_unqualified"),
        (0, False, "qualified"),
    ]
    assert [(c.detected_at, c.recorded_at) for c in conflicts] == [
        (first.available_at + 2 * STEP, written)
    ]
    data = load_from_store(store, spec(bars=2, min_coverage=D("0.5")))
    kinds = [(r.open_time, r.kind) for r in data.records]
    assert kinds == [(T0, "bar"), (T0 + STEP, "bar"), (T0, "quarantine")]
    exclusions = {e.reason: e.count for e in data.manifest.series[0].exclusions}
    assert exclusions == {"clock_unqualified": 1}
    with pytest.raises(ValueError):
        store.revision_history(BTC.key, start=T0, end=T0)


def test_late_conflict_write_is_dated_by_the_store_not_the_delivery(tmp_path) -> None:
    written = T0 + STEP * 40
    store = SQLiteCandleStore(tmp_path / "candles.sqlite", clock=lambda: written)
    rows = [candle(BTC, i, 100 + i) for i in range(10)]
    store.write_observations(rows)
    store.certify_candles(rows, T0 + STEP * 10 + LAG)
    # A reimport arrives late but declares the old availability of candle 3.
    stale = OHLCVCandleV3.model_validate(
        rows[3].model_dump() | {"close": D("103.5"), "clock_qualified": False}
    )
    store.write_observations([stale])
    (conflict,) = store.revision_history(BTC.key, start=T0, end=T0 + STEP * 10)[1]
    assert conflict.detected_at == rows[3].available_at and conflict.recorded_at == written
    run = replay(load_from_store(store, spec(min_coverage=D("0.8"))))
    run.advance_to(T0 + STEP * 10 + LAG)
    assert [bar.open_at for bar in run.view().bars(BTC)] == [T0 + STEP * i for i in range(10)]
    run.advance_to(written)
    assert T0 + STEP * 3 not in [bar.open_at for bar in run.view().bars(BTC)]


def test_untimed_conflict_drops_the_candle_and_lowers_usable_coverage() -> None:
    legacy = StoredConflict(T0 + STEP * 3, T0, "conflict", "e" * 64)
    data = dataset(full(), (legacy,), min_coverage=D("0.9"))
    summary = data.manifest.series[0]
    assert {e.reason: e.count for e in summary.exclusions} == {"conflict_untimed": 1}
    assert summary.present == summary.usable == 9
    timed = StoredConflict(T0 + STEP * 3, T0, "conflict", "e" * 64, T0 + STEP * 20)
    quarantined = dataset(full(), (timed,), min_coverage=D(1))
    assert quarantined.manifest.series[0].present == 10
    assert quarantined.manifest.series[0].usable == 9
    assert "coverage_below_minimum:binance:spot:BTC/USDT:1m" in quarantined.manifest.refusals


def test_revision_committed_out_of_order_is_excluded() -> None:
    revisions = [*full(), stored(BTC, 2, 300, committed=timedelta(seconds=1), order=1)]
    data = dataset(revisions)
    exclusions = {e.reason: e.count for e in data.manifest.series[0].exclusions}
    assert exclusions == {"revision_out_of_order": 1}
    run = replay(data)
    run.advance_to(T0 + STEP * 20)
    assert closes(run)[2] == 102


def test_forged_dataset_needs_the_externally_recorded_hash(tmp_path) -> None:
    genuine = dataset(full())
    recorded = save_dataset(genuine, tmp_path / "genuine")
    other = dataset(full(), min_coverage=D("0.5"))
    save_dataset(other, tmp_path / "other")
    with pytest.raises(DatasetRefused, match="expected dataset"):
        read_dataset(tmp_path / "other", expected_hash=recorded)
    with pytest.raises(DatasetRefused, match="manifest hash mismatch"):
        Replay(other, ReplayConfig(purpose="research"), expected_manifest_hash=recorded)
    reconstructed = dataset(full(), mode="reconstructed")
    shifted = tuple(
        ReplayRecord.model_validate(
            r.model_dump()
            | {
                "available_at": r.available_at + LAG,
                "bar": r.bar.model_dump() | {"available_at": r.available_at + LAG}
                if r.bar
                else None,
            }
        )
        for r in reconstructed.records
    )
    with pytest.raises(DatasetRefused, match="departs from its assumption"):
        verify_dataset(Dataset(reconstructed.manifest, shifted))


def test_daily_aggregation_and_features_follow_the_dataset_anchor() -> None:
    hour = SeriesRef(venue="binance", market="spot", symbol="BTC/USDT", timeframe="1h")
    start = datetime(2026, 3, 2, 7, tzinfo=UTC)  # windows anchored at 07:00, not midnight
    rows = []
    for i in range(48):
        row = candle(hour, 0, 100 + i)
        opened = start + timedelta(hours=i)
        row = OHLCVCandleV3.model_validate(
            row.model_dump()
            | {
                "key": row.key.model_dump() | {"open_time": opened},
                "end_time": opened + timedelta(hours=1),
                "available_at": opened + timedelta(hours=1) + LAG,
                "provenance": row.provenance.model_dump()
                | {"collected_at": opened + timedelta(hours=1) + LAG},
            }
        )
        rows.append(StoredRevision(row, row.available_at, "qualified", False, 0))
    definition = spec(universe=(hour,), start=start, end=start + timedelta(hours=48))
    run = replay(build_dataset(definition, {hour: (rows, [])}))
    run.advance_to(start + timedelta(hours=48, seconds=2))
    days = run.view().aggregate(hour, timedelta(days=1))
    assert [d.open_at for d in days] == [start, start + timedelta(days=1)]
