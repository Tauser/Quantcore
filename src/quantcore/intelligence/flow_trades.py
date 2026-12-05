"""Trade-flow evidence: pressure, absorption, sweeps, accumulation and spot/futures.

Every rule consumes observed aggressor-side volume only. Aggressor side says which
order crossed the spread; it does not say who traded, why, or how large the parent
order was. No rule attributes flow to institutions, whales or manipulation, and the
patterns are published with ``nature="hypothesis"`` where they interpret intent-like
structure (absorption, sweeps, accumulation/distribution).

Denominators are explicit: delta share is ``(buy - sell) / (buy + sell)`` in base
units over the closed buckets of the window; persistence is the share of active
buckets (with at least one trade) whose delta has the window's sign.
"""

from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.engine import Finding, Method, nearest_margin
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.flow_window import (
    FlowBucket,
    FlowWindow,
    classify_windows,
    median,
    sign,
)
from quantcore.quantitative.indicator_types import MissingInput

PRESSURE = Method(
    "flow",
    "flow-pressure",
    "1",
    frozenset({"buy_persistent", "buy_fragile", "sell_persistent", "sell_fragile", "balanced"}),
)
ABSORPTION = Method(
    "flow",
    "absorption-candidate",
    "1",
    frozenset({"buy_absorption_candidate", "sell_absorption_candidate", "none"}),
)
SWEEP = Method(
    "liquidity",
    "liquidity-sweep-candidate",
    "1",
    frozenset(
        {
            "sweep_up_candidate",
            "sweep_down_candidate",
            "breakout_up_held",
            "breakout_down_held",
            "two_sided_probe",
            "none",
        }
    ),
)
ACCUMULATION = Method(
    "flow",
    "accumulation-distribution-hypothesis",
    "1",
    frozenset({"accumulation_hypothesis", "distribution_hypothesis", "not_range_bound", "none"}),
)
SPOT_FUTURES = Method(
    "flow",
    "spot-futures-flow-divergence",
    "1",
    frozenset(
        {
            "aligned_buy",
            "aligned_sell",
            "spot_buy_futures_sell",
            "spot_sell_futures_buy",
            "spot_only",
            "futures_only",
            "balanced",
        }
    ),
)

_Share = Annotated[ExactDecimal, Field(gt=0, lt=1)]
_FrozenConfig = ConfigDict(frozen=True, extra="forbid", strict=True)


class _Sample(BaseModel):
    model_config = _FrozenConfig

    min_records: Annotated[int, Field(gt=0)] = 30
    min_active_buckets: Annotated[int, Field(gt=0)] = 3
    require_rpi_reported: bool = False


class PressureConfig(_Sample):
    imbalance: _Share = Decimal("0.20")
    persistence: _Share = Decimal("0.60")
    max_bucket_contribution: _Share = Decimal("0.50")


class AbsorptionConfig(_Sample):
    min_delta_share: _Share = Decimal("0.30")
    persistence: _Share = Decimal("0.60")
    max_progress_ranges: Annotated[ExactDecimal, Field(gt=0)] = Decimal("0.50")


class SweepConfig(_Sample):
    lookback_buckets: Annotated[int, Field(gt=1)] = 6
    confirm_buckets: Annotated[int, Field(gt=0)] = 2
    min_probe_delta_share: _Share = Decimal("0.20")

    @property
    def required(self) -> int:
        return self.lookback_buckets + 1 + self.confirm_buckets


class AccumulationConfig(_Sample):
    max_efficiency: _Share = Decimal("0.30")
    min_delta_share: _Share = Decimal("0.15")
    persistence: _Share = Decimal("0.60")


class SpotFuturesConfig(_Sample):
    imbalance: _Share = Decimal("0.20")


def _totals(buckets: Sequence[FlowBucket]) -> tuple[Decimal, Decimal, int]:
    buy = sum((bucket.buy_base for bucket in buckets), Decimal(0))
    sell = sum((bucket.sell_base for bucket in buckets), Decimal(0))
    return buy, sell, sum(bucket.count for bucket in buckets)


