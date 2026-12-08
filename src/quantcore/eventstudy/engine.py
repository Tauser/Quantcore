"""Event Study Engine (05.4): estimate, placebo, sensitivity, family correction, verdict.

Flow: ``estimate`` runs one frozen protocol on its data and returns a ``StudyEstimate``
(development descriptive, holdout confirmatory, placebo, sensitivity); ``conclude`` takes
every estimate of a test family, corrects the holdout p-values and applies the decision
rule that the protocol declared. A study can only support or refute a hypothesis under
``confirmatory`` grade (observed data from qualified sources); reconstructed or
research-only data are reported with the effect and are capped at ``inconclusive``.
Whatever the verdict, the result is an association under the declared design.
"""

import hashlib
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.execution.model import CONTEXT
from quantcore.performance.contracts import Interval, PerformanceSpec
from quantcore.risk.contracts import Hash, Text

from .contracts import (
    CLAIM,
    Claim,
    DataMode,
    FrozenProtocol,
    HypothesisProtocol,
    StudyEvent,
)
from .series import Covariates, ExtraCovariate, SeriesView, measure, nearest
from .stats import adjust, bootstrap_p_value, cluster_values, mean_interval, permutation_p_value

REPORT_VERSION = "1"
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Grade = Literal["confirmatory", "exploratory", "synthetic"]
type Verdict = Literal["supported", "refuted", "inconclusive"]
type Period = Literal["development", "holdout"]


class StudyError(ValueError):
    """The study inputs do not match the protocol that declared them."""


@dataclass(frozen=True)
class StudyData:
    """Series, events and the quality of their source, as declared by the caller."""

    views: Mapping[str, SeriesView]
    events: tuple[StudyEvent, ...]
    mode: DataMode
    sources_qualified: bool
    extra: Mapping[str, ExtraCovariate] = field(default_factory=dict)

    retrospective: bool = False

    def grade(self) -> Grade:
        """Confirmatory needs observed data from qualified sources and a prospective freeze.

        ``retrospective`` declares that the whole dataset already existed when the
        protocol was frozen, so the holdout was not unseen in the strict sense.
        """

        if self.mode == "synthetic":
            return "synthetic"
        if self.mode == "observed" and self.sources_qualified and not self.retrospective:
            return "confirmatory"
        return "exploratory"

    def digest(self) -> str:
        parts = [f"mode|{self.mode}|{self.sources_qualified}|{self.retrospective}"]
        for key in sorted(self.views):
            parts += self.views[key].digest_parts()
        parts.append("x|" + ",".join(sorted(self.extra)))
        parts += [
            f"e|{e.event_id}|{e.key}|{e.event_time.isoformat()}|{e.known_at.isoformat()}"
            f"|{e.exposure}|{e.reference}|{e.orientation}"
            for e in sorted(self.events, key=lambda e: (e.key, e.event_id))
        ]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()


class PeriodResult(BaseModel):
    """Sample accounting and effect of one period (clusters are the independent units)."""

    model_config = _Frozen

    period: Period
    assigned: int
    retained: int
    exclusions: tuple[tuple[Text, int], ...]
    clusters: Annotated[int, Field(ge=0)]
    effect: ExactDecimal | None
    interval: Interval | None
    p_value: ExactDecimal | None
    undefined_reason: Text | None = None


class PlaceboResult(BaseModel):
    """Effects of the same design on time-shifted events that no real event touches."""

    model_config = _Frozen

    effects: tuple[ExactDecimal, ...]
    attempted: int
    p_value: ExactDecimal | None
    undefined_reason: Text | None = None


class SensitivityResult(BaseModel):
    model_config = _Frozen

    horizon: timedelta
    clusters: int
    effect: ExactDecimal | None
    same_sign: bool | None


class StudyEstimate(BaseModel):
    model_config = _Frozen

    version: Literal["1"] = "1"
    frozen: FrozenProtocol
    data_digest: Hash
    data_mode: DataMode
    grade: Grade
    input_events: int
    global_exclusions: tuple[tuple[Text, int], ...]
    development: PeriodResult
    holdout: PeriodResult
    placebo: PlaceboResult
    sensitivity: tuple[SensitivityResult, ...]


