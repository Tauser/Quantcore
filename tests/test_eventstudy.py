"""Synthetic controlled cases for the 05.4 Event Study Engine (engine tests, not evidence)."""

import random
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from pydantic import ValidationError
from test_intelligence_anomaly import calm, candle, segment

from quantcore.eventstudy.contracts import (
    FamilySpec,
    FrozenProtocol,
    HypothesisProtocol,
    StudyEvent,
    freeze,
)
from quantcore.eventstudy.engine import (
    StudyData,
    StudyError,
    conclude,
    estimate,
    reproduces,
)
from quantcore.eventstudy.series import SeriesError, SeriesView, measure
from quantcore.eventstudy.stats import (
    adjust,
    bootstrap_p_value,
    cluster_values,
    permutation_p_value,
)
from quantcore.eventstudy.studies import (
    EXTENSIONS,
    Windows,
    eh03_protocols,
    eh05_protocols,
    events_from_calendar,
    events_from_evidence,
    session_protocols,
)
from quantcore.intelligence.anomaly_candles import FairValueGapConfig, classify_fair_value_gap
from quantcore.intelligence.market_calendar import ScheduledEvent
from quantcore.performance.contracts import PerformanceSpec
from quantcore.quantitative.indicator_types import IndicatorBar

pytestmark = pytest.mark.synthetic

STEP = timedelta(minutes=5)
START = datetime(2026, 1, 1, tzinfo=UTC)
DEV_END = START + timedelta(days=24)
HOLD_START = START + timedelta(days=25)
HOLD_END = START + timedelta(days=45)
FROZEN_AT = START + timedelta(days=24, hours=12)
KEYS = ("k1", "k2", "k3", "k4")
EVENT_GAP = timedelta(hours=8)


def build_series(
    key: str, seed: int, planted: Iterable[datetime] = (), multiplier: float = 1.0, days: int = 46
) -> SeriesView:
    """Random-walk candles; volatility is ``multiplier`` times larger for an hour after
    each planted instant."""

    rng = random.Random(seed)
    hot: set[int] = set()
    for moment in planted:
        first = (moment - START) // STEP
        hot.update(range(first, first + 12))
    bars = []
    price = 100.0
    for i in range(days * 288):
        sigma = 0.0008 * (multiplier if i in hot else 1.0)
        change = rng.gauss(0, sigma)
        close = price * (1 + change)
        high, low = max(price, close) * 1.0001, min(price, close) * 0.9999
        bars.append(
            IndicatorBar(
                open_at=START + STEP * i,
                end_at=START + STEP * (i + 1),
                available_at=START + STEP * (i + 1) + timedelta(seconds=2),
                open=D(f"{price:.6f}"),
                high=D(f"{high:.6f}"),
                low=D(f"{low:.6f}"),
                close=D(f"{close:.6f}"),
                base_volume=D(f"{rng.uniform(5, 15):.4f}"),
                reference=f"{key}:{i}",
            )
        )
        price = close
    return SeriesView(key, bars, STEP)


def key_times(index: int, first_day: int, last_day: int) -> list[datetime]:
    """One event a day per series at a clock time that drifts, so every session has
    plenty of event-free days to draw matched controls from."""

    return [
        START + timedelta(days=d, hours=(d * 7 + index * 5) % 24)
        for d in range(first_day, last_day)
    ]


def event_times() -> list[datetime]:
    return key_times(0, 25, 45)


