"""Visible-book evidence: depth imbalance, concentration and post-shock resilience.

The book is a set of visible limit quotes at the sampled instants. A change in
visible quantity is a *net* change: trades, cancellations and new quotes are mixed
and are never separated here, so a depth drop is not called a cancellation. Visible
size says nothing about who quotes it or whether it will stay.
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.engine import Finding, Method, nearest_margin
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.flow_window import (
    BookSample,
    BookWindow,
    classify_windows,
    median,
    sign,
)
from quantcore.quantitative.indicator_types import MissingInput

DEPTH = Method(
    "liquidity", "book-depth-imbalance", "1", frozenset({"bid_heavy", "ask_heavy", "balanced"})
)
RESILIENCE = Method(
    "liquidity",
    "post-shock-resilience",
    "1",
    frozenset({"no_shock", "resilient", "recovering", "not_recovered"}),
)

_Share = Annotated[ExactDecimal, Field(gt=0, lt=1)]
_NET = "net visible change: trades, cancellations and new quotes are not separated"


class DepthConfig(BaseModel):
    """Median top-N imbalance over the samples and how often it keeps its sign."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    min_samples: Annotated[int, Field(gt=1)] = 10
    imbalance: _Share = Decimal("0.20")
    persistence: _Share = Decimal("0.60")
    concentration: _Share = Decimal("0.50")


