"""Record how a classification responds to explicit threshold perturbations."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from pydantic import BaseModel, ValidationError

from quantcore.intelligence.evidence import MarketEvidence


@dataclass(frozen=True, slots=True)
class SensitivityPoint:
    parameter: str
    value: str
    state: str | None


@dataclass(frozen=True, slots=True)
class SensitivityReport:
    base_state: str
    points: tuple[SensitivityPoint, ...]

    @property
    def stability(self) -> Decimal:
        """Share of admissible perturbations that keep the base state."""

        admissible = [point for point in self.points if point.state is not None]
        if not admissible:
            return Decimal(0)
        same = sum(1 for point in admissible if point.state == self.base_state)
        return Decimal(same) / len(admissible)


def threshold_sensitivity[C: BaseModel](
    classify: Callable[[C], MarketEvidence],
    base: C,
    grid: Mapping[str, Sequence[object]],
) -> SensitivityReport:
    """Classify once per single-parameter change; invalid configurations record None."""

    reference = classify(base)
    points = []
    for name, values in grid.items():
        if name not in type(base).model_fields:
            raise ValueError(f"unknown configuration field: {name}")
        for value in values:
            try:
                config = type(base).model_validate({**base.model_dump(), name: value})
            except ValidationError:
                points.append(SensitivityPoint(name, str(value), None))
                continue
            points.append(SensitivityPoint(name, str(value), classify(config).state))
    return SensitivityReport(reference.state, tuple(points))
