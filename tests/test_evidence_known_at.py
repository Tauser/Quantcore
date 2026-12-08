"""Synthetic checks for ``known_at`` in the evidence contract (B4 of the F3.6, 05.1)."""

from datetime import timedelta

import pytest
from pydantic import ValidationError

from quantcore.intelligence import flow_trades, regime_trend
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.fusion import fuse
from quantcore.strategy.catalog import TrendFollowing, standard_evidence
from tests.test_intelligence_fusion import STEP as FUSION_STEP
from tests.test_intelligence_fusion import T, bullish, ev, request
from tests.test_strategy_engine import SERIES, STEP, context, cutoff, uptrend

pytestmark = pytest.mark.synthetic


def known(item: MarketEvidence, at: object, **update: object) -> MarketEvidence:
    return MarketEvidence.model_validate(item.model_dump() | {"known_at": at} | update)


def test_known_at_cannot_precede_the_cutoff_and_is_not_content() -> None:
    item = ev(regime_trend.TREND, "uptrend")
    with pytest.raises(ValidationError, match="known before its cutoff"):
        known(item, T - timedelta(seconds=1))
    later = known(item, T + timedelta(hours=1))
    assert later.fingerprint() == item.fingerprint()
    assert item.knowledge_time == T and later.knowledge_time == T + timedelta(hours=1)
    assert not later.visible_at(T) and later.visible_at(T + timedelta(hours=1))


def test_fusion_ignores_a_reissue_known_after_the_cutoff() -> None:
    base = [known(item, T) for item in bullish()]
    reissue = known(ev(flow_trades.PRESSURE, "sell_persistent"), T + timedelta(minutes=1))
    reference = fuse(request(), base)
    report = fuse(request(), [*base, reissue])
    assert report.fingerprint() == reference.fingerprint()
    later = fuse(request(as_of=T + timedelta(minutes=1)), [*base, reissue])
    btc = later.assessment("BTC")
    assert "conflicting_versions" not in btc.abstention
    assert any(d.reason == "revised" for d in btc.discarded)


def test_fusion_revision_known_later_wins_and_ties_stay_conflicts() -> None:
    late = T + timedelta(seconds=30)
    base = [known(item, T) for item in bullish()]
    revised = known(ev(flow_trades.PRESSURE, "sell_persistent"), late)
    report = fuse(request(as_of=late), [*base, revised]).assessment("BTC")
    used = {d.fingerprint for d in report.discarded if d.reason == "revised"}
    assert used == {base[2].fingerprint()}
    tie = known(ev(flow_trades.PRESSURE, "sell_persistent"), T)
    conflict = fuse(request(as_of=late), [*base, tie]).assessment("BTC")
    assert "conflicting_versions" in conflict.abstention


def test_legacy_evidence_without_known_at_keeps_the_v1_behaviour() -> None:
    items = [*bullish(), ev(flow_trades.PRESSURE, "sell_persistent")]
    assert "conflicting_versions" in fuse(request(), items).assessment("BTC").abstention


def _trend(path: object, moment: object) -> tuple[MarketEvidence, list[MarketEvidence]]:
    evidence = standard_evidence(path, SERIES, STEP, moment)  # type: ignore[arg-type]
    trend = next(item for item in evidence if item.method == regime_trend.TREND.name)
    others = [item for item in evidence if item is not trend]
    return trend, others


def test_strategy_selects_by_knowledge_time() -> None:
    path = uptrend()
    moment = cutoff(path)
    trend, others = _trend(path, moment)
    variant = known(trend, moment + timedelta(seconds=40), explanation="recomputed later")
    original = known(trend, moment)
    strategy = TrendFollowing()

    def chosen(evidence: list[MarketEvidence], as_of: object) -> set[str]:
        decision = strategy.evaluate(
            context(path, as_of=as_of, evidence=tuple(evidence))  # type: ignore[arg-type]
        )
        return {ref.fingerprint for ref in decision.evidence if ref.method == trend.method}

    assert chosen([*others, original, variant], moment) == {original.fingerprint()}
    later = moment + timedelta(seconds=50)
    assert chosen([*others, original, variant], later) == {variant.fingerprint()}
    tie = known(variant, moment)
    decision = strategy.evaluate(context(path, as_of=later, evidence=(*others, original, tie)))
    assert decision.status == "abstained"
    assert any(code.startswith("evidence_conflicting_versions") for code in decision.reason_codes)
    unseen = strategy.evaluate(
        context(path, evidence=(*others, known(trend, moment + timedelta(seconds=1))))
    )
    assert any(code.startswith("evidence_missing") for code in unseen.reason_codes)


def test_reverted_revision_resolves_the_same_in_fusion_and_strategy() -> None:
    base = [known(item, T) for item in bullish()]
    a = base[2]
    b = known(ev(flow_trades.PRESSURE, "sell_persistent"), T + timedelta(seconds=10))
    again = known(a, T + timedelta(seconds=20))
    cut = T + timedelta(seconds=30)
    reverted = fuse(request(as_of=cut), [*base, b, again]).assessment("BTC")
    plain = fuse(request(as_of=cut), base).assessment("BTC")
    assert reverted.status == plain.status
    assert {d.fingerprint for d in reverted.discarded if d.reason == "revised"} == {b.fingerprint()}
    path = uptrend()
    moment = cutoff(path)
    trend, others = _trend(path, moment)
    variant = known(trend, moment + timedelta(seconds=10), explanation="revised")
    back = known(trend, moment + timedelta(seconds=20))
    decision = TrendFollowing().evaluate(
        context(
            path,
            as_of=moment + timedelta(seconds=30),
            evidence=(*others, known(trend, moment), variant, back),
        )
    )
    chosen = {ref.fingerprint for ref in decision.evidence if ref.method == trend.method}
    assert chosen == {trend.fingerprint()}


def test_late_revision_of_an_older_cutoff_does_not_displace_a_newer_one() -> None:
    newer = [known(item, T) for item in bullish()]
    older_rev = known(
        ev(flow_trades.PRESSURE, "sell_persistent", as_of=T - FUSION_STEP), T + timedelta(minutes=1)
    )
    report = fuse(request(as_of=T + timedelta(minutes=1)), [*newer, older_rev])
    btc = report.assessment("BTC")
    assert "conflicting_versions" not in btc.abstention
    assert any(d.reason == "superseded" and d.as_of == T - FUSION_STEP for d in btc.discarded)
