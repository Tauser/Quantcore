"""Synthetic labeled cases for the F3.6 Market Fusion (MI-09)."""

import decimal
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from quantcore.intelligence import (
    anomaly_candles,
    anomaly_flow,
    cross_venue,
    derivatives_positioning,
    derivatives_stress,
    flow_book,
    flow_external,
    flow_trades,
    regime_levels,
    regime_mtf,
    regime_trend,
    regime_volatility,
    session_metrics,
)
from quantcore.intelligence.engine import Method
from quantcore.intelligence.evidence import EvidenceInput, MarketEvidence
from quantcore.intelligence.flow_external import external_flow_evidence
from quantcore.intelligence.fusion import (
    FusionMethodology,
    FusionReport,
    FusionRequest,
    UniverseMember,
    fuse,
)
from quantcore.intelligence.fusion_dependence import factor_dependence, fusion_sensitivity
from quantcore.intelligence.fusion_rules import RULE_INDEX, RULES, method_states
from quantcore.intelligence.market_calendar import ScheduledEvent
from quantcore.quantitative.contracts import SeriesId

pytestmark = pytest.mark.synthetic

T = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)
TREND = regime_trend.TREND
MOMENTUM = regime_trend.MOMENTUM
PRESSURE = flow_trades.PRESSURE
DEPTH = flow_book.DEPTH
DIVERGENCE = regime_levels.DIVERGENCE
VOLATILITY = regime_volatility.VOLATILITY
UNIVERSE = (
    UniverseMember(asset="BTC", instruments=("BTC/USDT", "BTCUSDT", "BTC")),
    UniverseMember(asset="ETH", instruments=("ETH/USDT", "ETHUSDT", "ETH")),
    UniverseMember(asset="SOL", instruments=("SOL/USDT",)),
)
SOURCES = {
    "trend": "candles",
    "momentum": "candles",
    "breakout": "candles",
    "divergence": "candles",
    "volatility": "candles",
    "flow": "trades",
    "liquidity": "book",
}


def ev(
    method: Method,
    state: str,
    *,
    instrument: str = "BTC/USDT",
    as_of: datetime = T,
    step: timedelta = STEP,
    source: str | None = None,
    venue: str = "binance",
    bars: int = 12,
    valid_bars: int = 2,
    parameters: tuple[tuple[str, str], ...] = (),
    quality: str = "valid",
    contradictions: tuple[str, ...] = (),
) -> MarketEvidence:
    series = SeriesId(
        venue=venue,
        market="spot",
        instrument=instrument,
        source=source or SOURCES.get(method.family, method.family),
        dataset="synthetic",
        version="1",
        unit="USDT",
    )
    item = EvidenceInput(
        series=series,
        step=step,
        window_start=as_of - step * bars,
        window_end=as_of,
        available_at=as_of,
        count=bars,
    )
    valid = quality == "valid"
    return MarketEvidence.model_validate(
        {
            "family": method.family,
            "method": method.name,
            "method_version": method.version,
            "instrument": instrument,
            "market": "spot",
            "horizon": step,
            "as_of": as_of,
            "available_at": as_of if valid else None,
            "valid_until": as_of + step * valid_bars if valid else None,
            "inputs": (item,),
            "parameters": parameters,
            "quality": quality,
            "state": state if valid else "unknown",
            "contradictions": contradictions,
            "references": (f"ref:{method.name}:{instrument}:{as_of.isoformat()}",),
            "explanation": "synthetic",
        }
    )


def request(**overrides: object) -> FusionRequest:
    base: dict[str, object] = {
        "as_of": T,
        "market": "spot",
        "horizon": STEP,
        "universe": UNIVERSE,
        "events_covered_until": T + timedelta(days=1),
    }
    return FusionRequest.model_validate({**base, **overrides})


