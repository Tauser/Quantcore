"""Cross-venue price and volume comparison of F3.4 (Binance and OKX Spot).

Only venues with a qualified public source may be compared (``QUALIFIED_VENUES``,
ADR 0009). Anything else returns an explicit ``unavailable`` evidence: a second
venue is never simulated. Both series must use the same canonical ``BASE/QUOTE``
symbol (so the same quote asset), the same cadence and the UTC grid, and only the
trailing run of bars present on both venues is compared.

The divergence ``d = (close_second / close_first - 1)`` in bps is compared with its
own baseline (median and MAD of the earlier common bars), because a stable premium
between venues (fees, withdrawal costs, quote-asset frictions) is normal. An anomaly
is a deviation from that baseline on every one of the last ``confirm_bars`` bars.
Whether the last divergence exceeds the declared round-trip ``cost_bps`` is
published separately: below costs, a divergence is not an arbitrage opportunity.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.anomaly_candles import median, robust_scale
from quantcore.intelligence.engine import Finding, Method, nearest_margin
from quantcore.intelligence.evidence import (
    UNKNOWN,
    EvidenceInput,
    EvidenceQuality,
    MarketEvidence,
    parameter_items,
)
from quantcore.intelligence.flow_window import classify_windows
from quantcore.intelligence.segment import Segment
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import MissingInput, WarmUp

#: Venues whose public candles are qualified for comparison and their limits.
QUALIFIED_VENUES = {
    "binance": "Binance Spot candles: research only for confirmatory use (gate 1.6)",
    "okx": "OKX Spot candles: UTC clock not qualified, research only (ADR 0009)",
}
CROSS_VENUE = Method(
    "cross_venue",
    "cross-venue-divergence",
    "1",
    frozenset(
        {
            "aligned",
            "premium_anomaly",
            "discount_anomaly",
            "transient_divergence",
        }
    ),
)
VOLUME_SHARE = Method(
    "cross_venue",
    "cross-venue-volume-share",
    "1",
    frozenset({"typical", "shift_to_first", "shift_to_second"}),
)
_FrozenConfig = ConfigDict(frozen=True, extra="forbid", strict=True)
_ALTERNATIVES = (
    "alternative: transfer or withdrawal frictions between venues",
    "alternative: venue-specific news, outage or maintenance",
    "alternative: different collection latency or a late candle correction",
)


@dataclass(frozen=True, slots=True)
class SegmentWindow:
    """Adapter that lets candle segments use the multi-window abstention wrapper."""

    segment: Segment

    @property
    def series(self) -> SeriesId:
        return self.segment.series

    @property
    def step(self) -> timedelta:
        return self.segment.step

    @property
    def as_of(self) -> datetime:
        return self.segment.as_of

    @property
    def quality(self) -> EvidenceQuality:
        return self.segment.quality

    @property
    def note(self) -> str:
        return f"segment {self.segment.quality}"

    @property
    def last_end(self) -> datetime:
        return self.segment.bars[-1].end_at

    @property
    def has_data(self) -> bool:
        return bool(self.segment.bars)

    def evidence_input(self) -> EvidenceInput:
        return self.segment.evidence_input()

    def references(self) -> tuple[str, ...]:
        return self.segment.references()


class CrossVenueConfig(BaseModel):
    model_config = _FrozenConfig

    baseline: Annotated[int, Field(ge=20)] = 60
    confirm_bars: Annotated[int, Field(gt=0)] = 3
    z: Annotated[ExactDecimal, Field(gt=0)] = Decimal(5)
    min_bps: Annotated[ExactDecimal, Field(ge=0)] = Decimal(2)
    cost_bps: Annotated[ExactDecimal, Field(ge=0)] = Decimal(20)

    @property
    def required(self) -> int:
        return self.baseline + self.confirm_bars


class VolumeShareConfig(BaseModel):
    model_config = _FrozenConfig

    baseline: Annotated[int, Field(ge=20)] = 60
    recent: Annotated[int, Field(gt=0)] = 5
    shift: Annotated[ExactDecimal, Field(gt=0, lt=1)] = Decimal("0.15")


def _common(first: Segment, second: Segment) -> tuple[list[Decimal], list[Decimal], list[Decimal]]:
    """Trailing run of opens present on both venues: closes and base volumes."""

    a = {bar.open_at: bar for bar in first.bars}
    b = {bar.open_at: bar for bar in second.bars}
    opens = sorted(set(a) & set(b))
    run: list[datetime] = []
    for moment in reversed(opens):
        if run and run[-1] - moment != first.step:
            break
        run.append(moment)
    run.reverse()
    return (
        [b[m].close / a[m].close - 1 for m in run],
        [a[m].base_volume for m in run],
        [b[m].base_volume for m in run],
    )


def _notes(first: Segment, second: Segment) -> tuple[str, ...]:
    return tuple(QUALIFIED_VENUES[s.series.venue] for s in (first, second))


def _divergence_rule(config: CrossVenueConfig) -> Callable[[tuple[SegmentWindow, ...]], Finding]:
    def rule(windows: tuple[SegmentWindow, ...]) -> Finding:
        first, second = (window.segment for window in windows)
        diffs, _, _ = _common(first, second)
        if len(diffs) < config.required:
            raise WarmUp(f"{len(diffs)} common bars, {config.required} required")
        diffs = [10_000 * d for d in diffs[-config.required :]]
        baseline, recent = diffs[: config.baseline], diffs[config.baseline :]
        try:
            center, scale = robust_scale(baseline)
        except ValueError:
            if not config.min_bps:
                raise
            # A constant premium (tick-bound pairs) has no dispersion: the floor applies.
            center, scale = median(baseline), Decimal(0)
        band = max(config.z * scale, config.min_bps)
        deviations = [d - center for d in recent]
        outside = [abs(d) >= band for d in deviations]
        last = recent[-1]
        measurements: dict[str, tuple[Decimal, str]] = {
            "divergence_bps": (last, "bps"),
            "baseline_median_bps": (center, "bps"),
            "baseline_scale_bps": (scale, "bps"),
            "band_bps": (band, "bps"),
            "deviation_bps": (deviations[-1], "bps"),
            "common_bars": (Decimal(len(diffs)), "count"),
            "exceeds_cost": (Decimal(abs(last) > config.cost_bps), "0/1"),
            "baseline_exceedance_share": (
                Decimal(sum(1 for d in baseline if abs(d - center) >= band)) / len(baseline),
                "1",
            ),
        }
        venues = f"{second.series.venue} vs {first.series.venue}"
        margin = nearest_margin(abs(deviations[-1]), (band,), band)
        if all(outside) and all(d > 0 for d in deviations):
            state = "premium_anomaly"
        elif all(outside) and all(d < 0 for d in deviations):
            state = "discount_anomaly"
        elif any(outside):
            state = "transient_divergence"
        else:
            state = "aligned"
        return Finding(
            state=state,
            explanation=(
                f"{venues}: divergence {last:.2f} bps against baseline {center:.2f} ± "
                f"{band:.2f} bps over {config.confirm_bars} bars; costs {config.cost_bps} bps"
            ),
            measurements=measurements,
            strength=min(Decimal(100), 10 * abs(deviations[-1]) / band),
            margin=margin,
            contradictions=(_ALTERNATIVES if state != "aligned" else ()) + _notes(first, second),
        )

    return rule


def _volume_rule(config: VolumeShareConfig) -> Callable[[tuple[SegmentWindow, ...]], Finding]:
    def rule(windows: tuple[SegmentWindow, ...]) -> Finding:
        first, second = (window.segment for window in windows)
        _, va, vb = _common(first, second)
        needed = config.baseline + config.recent
        if len(va) < needed:
            raise WarmUp(f"{len(va)} common bars, {needed} required")
        va, vb = va[-needed:], vb[-needed:]
        shares = [b / (a + b) for a, b in zip(va, vb, strict=True) if a + b]
        if len(shares) < needed:
            raise MissingInput("bars without volume on both venues")
        base = median(shares[: config.baseline])
        recent_a = sum(va[config.baseline :], Decimal(0))
        recent_b = sum(vb[config.baseline :], Decimal(0))
        recent = recent_b / (recent_a + recent_b)
        change = recent - base
        state = (
            "shift_to_second"
            if change >= config.shift
            else "shift_to_first"
            if change <= -config.shift
            else "typical"
        )
        return Finding(
            state=state,
            explanation=(
                f"{second.series.venue} share of base volume {recent:.3f} over "
                f"{config.recent} bars against baseline median {base:.3f}"
            ),
            measurements={
                "second_share": (recent, "1"),
                "baseline_second_share": (base, "1"),
                "share_change": (change, "1"),
            },
            margin=nearest_margin(abs(change), (config.shift,), Decimal(1)),
            contradictions=_notes(first, second)
            + ("venues report volume with different filters; shares are not market shares",),
        )

    return rule


def cross_venue_unavailable(
    first: Segment,
    second: Segment,
    reason: str,
    *,
    method: Method = CROSS_VENUE,
    config: BaseModel | None = None,
) -> MarketEvidence:
    """Explicit block of cross-venue evidence when a venue is not qualified."""

    return MarketEvidence(
        family=method.family,
        method=method.name,
        method_version=method.version,
        instrument=first.series.instrument,
        market=f"{first.series.venue}+{second.series.venue}",
        horizon=first.step,
        as_of=first.as_of,
        available_at=None,
        valid_until=None,
        inputs=(),
        parameters=parameter_items(config or CrossVenueConfig()),
        quality="unavailable",
        state=UNKNOWN,
        nature="observed",
        explanation=f"abstained: {reason}; cross-venue evidence blocked, univenue only",
    )


def _check(first: Segment, second: Segment) -> str | None:
    for segment in (first, second):
        if segment.series.venue not in QUALIFIED_VENUES:
            return f"venue {segment.series.venue} has no qualified public source"
    if first.series.venue == second.series.venue:
        raise ValueError("cross-venue comparison needs two different venues")
    if first.series.instrument != second.series.instrument:
        raise ValueError("venues must be aligned on the same canonical BASE/QUOTE symbol")
    if first.series.unit != second.series.unit:
        raise ValueError("venues must quote in the same asset")
    if first.series.market != "spot" or second.series.market != "spot":
        raise ValueError("only Spot markets are qualified for cross-venue comparison")
    if first.as_of != second.as_of or first.step != second.step:
        raise ValueError("segments must share the cutoff and the cadence")
    return None


def classify_cross_venue(
    first: Segment, second: Segment, config: CrossVenueConfig | None = None
) -> MarketEvidence:
    config = config or CrossVenueConfig()
    if (reason := _check(first, second)) is not None:
        return cross_venue_unavailable(first, second, reason, config=config)
    windows = (SegmentWindow(first), SegmentWindow(second))
    return _noted(
        classify_windows(windows, CROSS_VENUE, config, _divergence_rule(config), nature="inferred"),
        first,
        second,
    )


def classify_volume_share(
    first: Segment, second: Segment, config: VolumeShareConfig | None = None
) -> MarketEvidence:
    config = config or VolumeShareConfig()
    if (reason := _check(first, second)) is not None:
        return cross_venue_unavailable(first, second, reason, method=VOLUME_SHARE, config=config)
    windows = (SegmentWindow(first), SegmentWindow(second))
    return _noted(
        classify_windows(windows, VOLUME_SHARE, config, _volume_rule(config), nature="observed"),
        first,
        second,
    )


def _noted(evidence: MarketEvidence, first: Segment, second: Segment) -> MarketEvidence:
    """Abstentions keep the research-only limits of both venues in the explanation."""

    if evidence.quality == "valid":
        return evidence
    notes = "; ".join(_notes(first, second))
    return evidence.model_copy(update={"explanation": f"{evidence.explanation}; {notes}"})
