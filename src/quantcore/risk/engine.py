"""Risk evaluation of one hypothetical strategy intent (F4.3).

``evaluate`` is a pure function of the request: the same intent, portfolio, market
snapshot, breaker state and policy give the same decision and the same next breaker
state. It fails closed: missing, stale or not-yet-visible inputs abstain, and every
refusal is explicit. Order of checks: visibility of state, intent status and
validity, strategy conflict, Market Fusion block, breaker, instrument and marks,
equity and drawdown, volatility, book, direction, correlation, references and
reward-to-risk, and finally the size caps. The strategy score is never read.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.risk.breaker import (
    BreakerState,
    advance_recovery,
    record_failure,
    record_success,
    reset,
    trip,
)
from quantcore.risk.contracts import (
    InstrumentSpec,
    MarketSnapshot,
    Observed,
    Portfolio,
    RiskPolicy,
    series_key,
)
from quantcore.risk.decision import Exposure, LimitCheck, Outcome, RiskDecision, Sizing
from quantcore.strategy.conflicts import Resolution
from quantcore.strategy.contracts import CONTEXT, StrategyDecision

_ZERO = Decimal(0)


class RiskRequest(BaseModel):
    """Everything one evaluation reads; nothing else influences the decision."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    as_of: UTCTimestamp
    policy: RiskPolicy
    portfolio: Portfolio
    market: MarketSnapshot
    breaker: BreakerState
    intent: StrategyDecision
    resolution: Resolution | None = None


@dataclass(frozen=True)
class _Cap:
    """``used + q * per_unit <= limit * (scale - q * scale_cost)``.

    ``scale_cost`` is nonzero for limits scaled by equity: entry costs reduce the
    equity the limit is measured against.
    """

    limit: Decimal
    unit: str
    scale: Decimal
    used: Decimal
    per_unit: Decimal
    scale_cost: Decimal = Decimal(0)

    def value(self, quantity: Decimal) -> Decimal:
        return (self.used + quantity * self.per_unit) / (self.scale - quantity * self.scale_cost)

    def quantity(self, lot: Decimal) -> Decimal:
        room = self.limit * self.scale - self.used
        quantity = _floor(max(room / (self.per_unit + self.limit * self.scale_cost), _ZERO), lot)
        # Guard against rounding in the quotient: the floored size must satisfy the limit.
        while quantity > 0 and self.value(quantity) > self.limit:
            quantity -= lot
        return quantity


class _Refuse(Exception):
    def __init__(
        self,
        outcome: Literal["reject", "abstain"],
        reasons: tuple[str, ...],
        explanation: str,
        *,
        failure: str | None = None,
        success: bool = False,
        tripped: str | None = None,
        sizing: Sizing | None = None,
        limits: tuple[LimitCheck, ...] = (),
    ) -> None:
        super().__init__(explanation)
        self.outcome = outcome
        self.reasons = reasons
        self.explanation = explanation
        self.failure = failure
        self.success = success
        self.tripped = tripped
        self.sizing = sizing
        self.limits = limits


def _abstain(reason: str, explanation: str, *, counted: bool = True) -> _Refuse:
    return _Refuse("abstain", (reason,), explanation, failure=reason if counted else None)


def _reject(reason: str, explanation: str, **kwargs: object) -> _Refuse:
    return _Refuse("reject", (reason,), explanation, success=True, **kwargs)  # type: ignore[arg-type]