class StudyReport(BaseModel):
    """Estimate, corrected p-value and the verdict under the pre-declared rule."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    estimate: StudyEstimate
    family_id: Text
    correction: Text
    raw_p: ExactDecimal
    adjusted_p: ExactDecimal
    verdict: Verdict
    uncapped_verdict: Verdict
    reasons: tuple[Text, ...]
    claim: Claim = CLAIM
    caveats: tuple[Text, ...]
    generated_for: UTCTimestamp
    report_hash: Text = ""

    def compute_hash(self) -> str:
        return hashlib.sha256(
            self.model_copy(update={"report_hash": ""}).model_dump_json().encode()
        ).hexdigest()


# --- sample ---------------------------------------------------------------------------


def _classify(frozen: FrozenProtocol, t0: datetime, horizon: timedelta) -> str:
    p = frozen.protocol
    if t0 + horizon <= p.development_end:
        return "development"
    if t0 < p.holdout_start:
        return "embargo"
    if t0 < frozen.frozen_at:
        return "pre_freeze"
    if t0 + horizon <= p.holdout_end:
        return "holdout"
    return "outside_period"


@dataclass
class _Run:
    """Abnormal outcomes of one period and why events left the sample."""

    observations: list[tuple[datetime, Decimal]] = field(default_factory=list)
    exclusions: Counter[str] = field(default_factory=Counter)
    assigned: int = 0


class _Study:
    """One protocol on its data: shared covariates, control tables and time guards."""

    def __init__(self, frozen: FrozenProtocol, data: StudyData) -> None:
        self.frozen = frozen
        self.p = frozen.protocol
        self.data = data
        self.covariates = Covariates.fit(data.views, self.p, data.extra)
        self._tables: dict[
            tuple[str, str, timedelta],
            dict[tuple[tuple[str, str], ...], tuple[list[datetime], list[Decimal]]],
        ] = {}
        self.treated: dict[str, list[datetime]] = defaultdict(list)

    def prepare_events(self) -> tuple[list[tuple[StudyEvent, datetime]], Counter[str]]:
        """Deduplicated, in-universe, exposed events with their outcome start ``t0``."""

        excluded: Counter[str] = Counter()
        seen: set[tuple[str, str]] = set()
        ready: list[tuple[StudyEvent, datetime]] = []
        for event in sorted(self.data.events, key=lambda e: (e.event_time, e.event_id)):
            if (event.key, event.event_id) in seen:
                excluded["duplicate_event_id"] += 1
                continue
            seen.add((event.key, event.event_id))
            view = self.data.views.get(event.key)
            if event.key not in self.p.universe or view is None:
                excluded["unknown_key"] += 1
                continue
            if event.exposure != self.p.exposure:
                excluded["other_exposure"] += 1
                continue
            t0 = view.ceil(max(event.event_time, event.known_at))
            self.treated[event.key] += [t0, event.event_time]
            ready.append((event, t0))
        ready.sort(key=lambda item: (item[1], item[0].event_id))
        return ready, excluded

    def _controls(
        self, key: str, period: Period, horizon: timedelta
    ) -> dict[tuple[tuple[str, str], ...], tuple[list[datetime], list[Decimal]]]:
        cache_key = (key, period, horizon)
        if cache_key in self._tables:
            return self._tables[cache_key]
        view = self.data.views[key]
        p = self.p
        table: dict[tuple[tuple[str, str], ...], tuple[list[datetime], list[Decimal]]] = {}
        low, high = (
            (view.first, p.development_end)
            if period == "development"
            else (max(p.holdout_start, self.frozen.frozen_at), p.holdout_end)
        )
        t0 = view.ceil(max(low, view.first + p.estimation_gap + p.estimation_length))
        stride = p.step * p.control_stride
        guard = p.guard_for(horizon)
        treated = self.treated.get(key, [])
        while t0 + horizon <= high:
            near = any(abs(t0 - other) < guard for other in treated)
            if not near:
                value = measure(view, p.outcome_kind, t0, horizon, p)
                covs = self.covariates.at(key, t0)
                if not isinstance(value, str) and covs is not None:
                    slot = table.setdefault(tuple(sorted(covs.items())), ([], []))
                    slot[0].append(t0)
                    slot[1].append(value.value)
            t0 += stride
        self._tables[cache_key] = table
        return table

    def abnormal(
        self, key: str, t0: datetime, period: Period, horizon: timedelta, orientation: int = 1
    ) -> Decimal | str:
        """Event outcome minus its benchmark, or the exclusion code."""

        p = self.p
        view = self.data.views[key]
        covs = self.covariates.at(key, t0) if p.controls else {}
        if covs is None:
            return "covariate_unavailable"
        value = measure(view, p.outcome_kind, t0, horizon, p)
        if isinstance(value, str):
            return value
        with localcontext(CONTEXT):
            side = orientation if p.oriented else 1
            if p.benchmark == "estimation_mean":
                return side * (value.value - value.expected)
            times, values = self._controls(key, period, horizon).get(
                tuple(sorted(covs.items())), ([], [])
            )
            if len(times) < p.min_controls:
                return "no_matched_controls"
            guard = p.guard_for(horizon)
            keep = [i for i, c in enumerate(times) if abs(c - t0) >= guard]
            if len(keep) < p.min_controls:
                return "no_matched_controls"
            kept_times = [times[i] for i in keep]
            picked = [keep[j] for j in nearest(kept_times, t0, p.max_controls)]
            return side * (value.value - sum((values[i] for i in picked), Decimal(0)) / len(picked))

    def run(
        self,
        events: Sequence[tuple[StudyEvent, datetime]],
        period: Period,
        horizon: timedelta,
        shift: timedelta | None = None,
    ) -> _Run:
        """Abnormal outcomes of ``period``; with ``shift`` the events are placebos."""

        result = _Run()
        last: dict[str, datetime] = {}
        for event, t0 in events:
            moved = t0 if shift is None else t0 + shift
            view = self.data.views[event.key]
            if shift is not None and (
                moved < view.first
                or any(
                    abs(moved - other) < self.p.guard_for(horizon)
                    for other in self.treated[event.key]
                )
            ):
                continue
            assigned = _classify(self.frozen, moved, horizon)
            if assigned != period:
                continue  # leaves the sample globally (embargo, pre-freeze, outside)
            result.assigned += 1
            previous = last.get(event.key)
            if previous is not None and moved - previous < self.p.guard_for(horizon):
                result.exclusions["overlap"] += 1
                continue
            last[event.key] = moved  # the guard follows the events, not their outcomes
            outcome = self.abnormal(event.key, moved, period, horizon, event.orientation)
            if isinstance(outcome, str):
                result.exclusions[outcome] += 1
                continue
            result.observations.append((moved, outcome))
        return result


# --- estimation -----------------------------------------------------------------------


def _spec(p: HypothesisProtocol) -> PerformanceSpec:
    return PerformanceSpec(
        confidence=p.confidence,
        resamples=p.resamples,
        block_length=p.block_length,
        seed=p.seed,
        min_returns=max(2, p.min_clusters),
    )


def _sign(p: HypothesisProtocol) -> int:
    return -1 if p.direction == "negative" else 1


def _period_result(study: _Study, period: Period, run: _Run) -> PeriodResult:
    p = study.p
    clusters = cluster_values(run.observations, p.cluster_span)
    reason = None
    effect = interval = p_value = None
    if clusters:
        with localcontext(CONTEXT):
            effect = sum(clusters, Decimal(0)) / len(clusters)
    if len(clusters) < p.min_clusters:
        reason = f"insufficient_clusters: {len(clusters)} < {p.min_clusters}"
    else:
        spec = _spec(p)
        interval = mean_interval(f"{p.protocol_id}:{period}", clusters, spec, p.min_clusters)
        p_value = bootstrap_p_value(
            clusters, spec, sign=_sign(p), two_sided=p.direction == "two_sided"
        )
        if interval.undefined_reason is not None:
            reason = interval.undefined_reason
    return PeriodResult(
        period=period,
        assigned=run.assigned,
        retained=len(run.observations),
        exclusions=tuple(sorted(run.exclusions.items())),
        clusters=len(clusters),
        effect=effect,
        interval=interval,
        p_value=p_value,
        undefined_reason=reason,
    )


def _mean_effect(run: _Run, p: HypothesisProtocol) -> tuple[Decimal | None, int]:
    clusters = cluster_values(run.observations, p.cluster_span)
    if len(clusters) < p.min_clusters:
        return None, len(clusters)
    with localcontext(CONTEXT):
        return sum(clusters, Decimal(0)) / len(clusters), len(clusters)


def estimate(frozen: FrozenProtocol, data: StudyData) -> StudyEstimate:
    """Run one frozen protocol on its data (no verdict yet)."""

    p = frozen.protocol
    study = _Study(frozen, data)
    ready, global_excluded = study.prepare_events()
    for _, t0 in ready:
        assigned = _classify(frozen, t0, p.horizon)
        if assigned not in ("development", "holdout"):
            global_excluded[assigned] += 1
    dev = _period_result(study, "development", study.run(ready, "development", p.horizon))
    hold_run = study.run(ready, "holdout", p.horizon)
    hold = _period_result(study, "holdout", hold_run)

    effects: list[Decimal] = []
    for offset in p.placebo_offsets:
        shifted = study.run(ready, "holdout", p.horizon, shift=offset)
        value, _ = _mean_effect(shifted, p)
        if value is not None:
            effects.append(value)
    placebo_p = None
    placebo_reason = None
    if hold.effect is None:
        placebo_reason = "no_holdout_effect"
    elif len(effects) < p.min_placebos:
        placebo_reason = f"insufficient_placebos: {len(effects)} < {p.min_placebos}"
    else:
        signed = hold.effect * _sign(p)
        placebo_p = permutation_p_value(
            signed if p.direction != "two_sided" else hold.effect,
            [e * _sign(p) if p.direction != "two_sided" else e for e in effects],
            two_sided=p.direction == "two_sided",
        )
    sensitivity = []
    for horizon in p.sensitivity_horizons:
        run = study.run(ready, "holdout", horizon)
        value, count = _mean_effect(run, p)
        same = None
        if value is not None and hold.effect is not None:
            same = (value > 0) == (hold.effect > 0) and value != 0
        sensitivity.append(
            SensitivityResult(horizon=horizon, clusters=count, effect=value, same_sign=same)
        )
    return StudyEstimate(
        frozen=frozen,
        data_digest=data.digest(),
        data_mode=data.mode,
        grade="exploratory"
        if data.grade() == "confirmatory" and frozen.frozen_at > p.holdout_start
        else data.grade(),
        input_events=len(data.events),
        global_exclusions=tuple(sorted(global_excluded.items())),
        development=dev,
        holdout=hold,
        placebo=PlaceboResult(
            effects=tuple(effects),
            attempted=len(p.placebo_offsets),
            p_value=placebo_p,
            undefined_reason=placebo_reason,
        ),
        sensitivity=tuple(sensitivity),
    )


# --- verdict --------------------------------------------------------------------------


def decide(
    p: HypothesisProtocol, estimate_: StudyEstimate, adjusted_p: Decimal
) -> tuple[Verdict, Verdict, list[str]]:
    """Apply the declared rule: ``(verdict, uncapped verdict, reasons)``."""

    hold = estimate_.holdout
    reasons: list[str] = []
    interval = hold.interval
    if hold.effect is None or interval is None or interval.low is None or interval.high is None:
        reasons.append(hold.undefined_reason or "holdout_effect_undefined")
        return "inconclusive", "inconclusive", reasons
    sign = _sign(p)
    two = p.direction == "two_sided"
    low, high = interval.low, interval.high
    if not two:
        low, high = sorted((sign * interval.low, sign * interval.high))
    signed = abs(hold.effect) if two else sign * hold.effect
    excludes_zero = (low > 0 or high < 0) if two else low > 0
    checks = {
        "effect_below_min_effect": signed >= p.min_effect,
        "interval_includes_zero": excludes_zero,
        "adjusted_p_above_alpha": adjusted_p <= p.alpha,
        "placebo_not_passed": estimate_.placebo.p_value is not None
        and estimate_.placebo.p_value <= p.alpha,
        "low_retention_of_assigned_events": hold.assigned > 0
        and Decimal(hold.retained) / hold.assigned >= p.min_retained_share,
        "no_replication_in_development": estimate_.development.clusters >= p.min_clusters
        and estimate_.development.effect is not None
        and estimate_.development.effect != 0
        and (estimate_.development.effect > 0) == (hold.effect > 0),
        "sensitivity_sign_changes": bool(estimate_.sensitivity)
        and all(s.same_sign for s in estimate_.sensitivity),
    }
    if estimate_.placebo.undefined_reason is not None:
        reasons.append(estimate_.placebo.undefined_reason)
    refuted = (low > -p.min_effect and high < p.min_effect) if two else high < p.min_effect
    if all(checks.values()):
        uncapped: Verdict = "supported"
    elif refuted:
        uncapped = "refuted"
        reasons.append("interval_excludes_the_minimum_effect")
    else:
        uncapped = "inconclusive"
        reasons += [name for name, ok in checks.items() if not ok]
    if estimate_.grade == "exploratory" and uncapped != "inconclusive":
        reasons.append("exploratory_grade_cap: data are not observed from qualified sources")
        return "inconclusive", uncapped, reasons
    return uncapped, uncapped, reasons


def conclude(
    estimates: Sequence[StudyEstimate], generated_for: datetime
) -> tuple[StudyReport, ...]:
    """Correct the family p-values and decide each study. Every member must be present."""

    if not estimates:
        return ()
    families: dict[str, list[StudyEstimate]] = defaultdict(list)
    for item in estimates:
        families[item.frozen.protocol.family.family_id].append(item)
    reports: list[StudyReport] = []
    for family_id, members in sorted(families.items()):
        spec = members[0].frozen.protocol.family
        if any(m.frozen.protocol.family != spec for m in members):
            raise StudyError(f"family {family_id} is declared differently by its members")
        ids = sorted(m.frozen.protocol.protocol_id for m in members)
        if tuple(ids) != spec.members:
            raise StudyError(
                f"family {family_id} needs exactly its declared members {spec.members}; got {ids}"
            )
        raw = {
            m.frozen.protocol.protocol_id: (
                m.holdout.p_value if m.holdout.p_value is not None else Decimal(1)
            )
            for m in members
        }
        adjusted = adjust(raw, spec.correction)
        for member in sorted(members, key=lambda m: m.frozen.protocol.protocol_id):
            pid = member.frozen.protocol.protocol_id
            verdict, uncapped, reasons = decide(member.frozen.protocol, member, adjusted[pid])
            report = StudyReport(
                estimate=member,
                family_id=family_id,
                correction=spec.correction,
                raw_p=raw[pid],
                adjusted_p=adjusted[pid],
                verdict=verdict,
                uncapped_verdict=uncapped,
                reasons=tuple(reasons),
                caveats=_caveats(member),
                generated_for=generated_for,
            )
            reports.append(report.model_copy(update={"report_hash": report.compute_hash()}))
    return tuple(reports)


def _caveats(item: StudyEstimate) -> tuple[str, ...]:
    notes = [
        "An association under the declared design; no causal claim without identification.",
        "Clusters, not events, are the independent units; events overlapping a window are dropped.",
    ]
    if item.grade == "exploratory":
        notes.append(
            f"Data mode '{item.data_mode}', unqualified sources or a retrospective freeze: "
            "effects are exploratory and "
            "the verdict is capped at inconclusive."
        )
    notes.append(
        "Controls may fall on windows of other exposures; clusters are not contiguous, so the "
        "stationary bootstrap treats them as adjacent; neighbouring placebos share controls."
    )
    if item.grade == "synthetic":
        notes.append("Synthetic data: tests the engine, evidence about nothing real.")
    return tuple(notes)


def reproduces(report: StudyReport, frozen: FrozenProtocol, data: StudyData) -> bool:
    """Whether re-running the estimate on the same inputs gives the same estimate."""

    return estimate(frozen, data) == report.estimate and report.compute_hash() == report.report_hash
