"""Versioned map from published evidence states to Market Fusion factors.

Each rule names the economic factor a method measures and what the fusion may read
from its state: a directional vote in ``[-1, 1]``, a risk level in one dimension, or
context only. ``None`` votes mean "observed, but without a directional reading".

Methodology v1 reads direction only from price structure, trade flow and book
imbalance. Derivatives, liquidations, anomalies, cross-venue and session evidence
enter as risk or context: F3 has no out-of-sample evidence for the sign of their
effect, and assigning one would be an untested hypothesis (F5 decides).
"""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from quantcore.intelligence import (
    anomaly_candles,
    anomaly_flow,
    cross_venue,
    derivatives_positioning,
    derivatives_stress,
    flow_book,
    flow_external,
    flow_trades,
    regime_levels,
    regime_mtf,
    regime_trend,
    regime_volatility,
    session_metrics,
)
from quantcore.intelligence.engine import Method

type Dimension = Literal["market", "liquidity", "event", "quality"]
type RiskLevel = Literal["low", "elevated", "high"]
type Role = Literal["direction", "risk", "context", "absence_contract"]

RULES_VERSION = "1"
DIMENSIONS: tuple[Dimension, ...] = ("market", "liquidity", "event", "quality")
RISK_ORDER: dict[str, int] = {"unknown": -1, "low": 0, "elevated": 1, "high": 2}
DIRECTION_FACTORS: tuple[str, ...] = (
    "price_trend",
    "price_reversal",
    "order_flow",
    "book_imbalance",
)

_UP = Decimal(1)
_DOWN = Decimal(-1)
_FLAT = Decimal(0)
_HALF_UP = Decimal("0.5")
_HALF_DOWN = Decimal("-0.5")


@dataclass(frozen=True, slots=True)
class MethodRule:
    """How fusion v1 reads one method version."""

    family: str
    method: str
    version: str
    factor: str
    role: Role
    votes: Mapping[str, Decimal | None] = field(default_factory=dict)
    dimension: Dimension | None = None
    risks: Mapping[str, RiskLevel] = field(default_factory=dict)
    contradictions: Mapping[str, str] = field(default_factory=dict)
    fragility: frozenset[str] = frozenset()

    @property
    def key(self) -> tuple[str, str, str]:
        return self.family, self.method, self.version


def _direction(
    method: Method,
    factor: str,
    votes: Mapping[str, Decimal | None],
    contradictions: Mapping[str, str] | None = None,
) -> MethodRule:
    if frozenset(votes) != method.states:
        raise RuntimeError(f"{method.name}: direction votes must cover the declared states")
    return MethodRule(
        method.family,
        method.name,
        method.version,
        factor,
        "direction",
        votes=votes,
        contradictions=contradictions or {},
    )


def _risk(
    method: Method,
    factor: str,
    dimension: Dimension,
    risks: Mapping[str, RiskLevel],
    *,
    contradictions: Mapping[str, str] | None = None,
    fragility: frozenset[str] = frozenset(),
) -> MethodRule:
    return MethodRule(
        method.family,
        method.name,
        method.version,
        factor,
        "risk",
        dimension=dimension,
        risks=risks,
        contradictions=contradictions or {},
        fragility=fragility,
    )


def _context(method: Method, factor: str) -> MethodRule:
    return MethodRule(
        method.family,
        method.name,
        method.version,
        factor,
        "context",
        votes=dict.fromkeys(method.states),
    )


def _absence(family: str, method: str, factor: str) -> MethodRule:
    return MethodRule(family, method, "0", factor, "absence_contract")


def _levels(method: Method, high: set[str], elevated: set[str]) -> dict[str, RiskLevel]:
    unknown = (high | elevated) - method.states
    if unknown:
        raise RuntimeError(f"{method.name}: undeclared states {sorted(unknown)}")
    return {
        state: "high" if state in high else "elevated" if state in elevated else "low"
        for state in method.states
    }


_MTF = Method(
    "multi_timeframe", regime_mtf.METHOD, regime_mtf.VERSION, frozenset(regime_mtf.STATES)
)
_d = derivatives_positioning
_s = derivatives_stress
_a = anomaly_candles
_f = anomaly_flow

