"""Robustness of a selection (F6.2): sensitivity, efficiency, multiplicity, stress, groups.

Every figure is a value or an explicit reason it is undefined; sample minima leave a figure
undefined instead of producing a number from too little data.

* **Sensitivity.** The neighbours of the selected point differ by one step in one ordered
  parameter (or by one categorical value is *not* a neighbour). A neighbour is *stable* when
  it is feasible and its net return is not below the selected one by more than
  ``tolerance * |selected|`` (at least 0.0001); ``stable_share`` needs ``min_neighbors``
  evaluated neighbours. A narrow peak (low share) is a sign of overfitting.
* **Efficiency.** Mean out-of-sample net return per day over mean in-sample net return per
  day of the selected points (linear scaling by window length; undefined when the in-sample
  rate is not positive).
* **Multiplicity.** The bootstrap p-value (floored at the sign-flip minimum ``2**-n``, since
  a bootstrap over few folds is anticonservative) of "mean out-of-sample return <= 0" is multiplied
  by the number of candidates the selection looked at and by the declared family size
  (Bonferroni, deliberately conservative) and capped at 1.
* **Stress and groups.** Mean out-of-sample net return per declared stress scenario, and the
  share of regime/asset groups with positive mean return (groups with enough trades only).
"""

from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal, localcontext

from pydantic import BaseModel, ConfigDict

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.eventstudy.stats import bootstrap_p_value
from quantcore.execution.model import CONTEXT
from quantcore.optimization.contracts import ObjectiveSpec
from quantcore.optimization.search import SearchResult
from quantcore.optimization.space import ParameterSpace, Point
from quantcore.performance.bootstrap import bootstrap_interval
from quantcore.performance.contracts import Interval, PerformanceSpec
from quantcore.risk.contracts import Text
from quantcore.validation.protocol import ApprovalCriteria, ValidationProtocol
from quantcore.validation.walk_forward import WalkForwardResult, WindowResult

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
MIN_TOLERANCE = Decimal("0.0001")


class Neighbor(BaseModel):
    model_config = _Frozen

    parameter: Text
    value: Text
    net_return: ExactDecimal
    feasible: bool
    stable: bool


class Sensitivity(BaseModel):
    model_config = _Frozen

    declared: int
    neighbors: tuple[Neighbor, ...]
    stable_share: ExactDecimal | None
    worst_drop: ExactDecimal | None
    undefined_reason: Text | None


class GroupSummary(BaseModel):
    model_config = _Frozen

    dimension: Text
    group: Text
    folds: int
    trades: int
    mean_net_return: ExactDecimal | None


class StressSummary(BaseModel):
    model_config = _Frozen

    scenario: Text
    folds: int
    mean_net_return: ExactDecimal | None


class Robustness(BaseModel):
    model_config = _Frozen

    folds_total: int
    folds_selected: int
    folds_evaluated: int
    oos_trades: int
    oos_mean_net_return: ExactDecimal | None
    in_sample_mean_net_return: ExactDecimal | None
    efficiency: ExactDecimal | None
    efficiency_reason: Text | None
    interval: Interval
    p_value: ExactDecimal | None
    adjusted_p: ExactDecimal | None
    candidates: int
    free_parameters: int
    sensitivity: Sensitivity
    stress: tuple[StressSummary, ...]
    groups: tuple[GroupSummary, ...]


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    with localcontext(CONTEXT):
        return sum(values, Decimal(0)) / len(values)


def sensitivity(
    space: ParameterSpace,
    search: SearchResult,
    objectives: ObjectiveSpec,
    selected: Point,
    criteria: ApprovalCriteria,
) -> Sensitivity:
    """Neighbours of ``selected`` among the evaluated trials of ``search``."""

    by_point = {r.point: r for r in search.records if r.status == "ok" and r.outcome}
    chosen = by_point.get(selected)
    if chosen is None or chosen.outcome is None:
        return Sensitivity(
            declared=0,
            neighbors=(),
            stable_share=None,
            worst_drop=None,
            undefined_reason="selected_point_not_among_the_trials",
        )
    base = chosen.outcome.as_dict()["net_return"]
    floor = base - max(abs(base) * criteria.sensitivity_tolerance, MIN_TOLERANCE)
    current = dict(selected)
    declared = 0
    found: list[Neighbor] = []
    for spec in space.parameters:
        if not spec.ordered or len(spec.values) < 2:
            continue
        i = spec.values.index(current[spec.name])
        for j in (i - 1, i + 1):
            if not 0 <= j < len(spec.values):
                continue
            neighbor = {**current, spec.name: spec.values[j]}
            if not space.is_valid(neighbor):
                continue
            declared += 1
            record = by_point.get(tuple((n, neighbor[n]) for n in space.names))
            if record is None or record.outcome is None:
                continue
            metrics = record.outcome.as_dict()
            feasible = objectives.feasible(metrics)
            found.append(
                Neighbor(
                    parameter=spec.name,
                    value=spec.values[j],
                    net_return=metrics["net_return"],
                    feasible=feasible,
                    stable=feasible and metrics["net_return"] >= floor,
                )
            )
    if len(found) < criteria.min_neighbors:
        return Sensitivity(
            declared=declared,
            neighbors=tuple(found),
            stable_share=None,
            worst_drop=None,
            undefined_reason=f"insufficient_neighbors: {len(found)} < {criteria.min_neighbors}",
        )
    with localcontext(CONTEXT):
        share = Decimal(sum(1 for n in found if n.stable)) / Decimal(len(found))
    worst = max(base - n.net_return for n in found)
    return Sensitivity(
        declared=declared,
        neighbors=tuple(found),
        stable_share=share,
        worst_drop=max(worst, Decimal(0)),
        undefined_reason=None,
    )