def _sampled(window: FlowWindow, config: _Sample) -> tuple[Decimal, Decimal, list[FlowBucket]]:
    """Abstain on a thin sample or unreported RPI when the configuration demands it."""

    buy, sell, records = _totals(window.buckets)
    active = [bucket for bucket in window.buckets if bucket.count]
    if records < config.min_records:
        raise MissingInput(f"{records} observed trades, {config.min_records} required")
    if len(active) < config.min_active_buckets:
        raise MissingInput(f"{len(active)} active buckets, {config.min_active_buckets} required")
    if config.require_rpi_reported and window.rpi_coverage != "reported":
        raise MissingInput(f"RPI coverage is {window.rpi_coverage}")
    return buy, sell, active


def _agreement(active: Sequence[FlowBucket], direction: int) -> Decimal:
    agreeing = sum(1 for bucket in active if sign(bucket.delta_base) == direction)
    return Decimal(agreeing) / len(active)


def _rpi_note(window: FlowWindow) -> tuple[str, ...]:
    if window.rpi_coverage == "reported":
        return ()
    return (f"RPI classification {window.rpi_coverage} for observed trades",)


def _pressure_rule(config: PressureConfig) -> Callable[[tuple[FlowWindow, ...]], Finding]:
    def rule(windows: tuple[FlowWindow, ...]) -> Finding:
        (window,) = windows
        buy, sell, active = _sampled(window, config)
        share = (buy - sell) / (buy + sell)
        direction = sign(share)
        measurements = {
            "delta_share": (share, "1"),
            "buy_base": (buy, window.series.unit),
            "sell_base": (sell, window.series.unit),
            "active_buckets": (Decimal(len(active)), "count"),
            "buckets": (Decimal(len(window.buckets)), "count"),
            "max_bucket_volume_share": (
                max(bucket.total_base for bucket in active) / (buy + sell),
                "1",
            ),
            **window.coverage_measurements(),
        }
        margin = nearest_margin(abs(share), (config.imbalance,), Decimal(1))
        if abs(share) < config.imbalance or not direction:
            return Finding(
                state="balanced",
                explanation=(
                    f"delta share {share:.4f} within ±{config.imbalance} over "
                    f"{len(window.buckets)} buckets of {window.step}"
                ),
                measurements=measurements,
                strength=100 * abs(share),
                margin=margin,
                contradictions=_rpi_note(window),
            )
        agreement = _agreement(active, direction)
        contribution = max(direction * bucket.delta_base for bucket in active) / (
            direction * (buy - sell)
        )
        measurements["agreeing_share"] = (agreement, "1")
        measurements["max_bucket_contribution"] = (contribution, "1")
        problems = []
        if agreement < config.persistence:
            problems.append(f"only {agreement:.2f} of active buckets agree")
        if contribution > config.max_bucket_contribution:
            problems.append(f"one bucket carries {contribution:.2f} of the net delta")
        side = "buy" if direction > 0 else "sell"
        return Finding(
            state=f"{side}_{'fragile' if problems else 'persistent'}",
            explanation=(
                f"aggressive {side} delta share {share:.4f} beyond ±{config.imbalance}; "
                f"agreement {agreement:.2f} (min {config.persistence}), largest bucket "
                f"{contribution:.2f} (max {config.max_bucket_contribution})"
                + (f"; fragile: {'; '.join(problems)}" if problems else "")
                + "; aggressor side only, not identity or intent; alternatives: liquidations, "
                "hedges or arbitrage legs, flow mirrored on other venues"
            ),
            measurements=measurements,
            strength=100 * abs(share),
            margin=margin,
            contradictions=tuple(problems) + _rpi_note(window),
        )

    return rule


def classify_flow_pressure(
    window: FlowWindow, config: PressureConfig | None = None
) -> MarketEvidence:
    """Imbalance, persistence and fragility of observed aggressive flow."""

    config = config or PressureConfig()
    return classify_windows((window,), PRESSURE, config, _pressure_rule(config), nature="inferred")


