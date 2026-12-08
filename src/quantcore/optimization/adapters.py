"""Adapters from F5 reports to the metrics a search selects on (F6.1).

``outcome_from_report`` exposes the net return, drawdown, cost drag and closed trades of
an ``ExperimentReport`` (plus the declared stability metric); it never exposes Sharpe as
an objective by itself, because a ratio of this kind alone must not select.
"""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from quantcore.optimization.contracts import GroupOutcome, TrialOutcome
from quantcore.performance.contracts import EquityPoint
from quantcore.performance.experiment import ExperimentReport

METRICS = ("net_return", "max_drawdown", "cost_drag", "closed_trades")


def subperiod_stability(points: Sequence[EquityPoint], blocks: int) -> Decimal | None:
    """Share of ``blocks`` equal-length sub-periods with a non-negative return (in [0, 1])."""

    if blocks < 2 or len(points) < blocks + 1:
        return None
    edges = [round(i * (len(points) - 1) / blocks) for i in range(blocks + 1)]
    wins = sum(
        1 for a, b in zip(edges, edges[1:], strict=False) if points[b].equity >= points[a].equity
    )
    return Decimal(wins) / Decimal(blocks)


def outcome_from_report(
    report: ExperimentReport,
    *,
    window_start: datetime,
    window_end: datetime,
    stability: Decimal | None = None,
    scenario: str = "base",
    groups: tuple[GroupOutcome, ...] = (),
    returns: tuple[Decimal, ...] = (),
) -> TrialOutcome:
    """Metrics of a report; undefined ones are left out so the trial fails loudly."""

    metrics: list[tuple[str, Decimal]] = []
    for name in METRICS:
        try:
            value = report.metric(name).value
        except KeyError:
            value = None
        if value is not None:
            metrics.append((name, value))
    if stability is not None:
        metrics.append(("stability", stability))
    return TrialOutcome(
        metrics=tuple(metrics),
        window_start=window_start,
        window_end=window_end,
        scenario=scenario,
        groups=groups,
        returns=returns,
    )