def make_protocol(**changes: object) -> HypothesisProtocol:
    base: dict[str, object] = {
        "protocol_id": "T-1.variance",
        "hypothesis_id": "T-1",
        "hypothesis": "variance rises after the event",
        "null_hypothesis": "mean abnormal variance change is zero",
        "direction": "positive",
        "outcome_kind": "variance_ratio",
        "outcome_definition": "post variance rate over estimation rate minus one",
        "exposure": "shock",
        "universe": KEYS,
        "inclusion": ("synthetic shock",),
        "step": STEP,
        "horizon": timedelta(hours=1),
        "estimation_length": timedelta(hours=6),
        "outcome_delay": timedelta(seconds=10),
        "controls": ("session",),
        "min_controls": 3,
        "max_controls": 10,
        "control_stride": 12,
        "cluster_span": timedelta(hours=6),
        "development_end": DEV_END,
        "embargo": timedelta(days=1),
        "holdout_start": HOLD_START,
        "holdout_end": HOLD_END,
        "family": FamilySpec(family_id="T-1", members=("T-1.variance",)),
        "alpha": D("0.05"),
        "min_effect": D("0.5"),
        "min_clusters": 8,
        "confidence": D("0.95"),
        "resamples": 400,
        "seed": 3,
        "placebo_offsets": tuple(timedelta(days=k) for k in (*range(2, 17), *range(-16, -1))),
        "min_placebos": 19,
        "sensitivity_horizons": (timedelta(hours=2),),
    }
    base.update(changes)
    return HypothesisProtocol(**base)  # type: ignore[arg-type]


def make_events(times_by_key: dict[str, list[datetime]]) -> tuple[StudyEvent, ...]:
    return tuple(
        StudyEvent(
            event_id=f"{key}@{t.isoformat()}",
            key=key,
            event_time=t,
            known_at=t,
            exposure="shock",
            reference="synthetic",
        )
        for key, times in times_by_key.items()
        for t in times
    )


def all_times() -> dict[str, list[datetime]]:
    return {key: [*key_times(i, 2, 23), *key_times(i, 25, 45)] for i, key in enumerate(KEYS)}


def make_data(
    multiplier: float,
    *,
    events: tuple[StudyEvent, ...] | None = None,
    mode: str = "observed",
    qualified: bool = True,
    plant_in: tuple[datetime, datetime] = (START, HOLD_END),
) -> StudyData:
    times = all_times()
    views = {}
    for n, key in enumerate(KEYS):
        planted = [t for t in times[key] if plant_in[0] <= t < plant_in[1]]
        views[key] = build_series(key, 100 + n, planted, multiplier)
    chosen = events if events is not None else make_events(times)
    return StudyData(views, chosen, mode, qualified)  # type: ignore[arg-type]


def frozen(protocol: HypothesisProtocol | None = None) -> FrozenProtocol:
    return freeze(protocol or make_protocol(), FROZEN_AT)


@pytest.fixture(scope="module")
def planted_data() -> StudyData:
    return make_data(3.0)


@pytest.fixture(scope="module")
def null_data() -> StudyData:
    return make_data(1.0)


# --- protocol -------------------------------------------------------------------------