RULES: tuple[MethodRule, ...] = (
    _direction(
        regime_trend.TREND,
        "price_trend",
        {"uptrend": _UP, "downtrend": _DOWN, "range": _FLAT, "transition": None},
    ),
    _direction(
        _MTF,
        "price_trend",
        {"aligned_up": _UP, "aligned_down": _DOWN, "range": _FLAT, "mixed": None},
    ),
    _direction(
        regime_trend.MOMENTUM,
        "price_trend",
        {"positive": _UP, "negative": _DOWN, "neutral": _FLAT, "transition": None},
    ),
    _direction(
        regime_levels.BREAKOUT,
        "price_trend",
        {
            "breakout_up": _UP,
            "retest_up": _UP,
            "breakout_down": _DOWN,
            "retest_down": _DOWN,
            "failed_breakout_up": None,
            "failed_breakout_down": None,
            "no_breakout": None,
        },
    ),
    _direction(
        regime_levels.DIVERGENCE,
        "price_reversal",
        {"bullish": _UP, "bearish": _DOWN, "none": None, "conflicting": None},
        {"conflicting": "divergence_conflicting"},
    ),
    _context(regime_levels.LEVELS, "price_levels"),
    _risk(
        regime_volatility.VOLATILITY,
        "volatility",
        "market",
        _levels(regime_volatility.VOLATILITY, {"high"}, {"transition"}),
    ),
    _direction(
        flow_trades.PRESSURE,
        "order_flow",
        {
            "buy_persistent": _UP,
            "buy_fragile": _HALF_UP,
            "sell_persistent": _DOWN,
            "sell_fragile": _HALF_DOWN,
            "balanced": _FLAT,
        },
    ),
    _direction(
        flow_trades.SPOT_FUTURES,
        "order_flow",
        {
            "aligned_buy": _UP,
            "aligned_sell": _DOWN,
            "balanced": _FLAT,
            "spot_buy_futures_sell": None,
            "spot_sell_futures_buy": None,
            "spot_only": None,
            "futures_only": None,
        },
        {
            "spot_buy_futures_sell": "spot_futures_flow_divergent",
            "spot_sell_futures_buy": "spot_futures_flow_divergent",
        },
    ),
    _direction(
        flow_trades.ACCUMULATION,
        "order_flow",
        {
            "accumulation_hypothesis": _HALF_UP,
            "distribution_hypothesis": _HALF_DOWN,
            "not_range_bound": None,
            "none": None,
        },
    ),
    _context(flow_trades.ABSORPTION, "order_flow"),
    _direction(
        flow_book.DEPTH,
        "book_imbalance",
        {"bid_heavy": _HALF_UP, "ask_heavy": _HALF_DOWN, "balanced": _FLAT},
    ),
    _risk(
        flow_book.RESILIENCE,
        "book_liquidity",
        "liquidity",
        _levels(flow_book.RESILIENCE, {"not_recovered"}, {"recovering"}),
        fragility=frozenset({"not_recovered", "recovering"}),
    ),
    _risk(
        flow_trades.SWEEP,
        "book_liquidity",
        "liquidity",
        _levels(
            flow_trades.SWEEP,
            set(),
            {"sweep_up_candidate", "sweep_down_candidate", "two_sided_probe"},
        ),
    ),
    _risk(
        flow_external.LIQUIDATIONS,
        "liquidations",
        "market",
        _levels(flow_external.LIQUIDATIONS, set(), {"long_dominant", "short_dominant", "mixed"}),
    ),
    _risk(
        _d.FUNDING,
        "positioning",
        "market",
        _levels(_d.FUNDING, set(), {"longs_pay_extreme", "shorts_pay_extreme"}),
    ),
    _context(_d.PREMIUM, "positioning"),
    _risk(
        _d.POSITIONING,
        "positioning",
        "market",
        _levels(_d.POSITIONING, set(), {"crowded_long", "crowded_short"}),
        contradictions={"populations_diverge": "positioning_populations_diverge"},
    ),
    _context(_d.DIVERGENCE, "positioning"),
    _risk(
        _d.EXTREME,
        "positioning",
        "market",
        _levels(_d.EXTREME, set(), {"extreme_high", "extreme_low"}),
    ),
    _risk(_d.LEVERAGE, "positioning", "market", _levels(_d.LEVERAGE, set(), {"elevated"})),
    _risk(_d.SHIFT, "positioning", "market", _levels(_d.SHIFT, set(), {"simultaneous_shift"})),
    _risk(
        _s.FRAGILITY,
        "positioning_fragility",
        "market",
        _levels(_s.FRAGILITY, set(), {"long_side_fragile", "short_side_fragile", "mixed_stretch"}),
        fragility=frozenset({"long_side_fragile", "short_side_fragile", "mixed_stretch"}),
    ),
    _risk(
        _s.SQUEEZE,
        "positioning_fragility",
        "market",
        _levels(
            _s.SQUEEZE,
            {
                "long_squeeze_compatible",
                "short_squeeze_compatible",
                "long_cascade_compatible",
                "short_cascade_compatible",
            },
            {"deleveraging_without_crowding"},
        ),
    ),
    _risk(
        _a.SPIKE,
        "price_anomaly",
        "market",
        _levels(_a.SPIKE, set(), set(_a.SPIKE.states) - {"none"}),
    ),
    _risk(
        _a.STOP_HUNT,
        "price_anomaly",
        "liquidity",
        _levels(_a.STOP_HUNT, set(), {"stop_hunt_up_candidate", "stop_hunt_down_candidate"}),
    ),
    _context(_a.FAIR_VALUE_GAP, "price_anomaly"),
    _risk(
        _f.TRANSIENT,
        "flow_anomaly",
        "liquidity",
        _levels(_f.TRANSIENT, set(), {"transient_buy_imbalance", "transient_sell_imbalance"}),
    ),
    _risk(
        _f.ADD_CANCEL,
        "flow_anomaly",
        "liquidity",
        _levels(_f.ADD_CANCEL, set(), set(_f.ADD_CANCEL.states) - {"none"}),
    ),
    _risk(
        _f.MIRROR,
        "flow_anomaly",
        "quality",
        _levels(_f.MIRROR, set(), {"mirror_pattern_candidate"}),
    ),
    _risk(
        cross_venue.CROSS_VENUE,
        "cross_venue",
        "liquidity",
        _levels(
            cross_venue.CROSS_VENUE,
            set(),
            {"premium_anomaly", "discount_anomaly", "transient_divergence"},
        ),
    ),
    _context(cross_venue.VOLUME_SHARE, "cross_venue"),
    _risk(
        session_metrics.SESSION_ACTIVITY,
        "session",
        "event",
        _levels(session_metrics.SESSION_ACTIVITY, set(), {"elevated"}),
    ),
    *(
        _absence("external_flow", f"external-{kind.replace('_', '-')}", "external_flow")
        for kind in flow_external.EXTERNAL_FLOWS
    ),
    *(
        _absence("derivatives_expiry", f"expiry-{kind.replace('_', '-')}", "expiry")
        for kind in derivatives_stress.EXPIRY_KINDS
    ),
)