def _ranges(active: Sequence[FlowBucket]) -> Decimal:
    ranges = [
        bucket.high - bucket.low
        for bucket in active
        if bucket.high is not None and bucket.low is not None
    ]
    reference = median(ranges)
    if not reference:
        raise ValueError("median bucket price range is zero; progress has no scale")
    return reference


def _absorption_rule(config: AbsorptionConfig) -> Callable[[tuple[FlowWindow, ...]], Finding]:
    def rule(windows: tuple[FlowWindow, ...]) -> Finding:
        (window,) = windows
        buy, sell, active = _sampled(window, config)
        share = (buy - sell) / (buy + sell)
        direction = sign(share)
        first, last = (bucket.total_quote / bucket.total_base for bucket in (active[0], active[-1]))
        scale = _ranges(active)
        # Movement either way breaks absorption: only a small absolute progress counts.
        progress = abs(last - first) / scale
        agreement = _agreement(active, direction) if direction else Decimal(0)
        measurements = {
            "delta_share": (share, "1"),
            "price_progress_ranges": (progress, "median bucket ranges"),
            "median_bucket_range": (scale, window.series.unit),
            "agreeing_share": (agreement, "1"),
            **window.coverage_measurements(),
        }
        side = "buy" if direction > 0 else "sell"
        candidate = (
            abs(share) >= config.min_delta_share
            and agreement >= config.persistence
            and progress <= config.max_progress_ranges
            and direction != 0
        )
        alternatives = (
            "alternatives: passive refill or iceberg, cancellations not observed as trades, "
            "flow on other venues, latency between trades and quotes"
        )
        if candidate:
            explanation = (
                f"aggressive {side} delta share {share:.4f} persisted in {agreement:.2f} of "
                f"active buckets while price progressed {progress:.3f} median bucket ranges "
                f"(max {config.max_progress_ranges}); hypothesis of passive absorption; "
                f"{alternatives}; invalidated when progress exceeds the limit"
            )
        else:
            explanation = (
                f"no absorption: delta share {share:.4f} (min {config.min_delta_share}), "
                f"agreement {agreement:.2f} (min {config.persistence}), progress "
                f"{progress:.3f} ranges (max {config.max_progress_ranges})"
            )
        return Finding(
            state=f"{side}_absorption_candidate" if candidate else "none",
            explanation=explanation,
            measurements=measurements,
            strength=100 * abs(share) if candidate else None,
            margin=nearest_margin(progress, (config.max_progress_ranges,), Decimal(1)),
            contradictions=_rpi_note(window),
        )

    return rule


def classify_absorption(
    window: FlowWindow, config: AbsorptionConfig | None = None
) -> MarketEvidence:
    """Candidate absorption: persistent aggressive delta with little price progress."""

    config = config or AbsorptionConfig()
    return classify_windows(
        (window,), ABSORPTION, config, _absorption_rule(config), nature="hypothesis"
    )