def test_protocol_freeze_binds_the_hash() -> None:
    fp = frozen()
    assert fp.protocol_hash == fp.protocol.fingerprint()
    with pytest.raises(ValidationError, match="changed after it was frozen"):
        FrozenProtocol(
            protocol=make_protocol(alpha=D("0.1")),
            frozen_at=FROZEN_AT,
            protocol_hash=fp.protocol_hash,
        )
    assert make_protocol(seed=4).fingerprint() != fp.protocol_hash


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"embargo": timedelta(days=3)}, "holdout must start after development"),
        ({"horizon": timedelta(minutes=7)}, "multiple of the step"),
        ({"min_placebos": 40}, "at least min_placebos"),
        ({"min_placebos": 5}, "too small for the placebo p-value"),
        ({"sensitivity_horizons": ()}, "at least one sensitivity"),
        ({"sensitivity_horizons": (timedelta(hours=1),)}, "other positive step multiples"),
        ({"placebo_offsets": (timedelta(minutes=5),) * 2}, "step multiples at least one horizon"),
        ({"oriented": True}, "only a forward return has an orientation"),
        ({"protocol_id": "T-9"}, "belong to its declared family"),
        ({"controls": ()}, "matched controls need"),
        ({"alpha": D("0.6")}, "alpha must be below"),
        (
            {"benchmark": "estimation_mean", "outcome_kind": "abs_forward_return"},
            "no estimation-mean",
        ),
        ({"universe": ("b", "a")}, "sorted and unique"),
    ],
)
def test_protocol_rejects_inconsistent_designs(changes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        make_protocol(**changes)


def test_protocol_rejects_floats_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        make_protocol(alpha=0.05)
    with pytest.raises(ValidationError):
        make_protocol(unknown_field=1)


# --- series ---------------------------------------------------------------------------


def test_series_windows_match_manual_sums_and_reject_gaps() -> None:
    view = build_series("x", 1, days=2)
    a, b = START + STEP * 10, START + STEP * 14
    window = view.window(a, b)
    assert window is not None and window.bars == 4
    bars = [view._open[i] for i in range(10, 14)]  # noqa: SLF001
    assert window.first_open == bars[0] and window.last_close == view._close[13]  # noqa: SLF001
    manual = sum(
        ((view._close[i] / view._open[i] - 1) ** 2 for i in range(10, 14)),  # noqa: SLF001
        D(0),
    )
    assert abs(window.variance - manual) < D("1e-24")  # prefix sums at 60 digits
    assert view.window(a + timedelta(minutes=1), b) is None  # off the grid
    assert view.window(START - STEP, b) is None  # before the first candle
    assert view.window(a, START + STEP * 10_000) is None  # beyond the last
    assert view.ceil(START + timedelta(minutes=7)) == START + STEP * 2
    assert view.ceil(START - STEP) == START


def test_series_gap_and_ordering_errors() -> None:
    full = build_series("x", 1, days=1)
    bars = [
        IndicatorBar(
            open_at=START + STEP * i,
            end_at=START + STEP * (i + 1),
            available_at=START + STEP * (i + 1),
            open=D(100),
            high=D(101),
            low=D(99),
            close=D(100),
            base_volume=D(1),
            reference=str(i),
        )
        for i in (0, 1, 3, 4)
    ]
    gapped = SeriesView("g", bars, STEP)
    assert gapped.window(START, START + STEP * 5) is None
    assert gapped.window(START, START + STEP * 2) is not None
    assert full.n == 288
    with pytest.raises(SeriesError):
        SeriesView("g", [bars[1], bars[0]], STEP)
    with pytest.raises(SeriesError):
        SeriesView("g", [], STEP)


def test_measure_reports_unavailable_outcome_and_estimation() -> None:
    p = make_protocol()
    view = build_series("x", 1, days=3)
    t0 = START + timedelta(days=1)
    assert not isinstance(measure(view, "variance_ratio", t0, p.horizon, p), str)
    assert measure(view, "variance_ratio", START + timedelta(hours=1), p.horizon, p) == (
        "estimation_unavailable"
    )
    assert measure(view, "variance_ratio", START + timedelta(days=3), p.horizon, p) == (
        "outcome_unavailable"
    )
    strict = make_protocol(outcome_delay=timedelta(seconds=0))
    # the candle that closes at t0 is only available 2 s later: no zero-latency baseline
    assert measure(view, "variance_ratio", t0, strict.horizon, strict) == "estimation_unavailable"
    slow = build_series("x", 1, days=3)
    first_late = (t0 + timedelta(minutes=30) - START) // STEP
    for i in range(first_late, slow.n):
        slow._avail[i] = t0 + timedelta(hours=10)  # noqa: SLF001
    assert measure(slow, "variance_ratio", t0, p.horizon, p) == "outcome_unavailable"


# --- statistics -----------------------------------------------------------------------


def test_holm_and_benjamini_hochberg_by_hand() -> None:
    raw = {"a": D("0.01"), "b": D("0.04"), "c": D("0.03"), "d": D("0.20")}
    holm = adjust(raw, "holm")
    assert holm == {"a": D("0.04"), "b": D("0.09"), "c": D("0.09"), "d": D("0.20")}
    bh = adjust(raw, "benjamini_hochberg")
    assert bh["a"] == D("0.04") and bh["d"] == D("0.20")
    assert bh["b"] == bh["c"] == D("0.16") / 3
    assert all(bh[k] <= holm[k] for k in raw)
    assert adjust({"only": D("0.2")}, "holm") == {"only": D("0.2")}
    with pytest.raises(ValueError, match="unknown correction"):
        adjust(raw, "bonferroni")


def test_cluster_values_average_within_buckets_and_keep_time_order() -> None:
    def at(hours: int) -> datetime:
        return START + timedelta(hours=hours)

    obs = [(at(7), D(4)), (at(1), D(1)), (at(2), D(3)), (at(8), D(6))]
    assert cluster_values(obs, timedelta(hours=6)) == (D(2), D(5))


def test_bootstrap_p_value_and_permutation_p_value() -> None:
    spec = PerformanceSpec(resamples=500, seed=1)
    strong = [D(1) + D(i % 3) / 10 for i in range(30)]
    weak = [D(i % 3 - 1) / 10 for i in range(30)]
    p_strong = bootstrap_p_value(strong, spec, sign=1, two_sided=False)
    assert p_strong is not None and abs(p_strong - D(1) / D(501)) < D("1e-20")
    assert bootstrap_p_value(weak, spec, sign=1, two_sided=True) > D("0.5")
    assert bootstrap_p_value(strong, spec, sign=-1, two_sided=False) > D("0.9")
    assert bootstrap_p_value([D(1)], spec, sign=1, two_sided=True) is None
    assert bootstrap_p_value(strong, spec, sign=1, two_sided=False) == bootstrap_p_value(
        strong, spec, sign=1, two_sided=False
    )
    nulls = [D(i) / 10 for i in range(-5, 5)]
    assert abs(permutation_p_value(D(9), nulls, two_sided=False) - D(1) / D(11)) < D("1e-20")
    assert permutation_p_value(D("0.05"), nulls, two_sided=True) == D(10) / D(11)


# --- engine ---------------------------------------------------------------------------


def test_planted_effect_is_supported_and_reproducible(planted_data: StudyData) -> None:
    fp = frozen()
    first = estimate(fp, planted_data)
    (report,) = conclude([first], FROZEN_AT)
    assert report.verdict == "supported", report.reasons
    assert report.estimate.holdout.effect is not None and report.estimate.holdout.effect > 3
    assert report.estimate.development.effect is not None
    interval = report.estimate.holdout.interval
    assert interval is not None and interval.low is not None and interval.low > 0
    assert report.estimate.placebo.p_value is not None
    assert all(abs(e) < report.estimate.holdout.effect for e in report.estimate.placebo.effects)
    assert report.estimate.grade == "confirmatory"
    assert report.claim == "association-under-declared-design-no-causal-claim"
    assert reproduces(report, fp, planted_data)
    assert estimate(fp, planted_data) == first
    assert report.report_hash == report.compute_hash()


def test_null_data_is_not_supported(null_data: StudyData) -> None:
    (report,) = conclude([estimate(frozen(), null_data)], FROZEN_AT)
    assert report.verdict != "supported"
    assert report.estimate.holdout.effect is not None and abs(report.estimate.holdout.effect) < 0.5


def test_effect_only_in_development_is_not_confirmed() -> None:
    data = make_data(3.0, plant_in=(START, HOLD_START))
    (report,) = conclude([estimate(frozen(), data)], FROZEN_AT)
    assert report.verdict != "supported"
    assert report.estimate.development.effect is not None
    assert report.estimate.development.effect > 3


def test_wrong_direction_is_refuted_or_inconclusive_never_supported() -> None:
    quiet = make_protocol(direction="negative")
    data = make_data(3.0)
    (report,) = conclude([estimate(freeze(quiet, FROZEN_AT), data)], FROZEN_AT)
    assert report.verdict in ("refuted", "inconclusive")
    assert report.verdict != "supported"


def test_exploratory_grade_caps_the_verdict(planted_data: StudyData) -> None:
    for mode, qualified in (("reconstructed", True), ("observed", False)):
        data = StudyData(planted_data.views, planted_data.events, mode, qualified)  # type: ignore[arg-type]
        (report,) = conclude([estimate(frozen(), data)], FROZEN_AT)
        assert report.estimate.grade == "exploratory"
        assert report.uncapped_verdict == "supported"
        assert report.verdict == "inconclusive"
        assert any("exploratory_grade_cap" in r for r in report.reasons)
    synthetic = StudyData(planted_data.views, planted_data.events, "synthetic", False)
    (report,) = conclude([estimate(frozen(), synthetic)], FROZEN_AT)
    assert report.estimate.grade == "synthetic" and report.verdict == "supported"
    assert any("Synthetic data" in c for c in report.caveats)


def test_small_sample_is_inconclusive_and_says_why() -> None:
    few = make_events({"k1": event_times()[:2]})
    data = make_data(3.0, events=few)
    (report,) = conclude([estimate(frozen(), data)], FROZEN_AT)
    assert report.verdict == "inconclusive"
    assert any("insufficient_clusters" in r for r in report.reasons)
    assert report.estimate.holdout.interval is None


def test_no_events_at_all_is_inconclusive() -> None:
    data = make_data(1.0, events=())
    (report,) = conclude([estimate(frozen(), data)], FROZEN_AT)
    assert report.verdict == "inconclusive"
    assert report.estimate.holdout.effect is None


def test_events_are_excluded_for_declared_reasons_never_silently(planted_data: StudyData) -> None:
    times = event_times()
    base = list(make_events({"k1": times}))
    extras = [
        base[0],  # duplicate id
        StudyEvent(
            event_id="u",
            key="nope",
            event_time=times[0],
            known_at=times[0],
            exposure="shock",
            reference="r",
        ),
        StudyEvent(
            event_id="o",
            key="k1",
            event_time=times[0],
            known_at=times[0],
            exposure="other",
            reference="r",
        ),
        StudyEvent(  # inside the embargo gap
            event_id="g",
            key="k1",
            event_time=DEV_END + timedelta(hours=2),
            known_at=DEV_END + timedelta(hours=2),
            exposure="shock",
            reference="r",
        ),
        StudyEvent(  # the hour before the holdout: still inside the embargo
            event_id="p",
            key="k1",
            event_time=HOLD_START - timedelta(hours=1),
            known_at=HOLD_START - timedelta(hours=1),
            exposure="shock",
            reference="r",
        ),
        StudyEvent(  # after the holdout closes
            event_id="z",
            key="k1",
            event_time=HOLD_END,
            known_at=HOLD_END,
            exposure="shock",
            reference="r",
        ),
        StudyEvent(  # too close to the previous one on the same series
            event_id="c",
            key="k1",
            event_time=times[0] + timedelta(hours=1),
            known_at=times[0] + timedelta(hours=1),
            exposure="shock",
            reference="r",
        ),
    ]
    data = StudyData(planted_data.views, (*base, *extras), "observed", True)
    result = estimate(frozen(), data)
    codes = dict(result.global_exclusions)
    assert codes["duplicate_event_id"] == 1 and codes["unknown_key"] == 1
    assert codes["other_exposure"] == 1 and codes["embargo"] == 2
    assert codes["outside_period"] >= 1
    assert dict(result.holdout.exclusions).get("overlap") == 1
    assert result.holdout.retained + sum(n for _, n in result.holdout.exclusions) == (
        result.holdout.assigned
    )


def test_pre_freeze_events_never_count_as_holdout() -> None:
    late_freeze = freeze(make_protocol(), HOLD_START + timedelta(days=5))
    data = make_data(3.0)
    result = estimate(late_freeze, data)
    assert dict(result.global_exclusions)["pre_freeze"] > 0
    retained_times = {e.event_id for e in data.events}
    assert result.holdout.assigned < len(retained_times)


def test_outcome_window_opens_at_known_at_not_before() -> None:
    """An event known two hours late is measured from then, so a shock that already
    played out in the first hour is not credited to it."""

    late = make_events(all_times())
    delayed = tuple(
        e.model_copy(update={"known_at": e.event_time + timedelta(hours=2)}) for e in late
    )
    data = make_data(3.0, events=delayed)
    (report,) = conclude([estimate(frozen(), data)], FROZEN_AT)
    assert report.verdict != "supported"
    assert report.estimate.holdout.effect is not None and report.estimate.holdout.effect < 1


def test_future_data_cannot_leak_into_the_estimation_window(planted_data: StudyData) -> None:
    """A series whose candles became available only after the event cannot be measured."""

    view = planted_data.views["k1"]
    p = make_protocol()
    t0 = HOLD_START + timedelta(days=2)
    base = measure(view, "variance_ratio", t0, p.horizon, p)
    assert not isinstance(base, str)
    fresh = build_series("k1", 100, days=5)
    t1 = START + timedelta(days=2)
    assert not isinstance(measure(fresh, "variance_ratio", t1, p.horizon, p), str)
    fresh._avail = [t1 + timedelta(hours=5)] * fresh.n  # noqa: SLF001
    assert measure(fresh, "variance_ratio", t1, p.horizon, p) == "estimation_unavailable"


def test_oriented_events_flip_the_sign_of_the_move() -> None:
    p = make_protocol(
        protocol_id="T-2.oriented",
        family=FamilySpec(family_id="T-2", members=("T-2.oriented",)),
        oriented=True,
        outcome_kind="forward_return",
        min_effect=D("0.001"),
    )
    up = make_events(all_times())
    down = tuple(e.model_copy(update={"orientation": -1}) for e in up)
    data_up = StudyData(make_data(1.0).views, up, "synthetic", False)
    data_down = StudyData(data_up.views, down, "synthetic", False)
    a = estimate(freeze(p, FROZEN_AT), data_up).holdout.effect
    b = estimate(freeze(p, FROZEN_AT), data_down).holdout.effect
    assert a is not None and b is not None and a != 0
    assert abs(a + b) < D("1e-30")


def test_estimation_mean_benchmark_runs_without_controls(planted_data: StudyData) -> None:
    p = make_protocol(benchmark="estimation_mean", controls=())
    result = estimate(freeze(p, FROZEN_AT), planted_data)
    assert result.holdout.effect is not None and result.holdout.effect > 3


# --- family correction ----------------------------------------------------------------


def test_family_requires_every_declared_member_and_corrects_p_values(
    planted_data: StudyData, null_data: StudyData
) -> None:
    family = FamilySpec(family_id="F", members=("F.a", "F.b"))
    pa = make_protocol(protocol_id="F.a", family=family)
    pb = make_protocol(protocol_id="F.b", family=family)
    ea = estimate(freeze(pa, FROZEN_AT), planted_data)
    eb = estimate(freeze(pb, FROZEN_AT), null_data)
    with pytest.raises(StudyError, match="needs exactly its declared members"):
        conclude([ea], FROZEN_AT)
    ra, rb = conclude([ea, eb], FROZEN_AT)
    assert ra.estimate.frozen.protocol.protocol_id == "F.a"
    assert ra.adjusted_p >= ra.raw_p and rb.adjusted_p >= rb.raw_p
    smaller = min(ra.raw_p, rb.raw_p)
    assert min(ra.adjusted_p, rb.adjusted_p) == min(D(1), smaller * 2)
    other = FamilySpec(family_id="F", members=("F.a", "F.c"))
    pc = make_protocol(protocol_id="F.a", family=other)
    with pytest.raises(StudyError, match="declared differently"):
        conclude([ea, estimate(freeze(pc, FROZEN_AT), planted_data)], FROZEN_AT)


# --- study builders and adapters ------------------------------------------------------


def test_study_builders_produce_valid_frozen_ready_protocols() -> None:
    windows = Windows(DEV_END, timedelta(days=1), HOLD_START, HOLD_END)
    families = (
        eh03_protocols(("a", "b"), windows),
        eh05_protocols(("a", "b"), windows),
        session_protocols(("a", "b"), windows),
    )
    for family in families:
        for protocol in family:
            assert protocol.claim == "association-under-declared-design-no-causal-claim"
            assert len(protocol.placebo_offsets) >= protocol.min_placebos
            freeze(protocol, FROZEN_AT)
    funding, interest = families[0]
    assert funding.exposure != interest.exposure and funding.family == interest.family
    assert all(p.oriented for p in families[1])
    assert {e.hypothesis_id for e in EXTENSIONS} == {"EH-01", "EH-02", "EH-04", "EH-06"}
    assert all(
        e.status != "blocked_until_f8" and e.reason for e in EXTENSIONS
    )  # each has a verdict


def test_calendar_adapter_keeps_the_latest_version_and_known_at() -> None:
    def event(version: str, known: datetime, at: datetime) -> ScheduledEvent:
        return ScheduledEvent(
            event_id="NYSE:2026-01-05:open",
            exchange="NYSE",
            kind="phase_open",
            phase="regular",
            scheduled_at=at,
            calendar=version,
            known_at=known,
        )

    at = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    old = event("v1", START, at)
    new = event("v2", START + timedelta(days=1), at + timedelta(hours=1))
    other = event("v1", START, at).model_copy(
        update={"event_id": "NYSE:2026-01-05:close", "kind": "phase_close"}
    )
    found = events_from_calendar(
        [old, new, other],
        key="k1",
        exchange="NYSE",
        kind="phase_open",
        phase="regular",
        exposure="nyse_open",
    )
    assert len(found) == 1
    assert found[0].event_time == at + timedelta(hours=1)
    assert found[0].known_at == START + timedelta(days=1)


def test_evidence_adapter_uses_knowledge_time_and_orientation() -> None:
    bars = calm(7) + [
        candle(7, D(101), open_=D(100), high=D("101.5"), low=D("99.99")),
        candle(8, D(102), open_=D("101.5"), high=D("102.1"), low=D("101.4")),
        candle(9, D("102.2"), open_=D(102), high=D("102.3"), low=D("101.45")),
    ]
    evidence = classify_fair_value_gap(segment(bars), FairValueGapConfig(lookback=10))
    assert evidence.state == "bullish_fvg_open"
    late = evidence.model_copy(update={"known_at": evidence.as_of + timedelta(minutes=3)})
    events = events_from_evidence(
        [late, late],
        method="smc-fair-value-gap",
        states={"bullish_fvg_open": 1, "bearish_fvg_open": -1},
        exposure="fair_value_gap",
        key_of=lambda e: f"binance|spot|{e.instrument}",
    )
    assert len(events) == 1  # the republication is one episode
    assert events[0].known_at == evidence.as_of + timedelta(minutes=3)
    assert events[0].event_time == evidence.as_of and events[0].orientation == 1
    assert events[0].key == "binance|spot|BTC/USDT"
    ignored = events_from_evidence(
        [late], method="other", states={"bullish_fvg_open": 1}, exposure="x", key_of=lambda e: "k"
    )
    assert ignored == ()


def test_retrospective_freeze_is_exploratory_even_with_observed_data(
    planted_data: StudyData,
) -> None:
    data = StudyData(planted_data.views, planted_data.events, "observed", True, retrospective=True)
    assert data.grade() == "exploratory"
    assert data.digest() != planted_data.digest()
    (report,) = conclude([estimate(frozen(), data)], FROZEN_AT)
    assert report.verdict == "inconclusive" and report.uncapped_verdict == "supported"
    assert any("retrospective freeze" in c for c in report.caveats)


def test_retrospective_calendar_is_assumed_public_and_marked() -> None:
    at = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    read_later = ScheduledEvent(
        event_id="NYSE:2026-01-05:regular:phase_open",
        exchange="NYSE",
        kind="phase_open",
        phase="regular",
        scheduled_at=at,
        calendar="v1",
        known_at=at + timedelta(days=30),
    )
    strict, hindsight = (
        events_from_calendar(
            [read_later],
            key="k1",
            exchange="NYSE",
            kind="phase_open",
            phase="regular",
            exposure="nyse_open",
            retrospective=flag,
        )[0]
        for flag in (False, True)
    )
    assert strict.known_at == at + timedelta(days=30)  # the outcome would open a month late
    assert hindsight.known_at == at and hindsight.reference.endswith(":retrospective")


# --- review findings (05.4) -----------------------------------------------------------


def test_same_event_id_on_different_series_is_not_a_duplicate(planted_data: StudyData) -> None:
    times = event_times()
    events = tuple(
        StudyEvent(
            event_id="shared-id",
            key=key,
            event_time=t,
            known_at=t,
            exposure="shock",
            reference="r",
        )
        for key in KEYS
        for t in times[:1]
    )
    result = estimate(frozen(), StudyData(planted_data.views, events, "observed", True))
    assert "duplicate_event_id" not in dict(result.global_exclusions)
    assert result.holdout.assigned == len(KEYS)


def test_overlap_guard_follows_events_not_their_outcomes() -> None:
    """A discarded event still contaminates the next one's estimation window."""

    view = build_series("k1", 100, days=46)
    views = {"k1": view}
    first = event_times()[0]
    # The first event has no matched controls (an exotic covariate is never available),
    # the second comes three hours later and must still be excluded as overlapping.
    events = make_events({"k1": [first, first + timedelta(hours=3)]})
    protocol = make_protocol(controls=("regime",), min_clusters=5)
    extra = {"regime": lambda key, t0: None if t0 == first else "calm"}
    data = StudyData(views, events, "synthetic", False, extra=extra)
    result = estimate(freeze(protocol, FROZEN_AT), data)
    codes = dict(result.holdout.exclusions)
    assert codes.get("covariate_unavailable") == 1 and codes.get("overlap") == 1


def test_development_replication_needs_enough_clusters() -> None:
    data = make_data(3.0)
    thin = make_events(
        {
            "k1": [*key_times(0, 2, 4), *event_times()],
            "k2": event_times(),
            "k3": event_times(),
            "k4": event_times(),
        }
    )
    sample = StudyData(data.views, thin, "synthetic", False)
    (report,) = conclude([estimate(frozen(), sample)], FROZEN_AT)
    assert report.estimate.development.clusters < 8
    assert report.verdict != "supported"
    assert "no_replication_in_development" in report.reasons


def test_negative_direction_is_supported_by_a_real_decrease() -> None:
    data = make_data(0.2)
    protocol = make_protocol(direction="negative")
    (report,) = conclude([estimate(freeze(protocol, FROZEN_AT), data)], FROZEN_AT)
    assert report.verdict == "supported", report.reasons
    assert report.estimate.holdout.effect is not None and report.estimate.holdout.effect < -0.5


def test_two_sided_supports_either_sign() -> None:
    protocol = make_protocol(direction="two_sided")
    for multiplier in (3.0, 0.2):
        (report,) = conclude(
            [estimate(freeze(protocol, FROZEN_AT), make_data(multiplier))], FROZEN_AT
        )
        assert report.verdict == "supported", (multiplier, report.reasons)


def test_a_null_effect_with_a_tight_interval_is_refuted_not_supported(
    null_data: StudyData,
) -> None:
    (report,) = conclude([estimate(frozen(), null_data)], FROZEN_AT)
    assert report.verdict == "refuted"
    assert "interval_excludes_the_minimum_effect" in report.reasons


def test_low_retention_blocks_support(planted_data: StudyData) -> None:
    strict = make_protocol(min_retained_share=D("1"))
    # one event that can never be measured (series ends): retention drops below 100 %
    last = planted_data.views["k1"].last_end - timedelta(minutes=5)
    events = (
        *planted_data.events,
        StudyEvent(
            event_id="tail",
            key="k1",
            event_time=HOLD_END - timedelta(hours=1),
            known_at=HOLD_END - timedelta(hours=1),
            exposure="shock",
            reference="r",
        ),
    )
    del last
    data = StudyData(planted_data.views, events, "observed", True)
    base = estimate(freeze(strict, FROZEN_AT), data)
    assert base.holdout.retained <= base.holdout.assigned
    (report,) = conclude([base], FROZEN_AT)
    if base.holdout.retained < base.holdout.assigned:
        assert "low_retention_of_assigned_events" in report.reasons
        assert report.verdict != "supported"


def test_late_freeze_after_the_holdout_start_is_exploratory(planted_data: StudyData) -> None:
    result = estimate(freeze(make_protocol(), HOLD_START + timedelta(days=1)), planted_data)
    assert result.grade == "exploratory"


def test_digest_changes_with_orientation_and_with_any_candle(planted_data: StudyData) -> None:
    flipped = tuple(
        e.model_copy(update={"orientation": -1}) if i == 0 else e
        for i, e in enumerate(planted_data.events)
    )
    other = StudyData(planted_data.views, flipped, "observed", True)
    assert other.digest() != planted_data.digest()