def bullish(instrument: str = "BTC/USDT", as_of: datetime = T) -> list[MarketEvidence]:
    return [
        ev(TREND, "uptrend", instrument=instrument, as_of=as_of),
        ev(MOMENTUM, "positive", instrument=instrument, as_of=as_of),
        ev(PRESSURE, "buy_persistent", instrument=instrument, as_of=as_of),
        ev(DEPTH, "bid_heavy", instrument=instrument, as_of=as_of),
        ev(VOLATILITY, "normal", instrument=instrument, as_of=as_of),
        ev(flow_book.RESILIENCE, "resilient", instrument=instrument, as_of=as_of),
    ]


def outcome(report: FusionReport) -> object:
    return report.ranking, [
        (a.asset, a.status, a.direction_index, a.abstention) for a in report.assessments
    ]


def test_rules_cover_every_declared_state_vocabulary() -> None:
    methods = [
        regime_trend.TREND,
        regime_trend.MOMENTUM,
        regime_levels.LEVELS,
        regime_levels.BREAKOUT,
        regime_levels.DIVERGENCE,
        regime_volatility.VOLATILITY,
        flow_trades.PRESSURE,
        flow_trades.ABSORPTION,
        flow_trades.SWEEP,
        flow_trades.ACCUMULATION,
        flow_trades.SPOT_FUTURES,
        flow_book.DEPTH,
        flow_book.RESILIENCE,
        flow_external.LIQUIDATIONS,
        derivatives_positioning.FUNDING,
        derivatives_positioning.PREMIUM,
        derivatives_positioning.POSITIONING,
        derivatives_positioning.DIVERGENCE,
        derivatives_positioning.EXTREME,
        derivatives_positioning.LEVERAGE,
        derivatives_positioning.SHIFT,
        derivatives_stress.FRAGILITY,
        derivatives_stress.SQUEEZE,
        anomaly_candles.SPIKE,
        anomaly_candles.STOP_HUNT,
        anomaly_candles.FAIR_VALUE_GAP,
        anomaly_flow.TRANSIENT,
        anomaly_flow.ADD_CANCEL,
        anomaly_flow.MIRROR,
        cross_venue.CROSS_VENUE,
        cross_venue.VOLUME_SHARE,
        session_metrics.SESSION_ACTIVITY,
    ]
    for method in methods:
        rule = RULE_INDEX[(method.family, method.name, method.version)]
        assert method_states(rule) == method.states, method.name
    mtf = RULE_INDEX[("multi_timeframe", regime_mtf.METHOD, regime_mtf.VERSION)]
    assert method_states(mtf) == regime_mtf.STATES
    assert len(RULES) == len(methods) + 1 + 4 + 2


def test_aligned_evidence_is_ranked_with_ordinal_scenarios() -> None:
    report = fuse(request(), bullish())
    btc = report.assessment("BTC")
    assert btc.status == "ranked" and btc.rank == 1 and report.ranking == ("BTC",)
    assert btc.independent_sources == 3
    assert btc.direction_index is not None and round(btc.direction_index, 6) == D("83.333333")
    assert btc.favorable == ("book_imbalance", "order_flow", "price_trend")
    assert btc.coverage == D("0.75") and "direction_factor:price_reversal" in btc.missing
    assert sum(s.support for s in btc.scenarios) == 100
    assert btc.scenarios[0].name == "up"
    assert btc.risk("market") == "low" and btc.risk("event") == "low"
    assert btc.valid_until == T + STEP * 2
    assert any(text.startswith("inputs_expire_at") for text in btc.invalidation)
    assert any("not probabilities" in note for note in report.notes)
    eth = report.assessment("ETH")
    assert eth.status == "abstained" and "insufficient_coverage" in eth.abstention


def test_exact_republication_does_not_change_the_report() -> None:
    base = bullish()
    once = fuse(request(), base)
    thrice = fuse(request(), base + base + [base[2]])
    assert thrice.fingerprint() == once.fingerprint()