def _floor(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def _ceil(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def _fresh(item: Observed | None, name: str, key: str, as_of: datetime, policy: RiskPolicy) -> None:
    if item is None:
        raise _abstain(f"{name}_missing:{key}", f"no {name} for {key} at the cutoff")
    if item.available_at > as_of:
        raise _abstain("input_not_visible", f"{name} for {key} is not visible at the cutoff")
    if as_of - item.observed_at > policy.max_input_age:
        raise _abstain(f"{name}_stale:{key}", f"{name} for {key} is older than the policy allows")


def _assumptions(policy: RiskPolicy) -> tuple[str, ...]:
    return (
        f"fee_rate={policy.fee_rate} and slippage_rate={policy.slippage_rate} per side",
        f"stop fill assumed {policy.stop_gap_rate} beyond the rounded stop",
        f"entry sized {policy.entry_gap_rate} beyond the rounded entry (market gap)",
        "exposure of the new position at the larger of rounded entry and mark",
        f"entry within {policy.max_entry_deviation} of the mark, never better than it",
        "volatility, correlation and book are inputs as supplied, not estimated here",
        f"missing or stale correlation handled as {policy.missing_correlation}",
    )


def _signed(spec: InstrumentSpec, quantity: Decimal, mark: Decimal, entry: Decimal) -> Decimal:
    """Contribution of a position to equity: asset value, or margin P&L."""

    return quantity * mark if spec.settlement == "asset" else quantity * (mark - entry)


class _Assessment:
    def __init__(self, request: RiskRequest) -> None:
        self.request = request
        self.policy = request.policy
        self.portfolio = request.portfolio
        self.market = request.market
        self.intent = request.intent
        self.as_of = request.as_of
        self.key = series_key(self.intent.venue, self.intent.market, self.intent.instrument)
        self.inputs_ok = False

    def run(self) -> tuple[Outcome, tuple[str, ...], Sizing, tuple[LimitCheck, ...], Exposure, str]:
        self._visibility()
        self._intent()
        if self.request.breaker.status == "tripped":
            reasons = ", ".join(self.request.breaker.reasons)
            raise _reject("breaker_tripped", f"circuit breaker tripped ({reasons})")
        spec, marks = self._marks()
        equity, drawdown = self._equity(marks)
        self._volatility()
        book = self._book()
        self.inputs_ok = True
        sign = self._direction(spec)
        correlated = self._correlated(marks, sign)
        return self._size(spec, marks, equity, drawdown, book, correlated)

    def _visibility(self) -> None:
        late = [
            name
            for name, at in (
                ("breaker", self.request.breaker.since),
                ("portfolio", self.portfolio.as_of),
                ("market snapshot", self.market.as_of),
            )
            if at > self.as_of
        ]
        if late:
            raise _abstain(
                "input_not_visible", f"{', '.join(late)} after the cutoff", counted=False
            )
        for name, at in (("portfolio", self.portfolio.as_of), ("market", self.market.as_of)):
            if self.as_of - at > self.policy.max_input_age:
                raise _abstain("state_stale", f"{name} state older than the policy allows")

    def _intent(self) -> None:
        intent = self.intent
        if intent.status != "signal":
            raise _abstain("intent_not_signal", f"intent is {intent.status}", counted=False)
        assert intent.available_at is not None and intent.valid_until is not None
        if intent.as_of > self.as_of or intent.available_at > self.as_of:
            raise _abstain("input_not_visible", "intent not visible at the cutoff", counted=False)
        if intent.valid_until <= self.as_of:
            raise _abstain("intent_expired", "intent validity ended", counted=False)
        resolution = self.request.resolution
        if resolution is not None:
            if (resolution.instrument, resolution.market, resolution.as_of) != (
                intent.instrument,
                intent.market,
                intent.as_of,
            ):
                raise ValueError("the resolution refers to another series or cutoff")
            if resolution.status == "conflict":
                raise _reject("strategy_conflict", f"strategies conflict: {resolution.reason}")
            if resolution.selected != intent.decision_id:
                raise ValueError("the intent is not the decision the resolution selected")
        if intent.fusion is not None and intent.fusion.abstention:
            raise _reject(
                "fusion_blocked", f"Market Fusion abstained: {', '.join(intent.fusion.abstention)}"
            )

    def _marks(self) -> tuple[InstrumentSpec, dict[str, Decimal]]:
        keys = [item.key for item in self.portfolio.positions]
        if self.key not in keys:
            keys.append(self.key)
        marks: dict[str, Decimal] = {}
        for key in keys:
            if self.market.spec(key) is None:
                raise _abstain(f"instrument_unspecified:{key}", f"no instrument spec for {key}")
            mark = self.market.mark(key)
            _fresh(mark, "mark", key, self.as_of, self.policy)
            assert mark is not None
            marks[key] = mark.price
        spec = self.market.spec(self.key)
        assert spec is not None
        return spec, marks

    def _equity(self, marks: dict[str, Decimal]) -> tuple[Decimal, Decimal]:
        with localcontext(CONTEXT):
            equity = self.portfolio.cash + sum(
                (
                    _signed(self._spec(p.key), p.quantity, marks[p.key], p.entry_price)
                    for p in self.portfolio.positions
                ),
                _ZERO,
            )
            if equity <= 0:
                raise _reject(
                    "equity_nonpositive", f"equity {equity} is not positive", tripped="equity"
                )
            peak = max(self.portfolio.peak_equity, equity)
            drawdown = 1 - equity / peak
        if drawdown >= self.policy.max_drawdown:
            raise _reject(
                "drawdown_limit",
                f"drawdown {drawdown} reached the limit {self.policy.max_drawdown}",
                tripped="drawdown_limit",
            )
        return equity, drawdown

    def _spec(self, key: str) -> InstrumentSpec:
        spec = self.market.spec(key)
        assert spec is not None
        return spec

    def _volatility(self) -> None:
        item = self.market.volatility(self.key)
        _fresh(item, "volatility", self.key, self.as_of, self.policy)
        assert item is not None
        if item.horizon != self.intent.horizon:
            raise _abstain(
                f"volatility_missing:{self.key}", "no volatility over the intent horizon"
            )
        if item.value > self.policy.max_volatility:
            raise _reject(
                "volatility_limit",
                f"volatility {item.value} above the limit {self.policy.max_volatility}",
            )

    def _book(self) -> Decimal | None:
        item = self.market.book(self.key)
        if item is None and not self.policy.require_book:
            return None
        _fresh(item, "book", self.key, self.as_of, self.policy)
        assert item is not None
        if item.spread_rate > self.policy.max_spread_rate:
            raise _reject(
                "book_fragile:spread",
                f"spread {item.spread_rate} above the limit {self.policy.max_spread_rate}",
            )
        if item.depth_notional == 0:
            raise _reject("book_fragile:depth", "no visible depth on the side to consume")
        return item.depth_notional

    def _direction(self, spec: InstrumentSpec) -> int:
        sign = 1 if self.intent.direction == "long" else -1
        if sign < 0 and (spec.settlement == "asset" or not self.policy.allow_short):
            raise _reject("short_not_permitted", f"short not permitted for {self.key}")
        existing = self.portfolio.position(self.key)
        if existing is not None and (existing.quantity > 0) != (sign > 0):
            raise _reject("opposes_open_position", f"opposite position open in {self.key}")
        return sign

    def _correlated(self, marks: dict[str, Decimal], sign: int) -> Decimal:
        """Notional of open positions moving with the intent (same instrument included)."""

        total = _ZERO
        for position in self.portfolio.positions:
            notional = abs(position.quantity) * marks[position.key]
            if position.key == self.key:
                total += notional
                continue
            reading = self.market.correlation(self.key, position.key)
            usable = (
                reading is not None
                and reading.available_at <= self.as_of
                and self.as_of - reading.window_end <= self.policy.max_input_age
            )
            if reading is not None and usable:
                rho = reading.value
            elif self.policy.missing_correlation == "abstain":
                raise _abstain(
                    f"correlation_missing:{position.key}",
                    f"no usable correlation between {self.key} and {position.key}",
                )
            else:
                # Unknown dependence: counted whatever its sign (worst case).
                total += notional
                continue
            same_way = (position.quantity > 0) == ((rho >= 0) == (sign > 0))
            if abs(rho) >= self.policy.correlation_threshold and same_way:
                total += notional
        return total

    def _size(
        self,
        spec: InstrumentSpec,
        marks: dict[str, Decimal],
        equity: Decimal,
        drawdown: Decimal,
        depth: Decimal | None,
        correlated: Decimal,
    ) -> tuple[Outcome, tuple[str, ...], Sizing, tuple[LimitCheck, ...], Exposure, str]:
        policy, intent = self.policy, self.intent
        references = intent.references
        assert references is not None
        long = intent.direction == "long"
        tick, lot = spec.tick_size, spec.lot_size
        mark = marks[self.key]
        with localcontext(CONTEXT):
            beyond = (
                mark <= references.stop or mark >= references.target
                if long
                else mark >= references.stop or mark <= references.target
            )
            if beyond:
                raise _reject(
                    "invalidated_by_mark", f"mark {mark} already beyond the stop or target"
                )
            deviation = abs(references.entry - mark) / mark
            if deviation > policy.max_entry_deviation:
                raise _reject(
                    "entry_far_from_mark",
                    f"entry {references.entry} deviates {deviation} from mark {mark}",
                )
            # Conservative: entry never better than the mark, then rounded against us;
            # wider stop, nearer target.
            raw_entry = max(references.entry, mark) if long else min(references.entry, mark)
            entry = _ceil(raw_entry, tick) if long else _floor(raw_entry, tick)
            stop = _floor(references.stop, tick) if long else _ceil(references.stop, tick)
            target = _floor(references.target, tick) if long else _ceil(references.target, tick)
            if stop <= 0 or target <= 0 or not (stop < entry if long else entry < stop):
                raise _reject("invalid_references", "rounded stop or target is not usable")
            # A market order fills at the next open, which can gap past the reference:
            # size against the worst entry the policy admits, and cap the fill there.
            worst = entry * (1 + policy.entry_gap_rate if long else 1 - policy.entry_gap_rate)
            costed = max(entry, worst)
            price = max(entry, mark, worst)
            cost_rate = policy.fee_rate + policy.slippage_rate
            stop_fill = stop * (1 - policy.stop_gap_rate if long else 1 + policy.stop_gap_rate)
            loss_per_unit = abs(worst - stop_fill) + (worst + stop_fill) * cost_rate
            reward_per_unit = (target - worst if long else worst - target) - (
                worst + target
            ) * cost_rate
            reward_to_risk = reward_per_unit / loss_per_unit
            budget = equity * policy.risk_per_trade
            requested = _floor(budget / loss_per_unit, lot)

            def sizing(quantity: Decimal) -> Sizing:
                return Sizing(
                    entry=entry,
                    max_entry_price=worst,
                    stop=stop,
                    target=target,
                    stop_fill=stop_fill,
                    loss_per_unit=loss_per_unit,
                    reward_per_unit=reward_per_unit,
                    reward_to_risk=reward_to_risk,
                    risk_budget=budget,
                    requested_quantity=requested,
                    approved_quantity=quantity,
                    notional=quantity * price,
                    estimated_costs=quantity * (entry + stop_fill) * cost_rate,
                    potential_loss=quantity * loss_per_unit,
                )

            if reward_to_risk < policy.min_reward_to_risk:
                raise _reject(
                    "reward_to_risk",
                    f"net reward-to-risk {reward_to_risk} below {policy.min_reward_to_risk}",
                    sizing=sizing(_ZERO),
                )
            caps = self._caps(
                spec, marks, equity, depth, correlated, costed, price, budget, loss_per_unit
            )
            capped = {name: cap.quantity(lot) for name, cap in caps.items()}
            approved = min([requested, *capped.values()])
            binding = tuple(
                name for name, cap in capped.items() if cap == approved and approved < requested
            )
            too_small = approved < spec.min_quantity or approved * price < spec.min_notional
            evaluated = requested if too_small else approved
            limits = tuple(
                LimitCheck(
                    name=name,
                    limit=cap.limit,
                    value=cap.value(evaluated),
                    unit=cap.unit,
                    max_quantity=capped[name],
                    passed=evaluated <= capped[name] and cap.value(evaluated) <= cap.limit,
                    binding=name in binding,
                )
                for name, cap in caps.items()
            )
            if too_small:
                if binding:
                    raise _Refuse(
                        "reject",
                        tuple(f"limit_exhausted:{name}" for name in binding),
                        f"limits leave {approved}, below the instrument minimum",
                        success=True,
                        sizing=sizing(_ZERO),
                        limits=limits,
                    )
                raise _reject(
                    "below_minimum",
                    f"risk budget sizes {requested}, below the instrument minimum",
                    sizing=sizing(_ZERO),
                    limits=limits,
                )
            exposure = self._exposure(spec, marks, equity, drawdown, approved, costed, price)
        if approved == requested:
            outcome: Outcome = "approve"
            reasons: tuple[str, ...] = ("within_limits",)
            text = f"approved {approved} within every limit"
        else:
            outcome, reasons = "reduce", tuple(f"reduced:{name}" for name in binding)
            text = f"reduced from {requested} to {approved} by {', '.join(binding)}"
        return outcome, reasons, sizing(approved), limits, exposure, text

    def _caps(
        self,
        spec: InstrumentSpec,
        marks: dict[str, Decimal],
        equity: Decimal,
        depth: Decimal | None,
        correlated: Decimal,
        entry: Decimal,
        price: Decimal,
        budget: Decimal,
        loss_per_unit: Decimal,
    ) -> dict[str, _Cap]:
        """Exposure limits at ``price`` against equity net of the entry costs."""

        policy = self.policy
        notionals = {p.key: abs(p.quantity) * marks[p.key] for p in self.portfolio.positions}
        market = (self.intent.venue, self.intent.market)
        same_market = sum(
            (notionals[p.key] for p in self.portfolio.positions if (p.venue, p.market) == market),
            _ZERO,
        )
        share = "fraction_of_equity"
        cost_rate = policy.fee_rate + policy.slippage_rate
        drag = entry * cost_rate
        caps = {
            "instrument_exposure": _Cap(
                policy.max_instrument_exposure,
                share,
                equity,
                notionals.get(self.key, _ZERO),
                price,
                drag,
            ),
            "market_exposure": _Cap(
                policy.max_market_exposure, share, equity, same_market, price, drag
            ),
            "leverage": _Cap(
                policy.max_leverage,
                "gross_over_equity",
                equity,
                sum(notionals.values(), _ZERO),
                price,
                drag,
            ),
            "correlated_exposure": _Cap(
                policy.max_correlated_exposure, share, equity, correlated, price, drag
            ),
        }
        currency = self.portfolio.currency
        per_unit = entry * (1 + cost_rate) if spec.settlement == "asset" else entry * cost_rate
        if per_unit > 0:
            caps["cash"] = _Cap(self.portfolio.cash, currency, Decimal(1), _ZERO, per_unit)
        if depth is not None:
            caps["book_depth"] = _Cap(
                policy.max_depth_share, "fraction_of_visible_depth", depth, _ZERO, price
            )
        if self.request.breaker.status == "recovering":
            caps["breaker_recovering"] = _Cap(
                budget * policy.recovery_size_fraction, currency, Decimal(1), _ZERO, loss_per_unit
            )
        return caps

    def _exposure(
        self,
        spec: InstrumentSpec,
        marks: dict[str, Decimal],
        equity: Decimal,
        drawdown: Decimal,
        quantity: Decimal,
        entry: Decimal,
        price: Decimal,
    ) -> Exposure:
        sign = 1 if self.intent.direction == "long" else -1
        notional = quantity * price
        cost = quantity * entry * (self.policy.fee_rate + self.policy.slippage_rate)
        signed: dict[str, Decimal] = {
            p.key: p.quantity * marks[p.key] for p in self.portfolio.positions
        }
        signed[self.key] = signed.get(self.key, _ZERO) + sign * notional
        markets: dict[str, Decimal] = {}
        for key, value in signed.items():
            venue, market, _ = key.split("|", 2)
            markets[f"{venue}|{market}"] = markets.get(f"{venue}|{market}", _ZERO) + abs(value)
        paid = quantity * entry if spec.settlement == "asset" else _ZERO
        cash = self.portfolio.cash - cost - paid
        after = equity - cost
        gross = sum((abs(value) for value in signed.values()), _ZERO)
        return Exposure(
            equity=after,
            cash=cash,
            gross=gross,
            net=sum(signed.values(), _ZERO),
            leverage=gross / after,
            drawdown=drawdown,
            by_instrument=tuple(sorted(signed.items())),
            by_market_gross=tuple(sorted(markets.items())),
        )


def evaluate(request: RiskRequest) -> RiskDecision:
    """Decide the admissibility of one intent and the breaker state after it."""

    policy, intent, breaker = request.policy, request.intent, request.breaker
    base = {
        "as_of": request.as_of,
        "policy_version": policy.version,
        "policy_fingerprint": policy.fingerprint(),
        "intent_id": intent.decision_id,
        "strategy": f"{intent.strategy}@{intent.strategy_version}",
        "venue": intent.venue,
        "market": intent.market,
        "instrument": intent.instrument,
        "direction": intent.direction,
        "portfolio_fingerprint": request.portfolio.fingerprint(),
        "market_fingerprint": request.market.fingerprint(),
        "breaker_before": breaker.fingerprint(),
        "assumptions": _assumptions(policy),
    }
    assessment = _Assessment(request)
    try:
        outcome, reasons, sizing, limits, exposure, text = assessment.run()
    except _Refuse as refusal:
        after = breaker
        if refusal.tripped is not None:
            after = trip(after, request.as_of, refusal.tripped)
        if refusal.failure is not None:
            after = record_failure(after, policy, request.as_of, refusal.failure)
        elif refusal.success and assessment.inputs_ok:
            # Only an evaluation over valid market inputs clears the failure count.
            after = record_success(after)
        return RiskDecision.model_validate(
            base
            | {
                "outcome": refusal.outcome,
                "reason_codes": refusal.reasons,
                "sizing": refusal.sizing,
                "limits": refusal.limits,
                "breaker_after": after,
                "explanation": refusal.explanation,
            }
        )
    after = advance_recovery(record_success(breaker), request.as_of)
    return RiskDecision.model_validate(
        base
        | {
            "outcome": outcome,
            "reason_codes": reasons,
            "sizing": sizing,
            "limits": limits,
            "exposure_after": exposure,
            "breaker_after": after,
            "explanation": text,
        }
    )


def current_drawdown(
    policy: RiskPolicy, portfolio: Portfolio, market: MarketSnapshot, as_of: datetime
) -> Decimal:
    """Drawdown of the hypothetical book from fresh marks; raises if they are unusable."""

    marks: dict[str, Decimal] = {}
    for position in portfolio.positions:
        spec, mark = market.spec(position.key), market.mark(position.key)
        if spec is None:
            raise ValueError(f"no instrument spec for {position.key}")
        try:
            _fresh(mark, "mark", position.key, as_of, policy)
        except _Refuse as refusal:
            raise ValueError(refusal.explanation) from None
        assert mark is not None
        marks[position.key] = mark.price
    if portfolio.as_of > as_of or as_of - portfolio.as_of > policy.max_input_age:
        raise ValueError("portfolio state is not current at the reset instant")
    with localcontext(CONTEXT):
        equity = portfolio.cash + sum(
            (
                _signed(market.spec(p.key), p.quantity, marks[p.key], p.entry_price)  # type: ignore[arg-type]
                for p in portfolio.positions
            ),
            _ZERO,
        )
        if equity <= 0:
            return Decimal(1)
        return max(_ZERO, 1 - equity / max(portfolio.peak_equity, equity))


def reset_breaker(
    state: BreakerState,
    policy: RiskPolicy,
    at: datetime,
    operator: str,
    portfolio: Portfolio,
    market: MarketSnapshot,
) -> BreakerState:
    """Explicit reset with the drawdown computed from the book, never supplied."""

    return reset(state, policy, at, operator, current_drawdown(policy, portfolio, market, at))