RULE_INDEX: dict[tuple[str, str, str], MethodRule] = {rule.key: rule for rule in RULES}
if len(RULE_INDEX) != len(RULES):
    raise RuntimeError("fusion rules must map each method version once")
for _rule in RULES:
    if _rule.role == "direction" and _rule.factor not in DIRECTION_FACTORS:
        raise RuntimeError(f"{_rule.method}: direction rule outside the direction factors")
    if any(vote is not None and not _DOWN <= vote <= _UP for vote in _rule.votes.values()):
        raise RuntimeError(f"{_rule.method}: votes must lie in [-1, 1]")


def method_states(rule: MethodRule) -> frozenset[str]:
    """States the rule reads (used to prove coverage of each declared vocabulary)."""

    return frozenset(rule.votes) | frozenset(rule.risks)


def rules_fingerprint() -> str:
    """Stable text of the rule table, recorded in every fusion report."""

    lines = []
    for rule in sorted(RULES, key=lambda r: r.key):
        lines.append(
            "|".join(
                (
                    *rule.key,
                    rule.factor,
                    rule.role,
                    rule.dimension or "",
                    ",".join(f"{k}={v}" for k, v in sorted(rule.votes.items())),
                    ",".join(f"{k}={v}" for k, v in sorted(rule.risks.items())),
                    ",".join(f"{k}={v}" for k, v in sorted(rule.contradictions.items())),
                    ",".join(sorted(rule.fragility)),
                )
            )
        )
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()