def test_input_order_and_replay_are_deterministic() -> None:
    items = bullish() + bullish("ETH/USDT")
    reference = fuse(request(), items).fingerprint()
    for seed in range(5):
        shuffled = items[:]
        random.Random(seed).shuffle(shuffled)
        assert fuse(request(), shuffled).fingerprint() == reference
    changed = request(methodology=FusionMethodology(version="1-test"))
    assert fuse(changed, items).fingerprint() != reference


def test_correlated_proxies_share_one_vote() -> None:
    base = bullish()
    proxy = ev(TREND, "uptrend", parameters=(("adx", "20"),))
    report = fuse(request(), [*base, proxy])
    btc = report.assessment("BTC")
    trend = next(f for f in btc.factors if f.factor == "price_trend")
    assert trend.clusters == 1 and len(trend.evidence) == 3
    assert btc.direction_index == fuse(request(), base).assessment("BTC").direction_index
    against = ev(TREND, "downtrend", parameters=(("adx", "30"),))
    mixed = fuse(request(), [*base, against]).assessment("BTC")
    trend = next(f for f in mixed.factors if f.factor == "price_trend")
    assert trend.clusters == 1 and trend.score == D("0.5")
    assert "price_trend:opposite_readings" in mixed.contradictions
    independent = ev(TREND, "downtrend", venue="okx")
    split = fuse(request(), [*base, independent]).assessment("BTC")
    trend = next(f for f in split.factors if f.factor == "price_trend")
    assert trend.clusters == 2 and trend.score == 0


def test_later_revisions_do_not_change_a_historical_cutoff() -> None:
    base = bullish()
    report = fuse(request(), base)
    later = [
        ev(TREND, "downtrend", as_of=T + STEP),
        ev(PRESSURE, "sell_persistent", as_of=T + STEP),
    ]
    assert fuse(request(), base + later).fingerprint() == report.fingerprint()
    newer = fuse(request(as_of=T + STEP), base + later).assessment("BTC")
    assert newer.direction_index is not None and newer.direction_index < 0
    assert {d.reason for d in newer.discarded} == {"superseded"}


def test_material_contradiction_abstains_and_stays_visible() -> None:
    items = [
        ev(TREND, "uptrend"),
        ev(PRESSURE, "sell_persistent"),
        ev(VOLATILITY, "normal"),
        ev(flow_book.RESILIENCE, "resilient"),
    ]
    btc = fuse(request(), items).assessment("BTC")
    assert btc.status == "abstained" and "material_conflict" in btc.abstention
    assert btc.conflict == 1 and btc.direction_index == 0
    assert btc.favorable == ("price_trend",) and btc.unfavorable == ("order_flow",)


def test_stale_and_missing_inputs_are_explicit() -> None:
    old = T - STEP * 3
    items = [
        ev(TREND, "uptrend"),
        ev(PRESSURE, "buy_persistent", as_of=old),
        ev(DEPTH, "unknown", quality="gap"),
        external_flow_evidence("etf_flows", instrument="BTC", as_of=T, horizon=STEP),
    ]
    btc = fuse(request(), items).assessment("BTC")
    assert btc.status == "abstained"
    assert "insufficient_coverage" in btc.abstention
    assert "stale_input:order_flow" in btc.abstention
    assert {d.reason for d in btc.discarded} == {"stale"}
    assert "flow-pressure@300s:stale" in btc.missing
    assert "book-depth-imbalance@300s:gap" in btc.missing
    assert "external-etf-flows@300s:unavailable" in btc.missing
    assert "risk:market" in btc.missing and "risk:liquidity" in btc.missing
    assert btc.risk("quality") == "high"


def test_conflicting_versions_at_one_cutoff_abstain() -> None:
    items = [*bullish(), ev(PRESSURE, "sell_persistent")]
    btc = fuse(request(), items).assessment("BTC")
    assert "conflicting_versions" in btc.abstention
    assert "conflicting_versions:flow-pressure@300s" in btc.contradictions
    assert sum(1 for d in btc.discarded if d.reason == "conflicting_versions") == 2