def _net_return(result: WindowResult | None) -> Decimal | None:
    if result is None or result.outcome is None:
        return None
    return result.outcome.as_dict().get("net_return")


def assess(
    protocol: ValidationProtocol,
    walk_forward: WalkForwardResult,
    final_search: SearchResult,
    selected: Point | None,
) -> Robustness:
    """Out-of-sample aggregates and robustness figures of the walk-forward and the search."""

    criteria = protocol.criteria
    folds = walk_forward.folds
    selected_folds = [f for f in folds if f.selected_point is not None]
    evaluated = [f for f in selected_folds if _net_return(f.oos) is not None]
    oos = [r for f in evaluated if (r := _net_return(f.oos)) is not None]
    ins = [
        f.in_sample.as_dict()["net_return"]
        for f in evaluated
        if f.in_sample is not None and "net_return" in f.in_sample.as_dict()
    ]
    # Efficiency compares per-day rates (linear scaling), since train and validation differ.
    day = Decimal(86400)
    oos_rate = [
        r / Decimal(str(f.fold.validation.length.total_seconds())) * day
        for f in evaluated
        if (r := _net_return(f.oos)) is not None
    ]
    in_rate = [
        f.in_sample.as_dict()["net_return"]
        / Decimal(str(f.fold.train.length.total_seconds()))
        * day
        for f in evaluated
        if f.in_sample is not None and "net_return" in f.in_sample.as_dict()
    ]
    trades = 0
    for f in evaluated:
        if f.oos and f.oos.outcome:
            trades += int(f.oos.outcome.as_dict()[protocol.search.objectives.sample_metric])
    spec = PerformanceSpec(
        confidence=protocol.confidence, resamples=protocol.resamples, seed=protocol.seed
    )
    interval = bootstrap_interval(
        "oos_mean_net_return",
        oos,
        lambda v: _mean(v),
        spec,
        method="iid",
        minimum=criteria.min_folds,
    )
    candidates = max(1, final_search.selection.evaluated)
    p_value: Decimal | None = None
    adjusted: Decimal | None = None
    if len(oos) >= criteria.min_folds:
        p_value = bootstrap_p_value(oos, spec, sign=1, two_sided=False)
        if p_value is not None:
            p_value = max(p_value, Decimal(1) / Decimal(2 ** len(oos)))
            adjusted = min(Decimal(1), p_value * candidates * protocol.family_size)
    mean_oos, mean_in = _mean(oos), _mean(ins)
    rate_oos, rate_in = _mean(oos_rate), _mean(in_rate)
    efficiency: Decimal | None = None
    reason: str | None = None
    if rate_oos is None or rate_in is None:
        reason = "no_evaluated_fold"
    elif rate_in <= 0:
        reason = "in_sample_mean_not_positive"
    else:
        with localcontext(CONTEXT):
            efficiency = rate_oos / rate_in
    sens = (
        sensitivity(
            protocol.search.space, final_search, protocol.search.objectives, selected, criteria
        )
        if selected is not None
        else Sensitivity(
            declared=0,
            neighbors=(),
            stable_share=None,
            worst_drop=None,
            undefined_reason="nothing_selected",
        )
    )
    stress: list[StressSummary] = []
    for index, scenario in enumerate(protocol.stress):
        values = [
            r
            for f in evaluated
            if len(f.stress) > index and (r := _net_return(f.stress[index])) is not None
        ]
        stress.append(
            StressSummary(scenario=scenario.name, folds=len(values), mean_net_return=_mean(values))
        )
    grouped: dict[tuple[str, str], list[tuple[Decimal | None, int]]] = defaultdict(list)
    for f in evaluated:
        if f.oos and f.oos.outcome:
            for g in f.oos.outcome.groups:
                grouped[(g.dimension, g.group)].append((g.net_return, g.trades))
    groups = tuple(
        GroupSummary(
            dimension=dim,
            group=name,
            folds=len(items),
            trades=sum(t for _, t in items),
            mean_net_return=_mean([r for r, _ in items if r is not None]),
        )
        for (dim, name), items in sorted(grouped.items())
    )
    return Robustness(
        folds_total=len(folds),
        folds_selected=len(selected_folds),
        folds_evaluated=len(evaluated),
        oos_trades=trades,
        oos_mean_net_return=mean_oos,
        in_sample_mean_net_return=mean_in,
        efficiency=efficiency,
        efficiency_reason=reason,
        interval=interval,
        p_value=p_value,
        adjusted_p=adjusted,
        candidates=candidates,
        free_parameters=protocol.search.space.free_parameters(),
        sensitivity=sens,
        stress=tuple(stress),
        groups=groups,
    )
