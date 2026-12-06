"""Factor dependence across cutoffs and sensitivity of fusion outcomes.

Dependence is measured on a development span and re-measured on a later holdout
span; a dependence that does not hold there is reported as unstable instead of
being folded into the weights. Methodology v1 records dependence, it does not
re-weight automatically: a weight change needs a new methodology version.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from itertools import combinations

from pydantic import ValidationError

from quantcore.intelligence.fusion import FusionMethodology, FusionReport
from quantcore.quantitative.metrics import PRECISION

_CONTEXT = Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True, slots=True)
class FactorDependence:
    left: str
    right: str
    development: Decimal | None
    development_samples: int
    holdout: Decimal | None
    holdout_samples: int
    dependent: bool
    stable: bool | None


def _pearson(pairs: Sequence[tuple[Decimal, Decimal]]) -> Decimal | None:
    n = len(pairs)
    mean_x = sum((x for x, _ in pairs), Decimal(0)) / n
    mean_y = sum((y for _, y in pairs), Decimal(0)) / n
    cov = sum(((x - mean_x) * (y - mean_y) for x, y in pairs), Decimal(0))
    var_x = sum(((x - mean_x) ** 2 for x, _ in pairs), Decimal(0))
    var_y = sum(((y - mean_y) ** 2 for _, y in pairs), Decimal(0))
    if var_x == 0 or var_y == 0:
        return None
    return cov / (var_x * var_y).sqrt()


type _Key = tuple[datetime, str, str, timedelta]


def factor_scores(reports: Sequence[FusionReport]) -> dict[_Key, dict[str, Decimal]]:
    """Direction factor scores per (cutoff, asset, market, horizon), any status.

    The correlation pools time and assets (a panel); one report per key is allowed.
    """

    table: dict[_Key, dict[str, Decimal]] = {}
    for report in reports:
        for item in report.assessments:
            key = (item.as_of, item.asset, item.market, item.horizon)
            if key in table:
                raise ValueError(f"two reports describe the same cutoff and asset: {key}")
            table[key] = {
                f.factor: f.score
                for f in item.factors
                if f.role == "direction" and f.score is not None
            }
    return table


def factor_dependence(
    reports: Sequence[FusionReport],
    split_at: datetime,
    *,
    threshold: Decimal = Decimal("0.7"),
    tolerance: Decimal = Decimal("0.3"),
    min_samples: int = 10,
) -> tuple[FactorDependence, ...]:
    """Pearson correlation of factor scores before ``split_at`` and from it onwards.

    No embargo separates the spans: evidence windows that straddle ``split_at``
    overlap both, so a caller wanting a gap must drop the cutoffs around it.
    """

    if not 0 < threshold <= 1 or tolerance < 0 or min_samples < 3:
        raise ValueError("invalid dependence thresholds")
    table = factor_scores(reports)
    names = sorted({name for scores in table.values() for name in scores})
    result = []
    with localcontext(_CONTEXT):
        for left, right in combinations(names, 2):
            spans: dict[bool, list[tuple[Decimal, Decimal]]] = {True: [], False: []}
            for (as_of, *_), scores in sorted(table.items()):
                if left in scores and right in scores:
                    spans[as_of < split_at].append((scores[left], scores[right]))
            dev, hold = spans[True], spans[False]
            dev_corr = _pearson(dev) if len(dev) >= min_samples else None
            hold_corr = _pearson(hold) if len(hold) >= min_samples else None
            dependent = dev_corr is not None and abs(dev_corr) >= threshold
            stable = None
            if dev_corr is not None and hold_corr is not None:
                stable = (abs(hold_corr) >= threshold) == dependent and abs(
                    hold_corr - dev_corr
                ) <= tolerance
            result.append(
                FactorDependence(
                    left, right, dev_corr, len(dev), hold_corr, len(hold), dependent, stable
                )
            )
    return tuple(result)


@dataclass(frozen=True, slots=True)
class FusionSensitivityPoint:
    parameter: str
    value: str
    ranking: tuple[str, ...] | None
    statuses: tuple[tuple[str, str], ...] | None


@dataclass(frozen=True, slots=True)
class FusionSensitivity:
    base_ranking: tuple[str, ...]
    base_statuses: tuple[tuple[str, str], ...]
    points: tuple[FusionSensitivityPoint, ...]

    @property
    def stability(self) -> Decimal | None:
        """Share of admissible perturbations that keep ranking and statuses."""

        admissible = [p for p in self.points if p.ranking is not None]
        if not admissible:
            return None
        same = sum(
            1
            for p in admissible
            if p.ranking == self.base_ranking and p.statuses == self.base_statuses
        )
        return Decimal(same) / len(admissible)


def _outcome(report: FusionReport) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    return report.ranking, tuple((a.asset, a.status) for a in report.assessments)


def fusion_sensitivity(
    run: Callable[[FusionMethodology], FusionReport],
    base: FusionMethodology,
    grid: Mapping[str, Sequence[object]],
) -> FusionSensitivity:
    """Fuse once per single-parameter change; invalid methodologies record None."""

    ranking, statuses = _outcome(run(base))
    points = []
    for name, values in grid.items():
        if name not in FusionMethodology.model_fields or name == "version":
            raise ValueError(f"unknown or fixed methodology field: {name}")
        for value in values:
            try:
                changed = FusionMethodology.model_validate(
                    {**base.model_dump(), name: value, "version": f"{base.version}+{name}={value}"}
                )
            except ValidationError:
                points.append(FusionSensitivityPoint(name, str(value), None, None))
                continue
            r, s = _outcome(run(changed))
            points.append(FusionSensitivityPoint(name, str(value), r, s))
    return FusionSensitivity(ranking, statuses, tuple(points))