def test_risk_limits_block_the_ranking() -> None:
    items = [*bullish()[:-2], ev(VOLATILITY, "high"), ev(flow_book.RESILIENCE, "resilient")]
    btc = fuse(request(), items).assessment("BTC")
    assert btc.status == "abstained" and btc.abstention == ("risk_limit:market",)
    spike = [*bullish(), ev(anomaly_candles.SPIKE, "price_spike_up", source="candles")]
    assert fuse(request(), spike).assessment("BTC").status == "ranked"
    strict = request(methodology=FusionMethodology(blocking_risk="elevated"))
    blocked = fuse(strict, spike).assessment("BTC")
    assert "risk_limit:market" in blocked.abstention


def test_fragility_and_cross_venue_risks() -> None:
    items = [
        *bullish()[:-1],
        ev(flow_book.RESILIENCE, "recovering"),
        ev(derivatives_stress.FRAGILITY, "long_side_fragile", instrument="BTCUSDT"),
        ev(cross_venue.CROSS_VENUE, "premium_anomaly", source="binance+okx"),
    ]
    btc = fuse(request(), items).assessment("BTC")
    assert btc.risk("liquidity") == "elevated" and btc.risk("market") == "elevated"
    assert btc.fragility == (
        "positioning-fragility@300s=long_side_fragile",
        "post-shock-resilience@300s=recovering",
    )
    assert btc.status == "ranked"


def test_scheduled_events_and_calendar_coverage() -> None:
    event = ScheduledEvent(
        event_id="XNYS:2026-03-02:regular:phase_open",
        exchange="XNYS",
        kind="phase_open",
        phase="regular",
        scheduled_at=T + timedelta(minutes=20),
        calendar="XNYS@v1",
        known_at=T - timedelta(days=30),
    )
    unknown = event.model_copy(update={"known_at": T + timedelta(minutes=1)})
    btc = fuse(request(events=(event,)), bullish()).assessment("BTC")
    assert btc.risk("event") == "elevated"
    assert "scheduled_event:XNYS:2026-03-02:regular:phase_open" in btc.invalidation
    hidden = fuse(request(events=(unknown,)), bullish()).assessment("BTC")
    assert hidden.risk("event") == "low"
    uncovered = fuse(request(events_covered_until=None), bullish()).assessment("BTC")
    assert uncovered.risk("event") == "unknown"
    assert "event_calendar:not_covered" in uncovered.missing


def test_ranking_compares_only_comparable_coverage() -> None:
    eth = [
        ev(TREND, "uptrend", instrument="ETH/USDT"),
        ev(PRESSURE, "buy_fragile", instrument="ETH/USDT"),
        ev(DEPTH, "balanced", instrument="ETH/USDT"),
        ev(VOLATILITY, "normal", instrument="ETH/USDT"),
        ev(flow_book.RESILIENCE, "resilient", instrument="ETH/USDT"),
    ]
    sol = [
        ev(TREND, "downtrend", instrument="SOL/USDT"),
        ev(MOMENTUM, "negative", instrument="SOL/USDT"),
        ev(DIVERGENCE, "bearish", instrument="SOL/USDT", bars=30, source="okx-candles"),
        ev(VOLATILITY, "low", instrument="SOL/USDT"),
    ]
    full = [
        ev(DIVERGENCE, "bullish", bars=30),
        ev(DIVERGENCE, "bullish", instrument="ETH/USDT", bars=30),
    ]
    report = fuse(request(), bullish() + eth + sol + full)
    assert report.ranking == ("BTC", "ETH")
    assert report.assessment("ETH").rank == 2
    sol_item = report.assessment("SOL")
    assert sol_item.status == "not_comparable" and sol_item.rank is None
    assert sol_item.abstention[0].startswith("coverage_not_comparable")
    loose = request(methodology=FusionMethodology(coverage_tolerance=D("0.5")))
    assert fuse(loose, bullish() + eth + sol + full).ranking == ("SOL", "BTC", "ETH")