def _sweep_rule(config: SweepConfig) -> Callable[[tuple[FlowWindow, ...]], Finding]:
    def rule(windows: tuple[FlowWindow, ...]) -> Finding:
        (window,) = windows
        _sampled(window, config)
        if len(window.buckets) < config.required:
            raise MissingInput(f"{len(window.buckets)} buckets, {config.required} required")
        tail = window.buckets[-config.required :]
        prior = [b for b in tail[: config.lookback_buckets] if b.count]
        probe = tail[config.lookback_buckets]
        confirm = [b for b in tail[config.lookback_buckets + 1 :] if b.count]
        if not prior or not probe.count or not confirm:
            raise MissingInput("prior range, probe and confirmation need observed trades")
        high = max(b.high for b in prior if b.high is not None)
        low = min(b.low for b in prior if b.low is not None)
        assert probe.high is not None and probe.low is not None
        close = confirm[-1].last_price
        assert close is not None
        probe_share = probe.delta_base / probe.total_base
        up, down = probe.high > high, probe.low < low
        measurements = {
            "prior_high": (high, window.series.unit),
            "prior_low": (low, window.series.unit),
            "probe_high": (probe.high, window.series.unit),
            "probe_low": (probe.low, window.series.unit),
            "confirmation_close": (close, window.series.unit),
            "probe_delta_share": (probe_share, "1"),
            **window.coverage_measurements(),
        }
        tail_note = (
            "no claim about stop orders, intent or manipulation; alternatives: genuine "
            "breakout that resumes later, thin book, flow on other venues"
        )
        if up and down:
            return Finding(
                state="two_sided_probe",
                explanation=f"probe bucket traded through both {low} and {high}",
                measurements=measurements,
            )
        if not (up or down):
            return Finding(
                state="none",
                explanation=f"probe stayed inside the prior range [{low}, {high}]",
                measurements=measurements,
            )
        direction = 1 if up else -1
        level = high if up else low
        side = "up" if up else "down"
        aggressive = direction * probe_share >= config.min_probe_delta_share
        # A close exactly at the swept level is not beyond it: it counts as returned.
        returned = direction * (close - level) <= 0
        if not aggressive:
            return Finding(
                state="none",
                explanation=(
                    f"probe {side} through {level} without aggressive flow "
                    f"(delta share {probe_share:.3f}, min {config.min_probe_delta_share})"
                ),
                measurements=measurements,
                contradictions=("probe without aggressive flow",),
            )
        state = f"sweep_{side}_candidate" if returned else f"breakout_{side}_held"
        return Finding(
            state=state,
            explanation=(
                f"aggressive probe {side} through prior extreme {level} "
                f"(delta share {probe_share:.3f}); after {config.confirm_buckets} buckets "
                f"price {close} is {'back at or inside' if returned else 'still beyond'}; "
                f"{tail_note}"
            ),
            measurements=measurements,
            strength=100 * abs(probe_share),
            margin=abs(close - level) / level,
            contradictions=_rpi_note(window),
        )

    return rule


def classify_sweep(window: FlowWindow, config: SweepConfig | None = None) -> MarketEvidence:
    """Possible liquidity sweep: aggressive probe beyond a prior extreme that fails."""

    config = config or SweepConfig()
    return classify_windows((window,), SWEEP, config, _sweep_rule(config), nature="hypothesis")


def _accumulation_rule(
    config: AccumulationConfig,
) -> Callable[[tuple[FlowWindow, ...]], Finding]:
    def rule(windows: tuple[FlowWindow, ...]) -> Finding:
        (window,) = windows
        buy, sell, active = _sampled(window, config)
        closes = [b.last_price for b in active if b.last_price is not None]
        path = sum((abs(b - a) for a, b in zip(closes, closes[1:], strict=False)), Decimal(0))
        if not path:
            raise ValueError("price did not move between active buckets")
        efficiency = abs(closes[-1] - closes[0]) / path
        share = (buy - sell) / (buy + sell)
        direction = sign(share)
        agreement = _agreement(active, direction) if direction else Decimal(0)
        measurements = {
            "efficiency_ratio": (efficiency, "1"),
            "delta_share": (share, "1"),
            "agreeing_share": (agreement, "1"),
            **window.coverage_measurements(),
        }
        margin = nearest_margin(efficiency, (config.max_efficiency,), Decimal(1))
        if efficiency > config.max_efficiency:
            return Finding(
                state="not_range_bound",
                explanation=(
                    f"efficiency ratio {efficiency:.3f} above {config.max_efficiency}: "
                    "price is directional, accumulation/distribution does not apply"
                ),
                measurements=measurements,
                margin=margin,
            )
        persistent = abs(share) >= config.min_delta_share and agreement >= config.persistence
        if not persistent:
            return Finding(
                state="none",
                explanation=(
                    f"range-bound (ER {efficiency:.3f}) without persistent delta "
                    f"(share {share:.4f}, agreement {agreement:.2f})"
                ),
                measurements=measurements,
                margin=margin,
            )
        state = "accumulation_hypothesis" if direction > 0 else "distribution_hypothesis"
        return Finding(
            state=state,
            explanation=(
                f"range-bound price (ER {efficiency:.3f} <= {config.max_efficiency}) with "
                f"persistent {'buy' if direction > 0 else 'sell'} delta share {share:.4f} "
                f"in {agreement:.2f} of active buckets; hypothesis only, alternatives: "
                "hedging, inventory rebalancing, flow mirrored on other venues; shares the "
                "trade input of flow-pressure and absorption, do not count them together"
            ),
            measurements=measurements,
            strength=100 * abs(share),
            margin=margin,
            contradictions=_rpi_note(window),
        )

    return rule


