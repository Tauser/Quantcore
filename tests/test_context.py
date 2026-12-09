"""Synthetic controlled cases for the F8.5 contextual fusion, adapters and the EH-04 study."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

import pytest

from quantcore.context.adapters import (
    chain_evidence,
    macro_evidence,
    market_evidence,
    news_evidence,
    upcoming_events,
)
from quantcore.context.fusion import (
    DEFAULT_WEIGHTS,
    ContextAssessment,
    Evidence,
    Upcoming,
    assess,
    freeze_weights,
    rank,
)
from quantcore.eventstudy.contracts import freeze
from quantcore.eventstudy.studies import (
    EXTENSIONS,
    Windows,
    eh04_protocols,
    events_from_macro,
)
from quantcore.macro.contracts import Observation
from quantcore.macro.pit import MacroEvent, macro_events
from quantcore.macro.store import MacroStore
from quantcore.news.events import NewsEvent

pytestmark = pytest.mark.synthetic

T = datetime(2026, 12, 9, 12, tzinfo=UTC)
H = timedelta(days=1)
FROZEN = freeze_weights(DEFAULT_WEIGHTS, T - timedelta(days=30))


def ev(
    family: str, name: str, direction: str, population: str | None = None, at: datetime = T
) -> Evidence:
    return Evidence.model_validate(
        {
            "family": family,
            "name": name,
            "population": population or name,
            "direction": direction,
            "reference": f"ref:{name}",
            "known_at": at - timedelta(hours=1),
            "rule": "declared",
        }
    )


def run(
    evidence: list[Evidence], upcoming: list[Upcoming] | None = None, asset: str = "BTC"
) -> ContextAssessment:
    return assess(asset, T, H, evidence, upcoming or [], FROZEN)


# --- frozen weights ---------------------------------------------------------------------------


def test_weights_are_frozen_by_hash_and_refused_when_they_postdate_the_evaluation() -> None:
    assert FROZEN.weights and sum(w for _, w in FROZEN.weights) == 1
    with pytest.raises(ValueError, match="altered"):
        FROZEN.model_copy(
            update={"weights": (("market", D("0.4")),) + FROZEN.weights[1:]}
        ).model_validate(
            {
                **FROZEN.model_dump(),
                "weights": (
                    ("macro", D("0.5")),
                    ("market", D("0.2")),
                    ("news", D("0.2")),
                    ("chain", D("0.1")),
                ),
            }
        )
    with pytest.raises(ValueError, match="sum to one"):
        freeze_weights({"market": D("0.5"), "macro": D("0.5"), "news": D("0.5"), "chain": D(0)}, T)
    with pytest.raises(ValueError, match="every family"):
        freeze_weights({"market": D(1)}, T)
    late = freeze_weights(DEFAULT_WEIGHTS, T + timedelta(days=1))
    with pytest.raises(ValueError, match="not out of sample"):
        assess("BTC", T, H, [], [], late, evaluation_start=T)
    assess("BTC", T, H, [], [], FROZEN, evaluation_start=T)  # frozen before: allowed


# --- fusion ---------------------------------------------------------------------------------------


def test_the_fusion_reads_families_with_frozen_weights_and_names_what_is_missing() -> None:
    a = run(
        [
            ev("market", "fusion", "favorable"),
            ev("macro", "m1", "favorable", "topic-a"),
            ev("macro", "m2", "unfavorable", "topic-b"),
        ]
    )
    assert (
        a.reading == "favorable"
        and a.covered == ("market", "macro")
        and a.missing == ("chain", "news")
    )
    market = next(f for f in a.families if f.family == "market")
    macro = next(f for f in a.families if f.family == "macro")
    assert market.score == D(1) and macro.score == D(0)
    assert a.score == (D("0.4") * 1 + D("0.3") * 0) / D("0.7")
    assert a.weights_digest == FROZEN.digest and "not a probability" in a.note
    assert a.favorable == ("market:fusion", "macro:m1") and a.unfavorable == ("macro:m2",)


def test_one_population_casts_one_vote_so_duplicates_and_proxies_never_add_up() -> None:
    a = run(
        [
            ev("macro", "treasury-2y", "unfavorable", "yields"),
            ev("macro", "treasury-10y", "unfavorable", "yields"),  # same population: one vote
            ev("macro", "sp500", "favorable", "equity"),
            ev("market", "fusion", "favorable"),
        ]
    )
    macro = next(f for f in a.families if f.family == "macro")
    assert (macro.favorable, macro.unfavorable, macro.populations) == (1, 1, 2)
    assert a.discarded == ("duplicate_population:treasury-2y",)  # the first by name is kept: 10y


def test_the_future_is_discarded_and_too_little_coverage_abstains_with_reasons() -> None:
    future = ev("macro", "late", "favorable")
    future = future.model_copy(update={"known_at": T + timedelta(hours=1)})
    a = run([future, ev("market", "fusion", "favorable")])
    assert (
        a.reading == "abstained" and a.score is None and a.abstention == ("insufficient_families",)
    )
    assert a.discarded == ("future:late",) and a.missing == ("macro", "chain", "news")
    neutral = run([ev("chain", "halving", "neutral"), ev("news", "n", "neutral")])
    assert neutral.reading == "abstained" and "no_directional_evidence" in neutral.abstention
    assert run([]).abstention == ("insufficient_families", "no_directional_evidence")


def test_families_that_disagree_are_reported_not_averaged_away() -> None:
    a = run(
        [
            ev("market", "fusion", "unfavorable"),
            ev("macro", "m", "favorable"),
            ev("news", "n", "favorable"),
        ]
    )
    assert a.contradictions == (
        "market and macro point opposite ways",
        "market and news point opposite ways",
    )
    assert a.reading in ("favorable", "neutral", "unfavorable")
    mild = run(
        [
            ev("market", "a", "favorable"),
            ev("market", "b", "unfavorable", "b-pop"),
            ev("macro", "m", "unfavorable"),
        ]
    )
    assert mild.contradictions == ()  # a family at score 0 does not contradict


def test_event_risk_uses_only_events_listed_before_the_cutoff_inside_the_horizon() -> None:
    upcoming = [
        Upcoming(
            name="release:payroll",
            at=T + timedelta(hours=5),
            kind="release",
            known_at=T - timedelta(days=2),
        ),
        Upcoming(
            name="release:cpi",
            at=T + timedelta(days=3),
            kind="release",
            known_at=T - timedelta(days=2),
        ),
        Upcoming(
            name="release:secret",
            at=T + timedelta(hours=2),
            kind="release",
            known_at=T + timedelta(hours=1),
        ),
    ]
    a = run([ev("market", "f", "favorable"), ev("macro", "m", "favorable")], upcoming)
    assert a.event_risk == "elevated" and a.upcoming == (
        f"release:payroll@{(T + timedelta(hours=5)).isoformat()}",
    )
    assert run([ev("market", "f", "favorable"), ev("macro", "m", "favorable")]).event_risk == "none"


def test_ranking_needs_comparable_coverage_and_abstentions_are_not_ranked() -> None:
    both = [ev("market", "f", "favorable"), ev("macro", "m", "favorable")]
    weaker = [ev("market", "f", "favorable"), ev("macro", "m", "unfavorable")]
    a, b = run(both, asset="AAA"), run(weaker, asset="BBB")
    c = run([ev("market", "f", "favorable"), ev("news", "n", "favorable")], asset="CCC")
    d = run([], asset="DDD")
    table = dict((asset, (pos, why)) for asset, pos, why in rank([a, b, c, d]))
    assert table["AAA"] == (1, "ranked") and table["BBB"] == (2, "ranked")
    assert table["CCC"] == (None, "not_comparable:no_peer_with_same_coverage") and table["DDD"] == (
        None,
        "abstained",
    )
    assert rank([d]) == [("DDD", None, "abstained")]


# --- adapters ---------------------------------------------------------------


def test_macro_evidence_follows_declared_signs_votes_by_topic_and_lists_misses(
    tmp_path: Path,
) -> None:
    store = MacroStore(tmp_path / "macro.sqlite3")

    def series(series_id: str, first: str, second: str) -> None:
        store.add(
            [
                Observation(
                    series_id=series_id,
                    period=date(2026, 9, 1),
                    value=D(first),
                    realtime_start=date(2026, 10, 2),
                    realtime_end=date(9999, 12, 31),
                ),
                Observation(
                    series_id=series_id,
                    period=date(2026, 10, 1),
                    value=D(second),
                    realtime_start=date(2026, 11, 5),
                    realtime_end=date(9999, 12, 31),
                ),
            ],
            T,
        )

    series("DGS10", "4.0", "4.5")  # yields up: unfavorable by convention
    series("SP500", "5000", "5200")  # equities up: favorable
    series("UNRATE", "4.0", "4.2")  # ambiguous: neutral
    evidence, missing = macro_evidence(store, T)
    by_name = {e.name: e for e in evidence}
    assert (
        by_name["treasury-10y"].direction == "unfavorable"
        and by_name["sp500-close"].direction == "favorable"
    )
    assert (
        by_name["unemployment-rate"].direction == "neutral"
        and "unvalidated" in by_name["sp500-close"].rule
    )
    assert (
        "treasury-2y" in missing and "policy-rate-effective" in missing
    )  # not stored: absent, not filled
    early, _ = macro_evidence(store, datetime(2026, 11, 1, tzinfo=UTC))
    assert early == []  # before the second vintage there is no change to read
    assert by_name["sp500-close"].known_at == datetime(2026, 11, 6, tzinfo=UTC)
    store.close()


def test_chain_news_and_market_adapters_never_claim_more_than_they_have() -> None:
    (chain,) = chain_evidence(979_436, T)
    assert chain.direction == "neutral" and "context only" in chain.rule
    events = [
        NewsEvent(
            event_id="n1",
            instant=T,
            published_at=None,
            kind="primary_statement",
            event_types=("insolvency",),
            assets=(),
            confidence="high",
            independent_sources=1,
            disputed=False,
            republications=0,
        ),
        NewsEvent(
            event_id="n2",
            instant=T,
            published_at=None,
            kind="unconfirmed_claim",
            event_types=("insolvency",),
            assets=(),
            confidence="low",
            independent_sources=1,
            disputed=False,
            republications=0,
        ),
        NewsEvent(
            event_id="n3",
            instant=T,
            published_at=None,
            kind="verified_news",
            event_types=("regulation",),
            assets=(),
            confidence="medium",
            independent_sources=2,
            disputed=True,
            republications=1,
        ),
        NewsEvent(
            event_id="n4",
            instant=T,
            published_at=None,
            kind="verified_news",
            event_types=("regulation",),
            assets=(),
            confidence="medium",
            independent_sources=2,
            disputed=False,
            republications=1,
        ),
    ]
    evidence, set_aside = news_evidence(events)
    assert {e.name: e.direction for e in evidence} == {"n1": "unfavorable", "n4": "neutral"}
    assert set_aside == ["unconfirmed_claim:n2", "verified_news:disputed:n3"]
    assert market_evidence(None, T) == []


def test_upcoming_events_include_only_dates_listed_before_the_cutoff(tmp_path: Path) -> None:
    store = MacroStore(tmp_path / "macro.sqlite3")
    store.add_release_dates(50, [date(2026, 12, 10)], T - timedelta(days=20))  # listed in advance
    store.add_release_dates(50, [date(2026, 12, 9)], T + timedelta(days=1))  # learned afterwards
    items = upcoming_events(store, {50: "employment"}, T, timedelta(days=2))
    assert [(u.name, u.at.date()) for u in items] == [("release:employment", date(2026, 12, 10))]
    near = upcoming_events(store, {}, T, timedelta(days=2), tip_height=1_049_990)
    assert [u.name for u in near] == ["halving(estimated)"]
    store.close()


# --- EH-04 ------------------------------------------------------------------


def test_eh04_is_preregistered_without_a_consensus_and_events_carry_the_declared_premise() -> None:
    windows = Windows(T - timedelta(days=20), timedelta(days=1), T - timedelta(days=19), T)
    (protocol,) = eh04_protocols(("BTC/USDT",), windows)
    assert (
        protocol.protocol_id == "EH-04.macro-release-volatility"
        and protocol.exposure == "macro_release"
    )
    freeze(protocol, T - timedelta(days=19))
    rows = [
        Observation(
            series_id="PAYEMS",
            period=date(2026, 10, 1),
            value=D(100),
            realtime_start=date(2026, 11, 6),
            realtime_end=date(9999, 12, 31),
        ),
        Observation(
            series_id="PAYEMS",
            period=date(2026, 11, 1),
            value=D(110),
            realtime_start=date(2026, 12, 4),
            realtime_end=date(9999, 12, 31),
        ),
    ]
    macro: list[MacroEvent] = macro_events(rows, T, series_id="PAYEMS")
    study = events_from_macro(
        [type("E", (), {"series_id": "PAYEMS", "vintage": date(2026, 12, 4)})()],
        keys=("BTC/USDT", "ETH/USDT"),
        exposure="macro_release",
        release_time=time(8, 30),
        zone="America/New_York",
    )
    assert [e.key for e in study] == ["BTC/USDT", "ETH/USDT"] and len(macro) == 2
    assert study[0].event_time == datetime(
        2026, 12, 4, 13, 30, tzinfo=UTC
    )  # 08:30 EST is 13:30 UTC
    assert study[0].known_at == study[0].event_time and "assumed_time" in study[0].reference
    assert "retrospective" in study[0].reference


def test_every_f8_hypothesis_has_a_verdict_and_a_reason_for_its_status() -> None:
    by_id = {e.hypothesis_id: e for e in EXTENSIONS}
    assert by_id["EH-04"].status == "protocol_ready_exploratory"
    for blocked in ("EH-01", "EH-02", "EH-06"):
        assert by_id[blocked].status.startswith("not_assessable") and by_id[blocked].reason
    assert "no consensus" in by_id["EH-04"].reason


def test_a_release_on_the_same_day_counts_as_event_risk(tmp_path: Path) -> None:
    store = MacroStore(tmp_path / "macro.sqlite3")
    store.add_release_dates(
        50, [date(2026, 12, 9)], T - timedelta(days=20)
    )  # today, 08:30 ET already past
    items = upcoming_events(store, {50: "employment"}, T, timedelta(hours=6))
    a = run([ev("market", "f", "favorable"), ev("macro", "m", "favorable")], items)
    assert a.event_risk == "elevated" and a.upcoming  # the whole UTC day is inside the window
    far = upcoming_events(store, {50: "employment"}, T + timedelta(days=2), timedelta(hours=6))
    assert far == []  # a past date is no longer upcoming
    store.close()


def test_zero_weights_populations_that_disagree_and_zones_are_handled() -> None:
    only_macro_weighted = freeze_weights(
        {"market": D(1), "macro": D(0), "news": D(0), "chain": D(0)}, T - timedelta(days=1)
    )
    a = assess(
        "BTC",
        T,
        H,
        [ev("macro", "m", "favorable"), ev("chain", "c", "neutral")],
        [],
        only_macro_weighted,
    )
    assert a.reading == "abstained" and "no_weighted_directional_evidence" in a.abstention
    split = run(
        [
            ev("macro", "a", "unfavorable", "topic"),
            ev("macro", "b", "favorable", "topic"),
            ev("market", "f", "favorable"),
        ]
    )
    macro = next(f for f in split.families if f.family == "macro")
    assert macro.score is None and macro.neutral == 1  # disagreement inside a population: no vote
    assert "conflict_in_population:topic" in split.discarded
    zone = timezone(timedelta(hours=-3))
    assert (
        freeze_weights(DEFAULT_WEIGHTS, datetime(2026, 12, 1, tzinfo=zone)).frozen_at.tzinfo
        is not None
    )


def test_ranking_does_not_depend_on_input_order_and_ties_share_a_rank() -> None:
    a = run([ev("market", "f", "favorable"), ev("macro", "m", "favorable")], asset="AAA")
    b = run([ev("market", "f", "favorable"), ev("macro", "m", "unfavorable")], asset="BBB")
    c = run(
        [
            ev("market", "f", "favorable"),
            ev("macro", "m", "favorable"),
            ev("news", "n", "favorable"),
        ],
        asset="CCC",
    )
    twin = run([ev("market", "f", "favorable"), ev("macro", "m", "favorable")], asset="ZZZ")
    first = dict((x, (p, w)) for x, p, w in rank([a, b, c, twin]))
    second = dict((x, (p, w)) for x, p, w in rank([twin, c, b, a]))
    assert first == second
    assert (
        first["AAA"] == (1, "ranked")
        and first["ZZZ"] == (1, "ranked")
        and first["BBB"] == (3, "ranked")
    )
    assert first["CCC"][1] == "not_comparable:no_peer_with_same_coverage"