def test_horizon_universe_and_mapping_checks() -> None:
    daily = ev(TREND, "uptrend", step=timedelta(days=1), bars=3)
    unknown = MarketEvidence.model_validate(
        {**ev(TREND, "uptrend").model_dump(), "method": "trend-new", "method_version": "9"}
    )
    other = ev(TREND, "uptrend", instrument="XRP/USDT")
    report = fuse(request(), [*bullish(), daily, unknown, other])
    reasons = {d.reason for d in report.assessment("BTC").discarded}
    assert reasons == {"horizon_incomparable", "unmapped_method"}
    assert [d.instrument for d in report.unassigned] == ["XRP/USDT"]
    combined = ev(flow_trades.SPOT_FUTURES, "spot_buy_futures_sell", instrument="BTC/USDT+BTCUSDT")
    btc = fuse(request(), [*bullish(), combined]).assessment("BTC")
    assert "order_flow:spot_futures_flow_divergent" in btc.contradictions


def test_one_observation_population_cannot_rank() -> None:
    items = [
        ev(TREND, "uptrend"),
        ev(DIVERGENCE, "bullish", bars=30),
        ev(VOLATILITY, "normal"),
        ev(flow_book.RESILIENCE, "resilient"),
    ]
    btc = fuse(request(), items).assessment("BTC")
    assert btc.independent_sources == 1 and btc.favorable == ("price_reversal", "price_trend")
    assert btc.abstention == ("single_observation_population",)
    relaxed = request(methodology=FusionMethodology(min_independent_sources=1))
    assert fuse(relaxed, items).ranking == ("BTC",)


def test_factor_concentration_and_methodology_validation() -> None:
    lone = request(methodology=FusionMethodology(min_direction_factors=1, min_coverage=D("0.25")))
    items = [ev(TREND, "uptrend"), ev(VOLATILITY, "normal"), ev(flow_book.RESILIENCE, "resilient")]
    assert "factor_concentration" in fuse(lone, items).assessment("BTC").abstention
    with pytest.raises(ValidationError):
        FusionMethodology(factor_weights=(("price_trend", D(1)),))
    with pytest.raises(ValidationError):
        FusionMethodology(max_factor_share=D(0))
    with pytest.raises(ValidationError):
        request(universe=(UNIVERSE[0], UniverseMember(asset="X", instruments=("BTC/USDT",))))


def test_parameter_sensitivity_is_recorded() -> None:
    items = [
        ev(TREND, "uptrend"),
        ev(PRESSURE, "sell_fragile"),
        ev(VOLATILITY, "normal"),
        ev(flow_book.RESILIENCE, "resilient"),
    ]
    report = fusion_sensitivity(
        lambda m: fuse(request(methodology=m), items),
        FusionMethodology(),
        {"conflict_threshold": [D("0.4"), D("0.6"), D(2)]},
    )
    assert report.base_ranking == ()
    states = [p.statuses for p in report.points]
    assert states[0] == report.base_statuses and states[2] is None
    assert report.points[1].ranking == ("BTC",)
    assert report.stability == D("0.5")
    with pytest.raises(ValueError):
        fusion_sensitivity(
            lambda m: fuse(request(methodology=m), items), FusionMethodology(), {"x": [1]}
        )


