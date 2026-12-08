"""Wiring of the simulator to the Risk Engine, the causal replay and sensitivity (F5.2)."""

from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from quantcore.backtest.dataset import SeriesRef
from quantcore.backtest.replay import ReplayView
from quantcore.execution.model import ExecutionModel
from quantcore.execution.orders import Fill, Order
from quantcore.execution.simulator import ExecutionSimulator, SimulationError
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk.contracts import RiskPolicy
from quantcore.risk.decision import RiskDecision
from quantcore.strategy.contracts import StrategyDecision

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


def bracket_from_decision(
    decision: RiskDecision,
    intent: StrategyDecision,
    *,
    prefix: str,
    submitted_at: datetime,
    entry: Literal["market", "limit"] = "limit",
) -> tuple[Order, Order, Order]:
    """Entry, protective stop and target for an admitted decision, at the approved size.

    The stop and the target are reduce-only children of the entry and exclusive of each
    other (one-cancels-other). Prices are the Risk Engine's conservatively rounded
    references, so the loss it budgeted is the loss these orders can realize, apart
    from the gap and costs the model adds.
    """

    if decision.outcome not in ("approve", "reduce") or decision.sizing is None:
        raise SimulationError("only an approved or reduced decision becomes orders")
    if decision.intent_id != intent.decision_id or intent.status != "signal":
        raise SimulationError("the decision does not belong to this signal")
    if decision.direction is None:
        raise SimulationError("an approved decision has a direction")
    sizing = decision.sizing
    buy = decision.direction == "long"
    entry_id, stop_id, target_id = (f"{prefix}:{name}" for name in ("entry", "stop", "target"))
    common = {
        "venue": decision.venue,
        "market": decision.market,
        "instrument": decision.instrument,
        "quantity": sizing.approved_quantity,
        "submitted_at": submitted_at,
    }
    group = f"{prefix}:exit"
    return (
        Order(
            order_id=entry_id,
            side="buy" if buy else "sell",
            type=entry,
            limit_price=sizing.entry if entry == "limit" else None,
            expires_at=intent.valid_until,
            price_protection=sizing.max_entry_price if entry == "market" else None,
            risk_decision_id=decision.decision_id,
            **common,
        ),
        Order(
            order_id=stop_id,
            side="sell" if buy else "buy",
            type="stop",
            stop_price=sizing.stop,
            reduce_only=True,
            parent_id=entry_id,
            oco_group=group,
            **common,
        ),
        Order(
            order_id=target_id,
            side="sell" if buy else "buy",
            type="limit",
            limit_price=sizing.target,
            reduce_only=True,
            parent_id=entry_id,
            oco_group=group,
            **common,
        ),
    )


class BarFeed:
    """Hand the simulator each bar the replay made known, once, in availability order."""

    def __init__(self, series: Mapping[SeriesRef, str], window: int) -> None:
        if not series or window < 2:
            raise ValueError("a feed needs series and a window of at least two bars")
        self.series = dict(series)
        self.window = window
        self._last: dict[SeriesRef, datetime] = {}

    def pump(self, view: ReplayView, simulator: ExecutionSimulator) -> tuple[Fill, ...]:
        fresh: list[tuple[datetime, str, IndicatorBar]] = []
        for ref in sorted(self.series, key=lambda item: item.key):
            bars = view.bars(ref, self.window)
            last = self._last.get(ref)
            new = [bar for bar in bars if last is None or bar.open_at > last]
            if last is not None and len(new) == len(bars) == self.window:
                raise SimulationError("feed window too small: bars may have been skipped")
            if new:
                self._last[ref] = new[-1].open_at
            fresh.extend((bar.available_at, self.series[ref], bar) for bar in new)
        fills: list[Fill] = []
        for _, key, bar in sorted(fresh, key=lambda item: (item[0], item[1])):
            fills.extend(simulator.on_bar(key, bar))
        return tuple(fills)


class SensitivityPoint(BaseModel):
    model_config = _Frozen

    name: str
    model_fingerprint: str
    conservative: bool
    value: Decimal


class SensitivityReport(BaseModel):
    """The same scenario under several models: the spread is the stated uncertainty."""

    model_config = _Frozen

    points: tuple[SensitivityPoint, ...]
    low: Decimal
    high: Decimal
    spread: Decimal
    conservative_value: Decimal


def run_sensitivity(
    variants: Mapping[str, ExecutionModel], scenario: Callable[[ExecutionModel], Decimal]
) -> SensitivityReport:
    """Run ``scenario`` under each model; a conservative variant is required.

    ``scenario`` must build its own simulator and ledger from the model it receives and
    return one number, such as final equity.
    """

    points = tuple(
        SensitivityPoint(
            name=name,
            model_fingerprint=model.fingerprint(),
            conservative=model.conservative,
            value=scenario(model),
        )
        for name, model in sorted(variants.items())
    )
    conservative = [point for point in points if point.conservative]
    if not conservative:
        raise ValueError("a sensitivity run needs at least one conservative variant")
    values = [point.value for point in points]
    return SensitivityReport(
        points=points,
        low=min(values),
        high=max(values),
        spread=max(values) - min(values),
        conservative_value=min(point.value for point in conservative),
    )


def aligned_risk_policy(
    policy: RiskPolicy, model: ExecutionModel, *, expected_participation: Decimal
) -> RiskPolicy:
    """The policy with its per-side costs set from the execution model it will meet.

    The Risk Engine budgets ``fee_rate + slippage_rate`` per side, while the simulator
    charges the fee, half the spread, slippage and ``impact_rate * participation``. The
    policy rate becomes the worst fee (maker or taker) and the slippage rate becomes the
    sum of the other three at ``expected_participation``, the share of a bar's volume the
    order is expected to take. It is a declared premise: an order above it can still cost
    more, and ``max_participation`` of the model bounds it (see ``risk_cost_gap``).
    """

    if not 0 <= expected_participation <= model.max_participation:
        raise ValueError("expected participation must lie in [0, the model's maximum]")
    update = {
        "fee_rate": max(model.taker_fee_rate, model.maker_fee_rate),
        "slippage_rate": model.half_spread_rate
        + model.slippage_rate
        + model.impact_rate * expected_participation,
    }
    return RiskPolicy(**{**policy.model_dump(), **update})


def risk_cost_gap(policy: RiskPolicy, model: ExecutionModel) -> Decimal:
    """Worst per-side cost of the simulator minus the cost the policy budgets.

    Positive: the Risk Engine under-budgets costs even at the model's maximum
    participation. Zero or negative: the budget covers the model's per-side cost.
    """

    worst = (
        max(model.taker_fee_rate, model.maker_fee_rate)
        + model.half_spread_rate
        + model.slippage_rate
        + model.impact_rate * model.max_participation
    )
    return worst - (policy.fee_rate + policy.slippage_rate)