def classify_accumulation(
    window: FlowWindow, config: AccumulationConfig | None = None
) -> MarketEvidence:
    """Range-bound price with persistent one-sided delta, as a hypothesis."""

    config = config or AccumulationConfig()
    return classify_windows(
        (window,), ACCUMULATION, config, _accumulation_rule(config), nature="hypothesis"
    )


def _direction(share: Decimal, threshold: Decimal) -> int:
    return sign(share) if abs(share) >= threshold else 0


def _spot_futures_rule(
    config: SpotFuturesConfig,
) -> Callable[[tuple[FlowWindow, ...]], Finding]:
    def rule(windows: tuple[FlowWindow, ...]) -> Finding:
        spot, futures = windows
        shares = []
        quotes = []
        for window in windows:
            buy, sell, _ = _sampled(window, config)
            shares.append((buy - sell) / (buy + sell))
            quotes.append(sum((b.total_quote for b in window.buckets), Decimal(0)))
        spot_dir, futures_dir = (_direction(share, config.imbalance) for share in shares)
        names = {1: "buy", -1: "sell"}
        if spot_dir and futures_dir:
            state = (
                f"aligned_{names[spot_dir]}"
                if spot_dir == futures_dir
                else f"spot_{names[spot_dir]}_futures_{names[futures_dir]}"
            )
        elif spot_dir:
            state = "spot_only"
        elif futures_dir:
            state = "futures_only"
        else:
            state = "balanced"
        contradictions: tuple[str, ...] = tuple(
            f"{name}: {note}"
            for name, window in (("spot", spot), ("futures", futures))
            for note in _rpi_note(window)
        )
        if spot_dir and futures_dir and spot_dir != futures_dir:
            contradictions += ("spot and futures aggressive flow disagree",)
        return Finding(
            state=state,
            explanation=(
                f"spot delta share {shares[0]:.4f}, futures {shares[1]:.4f} "
                f"(threshold ±{config.imbalance}); quote notional spot {quotes[0]:.2f}, "
                f"futures {quotes[1]:.2f}; descriptive comparison of observed populations, "
                "not a lead-lag or causal claim"
            ),
            measurements={
                "spot_delta_share": (shares[0], "1"),
                "futures_delta_share": (shares[1], "1"),
                "spot_quote_notional": (quotes[0], spot.quote_unit),
                "futures_quote_notional": (quotes[1], futures.quote_unit),
                **{f"spot_{k}": v for k, v in spot.coverage_measurements().items()},
                **{f"futures_{k}": v for k, v in futures.coverage_measurements().items()},
            },
            strength=100 * abs(shares[0] - shares[1]) / 2,
            margin=min(
                nearest_margin(abs(share), (config.imbalance,), Decimal(1)) for share in shares
            ),
            contradictions=contradictions,
        )

    return rule


def classify_spot_futures(
    spot: FlowWindow, futures: FlowWindow, config: SpotFuturesConfig | None = None
) -> MarketEvidence:
    """Compare aggressive flow of the same pair on Spot and USD-M over one window."""

    if spot.series.market != "spot" or futures.series.market == "spot":
        raise ValueError("expected one Spot and one futures window")
    if spot.series.instrument != futures.series.instrument:
        raise ValueError("spot/futures comparison requires the same symbol")
    if (
        spot.buckets
        and futures.buckets
        and (
            spot.buckets[0].open_at != futures.buckets[0].open_at
            or len(spot.buckets) != len(futures.buckets)
        )
    ):
        raise ValueError("spot and futures windows must share bucket boundaries")
    config = config or SpotFuturesConfig()
    return classify_windows(
        (spot, futures), SPOT_FUTURES, config, _spot_futures_rule(config), nature="inferred"
    )