def test_factor_dependence_development_versus_holdout() -> None:
    reports = []
    for index in range(24):
        as_of = T + STEP * index
        up = index % 2 == 0
        flow_state = (
            ("buy_persistent" if up else "sell_persistent")
            if index < 12
            else ("sell_persistent" if up else "buy_persistent")
        )
        items = [
            ev(TREND, "uptrend" if up else "downtrend", as_of=as_of),
            ev(PRESSURE, flow_state, as_of=as_of),
            ev(DEPTH, "bid_heavy" if index % 3 else "ask_heavy", as_of=as_of),
        ]
        reports.append(fuse(request(as_of=as_of), items))
    found = {(d.left, d.right): d for d in factor_dependence(reports, T + STEP * 12)}
    pair = found[("order_flow", "price_trend")]
    assert pair.development == 1 and pair.holdout == -1
    assert pair.dependent and pair.stable is False
    assert pair.development_samples == 12 and pair.holdout_samples == 12
    with pytest.raises(ValueError):
        factor_dependence(reports, T, threshold=D(0))


def test_new_abstention_without_inputs_supersedes_an_older_reading() -> None:
    older = ev(PRESSURE, "buy_persistent", as_of=T - STEP, valid_bars=4)
    gap = MarketEvidence.model_validate(
        {**ev(PRESSURE, "unknown", quality="gap").model_dump(), "inputs": ()}
    )
    items = [*bullish()[:2], *bullish()[3:], older, gap]
    btc = fuse(request(), items).assessment("BTC")
    assert "order_flow" not in btc.favorable
    assert "flow-pressure@300s:gap" in btc.missing
    assert any(d.reason == "superseded" for d in btc.discarded)


def test_parallel_venues_are_separate_series_but_one_venue_is_replaced() -> None:
    binance = ev(TREND, "uptrend")
    entry = binance.inputs[0]
    okx_input = entry.model_copy(
        update={"series": entry.series.model_copy(update={"venue": "okx"})}
    )
    okx = MarketEvidence.model_validate({**binance.model_dump(), "inputs": (okx_input,)})
    btc = fuse(request(), [binance, okx, *bullish()[2:]]).assessment("BTC")
    assert not btc.discarded
    trend = next(f for f in btc.factors if f.factor == "price_trend")
    assert trend.clusters == 2
    spot = ev(flow_trades.SPOT_FUTURES, "aligned_buy", as_of=T - STEP, valid_bars=4)
    later = ev(flow_trades.SPOT_FUTURES, "spot_only", source="trades-spot-only")
    flow = fuse(request(), [*bullish()[:2], spot, later]).assessment("BTC")
    assert "order_flow" not in flow.favorable
    assert any(d.reason == "superseded" for d in flow.discarded)


def test_parameter_variants_of_one_method_count_once() -> None:
    base = [
        ev(TREND, "uptrend"),
        ev(MOMENTUM, "negative"),
        ev(PRESSURE, "buy_persistent"),
        ev(VOLATILITY, "normal"),
    ]
    reference = fuse(request(), base).assessment("BTC").direction_index
    variants = [ev(TREND, "uptrend", parameters=(("adx", str(n)),)) for n in range(8)]
    assert fuse(request(), base + variants).assessment("BTC").direction_index == reference


def test_global_decimal_context_does_not_change_the_report() -> None:
    items = [*bullish(), ev(DIVERGENCE, "bearish", bars=30)]
    reference = fuse(request(), items).fingerprint()
    with decimal.localcontext(decimal.Context(prec=6, rounding=decimal.ROUND_DOWN)):
        assert fuse(request(), items).fingerprint() == reference


def test_factor_without_reading_is_missing_and_markets_filter() -> None:
    items = [*bullish(), ev(DIVERGENCE, "none", bars=30)]
    btc = fuse(request(), items).assessment("BTC")
    assert btc.coverage == D("0.75")
    assert "direction_factor:price_reversal:no_reading" in btc.missing
    other = MarketEvidence.model_validate(
        {**ev(DIVERGENCE, "bullish").model_dump(), "market": "usd-m"}
    )
    report = fuse(request(markets=("spot",)), [*bullish(), other])
    assert [d.reason for d in report.unassigned] == ["outside_markets"]
    assert report.assessment("BTC").coverage == D("0.75")
    assert len(report.methodology_fingerprint) == 64