class ResilienceConfig(BaseModel):
    """A shock is a top-N depth drop or spread jump against the preceding baseline."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    baseline_samples: Annotated[int, Field(gt=1)] = 10
    depth_drop: _Share = Decimal("0.50")
    spread_jump: Annotated[ExactDecimal, Field(gt=1)] = Decimal(3)
    recovery_depth: _Share = Decimal("0.80")
    recovery_spread: Annotated[ExactDecimal, Field(gt=1)] = Decimal("1.5")
    recovery_samples: Annotated[int, Field(gt=0)] = 5

    @model_validator(mode="after")
    def validate_levels(self) -> Self:
        if not self.depth_drop < self.recovery_depth:
            raise ValueError("recovery depth must exceed the shock depth")
        if not self.recovery_spread < self.spread_jump:
            raise ValueError("recovery spread must be below the shock spread")
        return self


def _age(sample: BookSample) -> Decimal:
    """Seconds between the view observation and the sample instant (knowledge delay)."""

    return Decimal((sample.at - sample.metrics.observed_at).total_seconds())


def _depth_rule(config: DepthConfig) -> Callable[[tuple[BookWindow, ...]], Finding]:
    def rule(windows: tuple[BookWindow, ...]) -> Finding:
        (window,) = windows
        samples = window.samples
        if len(samples) < config.min_samples:
            raise MissingInput(f"{len(samples)} book samples, {config.min_samples} required")
        imbalances = [sample.metrics.top_imbalance for sample in samples]
        value = median(imbalances)
        direction = sign(value) if abs(value) >= config.imbalance else 0
        agreement = (
            Decimal(sum(1 for item in imbalances if sign(item) == direction)) / len(samples)
            if direction
            else Decimal(0)
        )
        latest = samples[-1].metrics
        measurements = {
            "median_top_imbalance": (value, "1"),
            "agreeing_share": (agreement, "1"),
            "latest_top_bid_base": (latest.top_bid.base, window.series.unit),
            "latest_top_ask_base": (latest.top_ask.base, window.series.unit),
            "latest_band_bid_quote": (latest.band_bid.quote, "quote"),
            "latest_band_ask_quote": (latest.band_ask.quote, "quote"),
            "latest_spread_bps": (latest.spread_bps, "bps"),
            "latest_view_age": (_age(samples[-1]), "s"),
            "latest_bid_hhi": (latest.bid_concentration, "1"),
            "latest_ask_hhi": (latest.ask_concentration, "1"),
            "samples": (Decimal(len(samples)), "count"),
            "missing_samples": (Decimal(window.missing_samples), "count"),
        }
        contradictions = ["visible quotes can be cancelled before any execution"]
        if not (latest.band_bid.complete and latest.band_ask.complete):
            contradictions.append("band extends beyond the observed snapshot range")
        if not (latest.top_bid.complete and latest.top_ask.complete):
            contradictions.append("fewer visible levels than top_n")
        heavy = (
            latest.bid_concentration if direction > 0 else latest.ask_concentration
        ) >= config.concentration
        if direction and heavy:
            contradictions.append("heavy side concentrated in few levels (HHI)")
        if direction and agreement < config.persistence:
            contradictions.append(f"imbalance sign held in only {agreement:.2f} of samples")
        state = {1: "bid_heavy", -1: "ask_heavy", 0: "balanced"}[direction]
        return Finding(
            state=state,
            explanation=(
                f"median top-{latest.top_n} base imbalance {value:.4f} over {len(samples)} "
                f"samples every {window.step} (threshold ±{config.imbalance}); sign held in "
                f"{agreement:.2f}; describes visible quotes only, not intent or identity"
            ),
            measurements=measurements,
            strength=100 * abs(value),
            margin=nearest_margin(abs(value), (config.imbalance,), Decimal(1)),
            contradictions=tuple(contradictions),
        )

    return rule


def classify_depth(window: BookWindow, config: DepthConfig | None = None) -> MarketEvidence:
    """Persistent visible-depth imbalance with concentration and completeness caveats."""

    config = config or DepthConfig()
    return classify_windows((window,), DEPTH, config, _depth_rule(config), nature="inferred")


def _baseline(samples: tuple[BookSample, ...], index: int, size: int) -> tuple[Decimal, Decimal]:
    prior = samples[index - size : index]
    return median([s.top_depth for s in prior]), median([s.metrics.spread_bps for s in prior])


def _shocked(sample: BookSample, depth: Decimal, spread: Decimal, config: ResilienceConfig) -> bool:
    return sample.top_depth <= config.depth_drop * depth or (
        spread > 0 and sample.metrics.spread_bps >= config.spread_jump * spread
    )


def _resilience_rule(config: ResilienceConfig) -> Callable[[tuple[BookWindow, ...]], Finding]:
    def rule(windows: tuple[BookWindow, ...]) -> Finding:
        (window,) = windows
        samples = window.samples
        size = config.baseline_samples
        if len(samples) <= size:
            raise MissingInput(f"{len(samples)} book samples, more than {size} required")
        onset = None
        previous = False
        for index in range(size, len(samples)):
            depth, spread = _baseline(samples, index, size)
            shocked = _shocked(samples[index], depth, spread, config)
            if shocked and not previous:
                onset = index
            previous = shocked
        measurements: dict[str, tuple[Decimal, str]] = {
            "samples": (Decimal(len(samples)), "count"),
            "latest_top_depth": (samples[-1].top_depth, window.series.unit),
            "latest_spread_bps": (samples[-1].metrics.spread_bps, "bps"),
            "latest_view_age": (_age(samples[-1]), "s"),
        }
        if onset is None:
            return Finding(
                state="no_shock",
                explanation=(
                    f"no top depth drop to {config.depth_drop} or spread jump to "
                    f"{config.spread_jump}x of the {size}-sample baseline"
                ),
                measurements=measurements,
            )
        depth, spread = _baseline(samples, onset, size)
        shock = samples[onset]
        measurements |= {
            "baseline_top_depth": (depth, window.series.unit),
            "baseline_spread_bps": (spread, "bps"),
            "shock_top_depth": (shock.top_depth, window.series.unit),
            "shock_spread_bps": (shock.metrics.spread_bps, "bps"),
            "samples_since_shock": (Decimal(len(samples) - 1 - onset), "count"),
        }
        recovered = None
        for index in range(onset + 1, min(onset + config.recovery_samples, len(samples) - 1) + 1):
            sample = samples[index]
            if sample.top_depth >= config.recovery_depth * depth and (
                sample.metrics.spread_bps <= config.recovery_spread * spread or not spread
            ):
                recovered = index - onset
                break
        elapsed = len(samples) - 1 - onset
        if recovered is not None:
            measurements["recovery_samples"] = (Decimal(recovered), "count")
            state = "resilient"
        elif elapsed < config.recovery_samples:
            state = "recovering"
        else:
            state = "not_recovered"
        return Finding(
            state=state,
            explanation=(
                f"shock at {shock.at.isoformat()}: top depth {shock.top_depth} vs baseline "
                f"{depth}, spread {shock.metrics.spread_bps:.3f} vs {spread:.3f} bps; "
                + (
                    f"recovered after {recovered} samples"
                    if recovered is not None
                    else f"not recovered after {elapsed} of {config.recovery_samples} samples"
                )
                + f"; {_NET}; alternatives: quote refresh latency, a resync of the local book"
            ),
            measurements=measurements,
            contradictions=(_NET,),
        )

    return rule


def classify_resilience(
    window: BookWindow, config: ResilienceConfig | None = None
) -> MarketEvidence:
    """Whether visible depth and spread came back after the latest shock onset."""

    config = config or ResilienceConfig()
    return classify_windows(
        (window,), RESILIENCE, config, _resilience_rule(config), nature="inferred"
    )
