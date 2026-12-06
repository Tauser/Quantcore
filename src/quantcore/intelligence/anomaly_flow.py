"""Flow and book anomalies of F3.4: transient imbalance, add/cancel and mirror trades.

Public feeds are aggregated and anonymous. They show executions with an aggressor
side and net changes of visible depth; they do not show accounts, individual
orders or cancellations. So the book and tape patterns here are only *compatible*
with spoofing/layering or wash trading. They are published as ``hypothesis`` with
alternative explanations and never attribute manipulation to a venue or trader.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.anomaly_candles import median, robust_scale
from quantcore.intelligence.engine import Finding, Method, nearest_margin
from quantcore.intelligence.evidence import EvidenceInput, EvidenceQuality, MarketEvidence
from quantcore.intelligence.flow_window import (
    BookWindow,
    FlowWindow,
    classify_windows,
    flow_window,
    sign,
)
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import MissingInput, WarmUp
from quantcore.quantitative.orderflow_trades import ObservedTrade, TradeSelection

TRANSIENT = Method(
    "anomaly",
    "transient-flow-imbalance",
    "1",
    frozenset(
        {
            "transient_buy_imbalance",
            "transient_sell_imbalance",
            "persistent_buy_imbalance",
            "persistent_sell_imbalance",
            "none",
        }
    ),
)
ADD_CANCEL = Method(
    "anomaly",
    "book-add-cancel-candidate",
    "1",
    frozenset(
        {
            "bid_add_cancel_candidate",
            "ask_add_cancel_candidate",
            "two_sided_add_cancel_candidate",
            "none",
        }
    ),
)
MIRROR = Method(
    "anomaly",
    "mirror-trade-candidate",
    "1",
    frozenset({"mirror_pattern_candidate", "none"}),
)

PUBLIC_FEED_NOTE = "aggregated public feeds cannot prove intent or identify participants"
_FrozenConfig = ConfigDict(frozen=True, extra="forbid", strict=True)
_Positive = Annotated[ExactDecimal, Field(gt=0)]
_Share = Annotated[ExactDecimal, Field(gt=0, lt=1)]


class TransientConfig(BaseModel):
    """Shock bucket = the one before the last ``after_buckets``; baseline = earlier ones."""

    model_config = _FrozenConfig

    baseline: Annotated[int, Field(ge=10)] = 30
    after_buckets: Annotated[int, Field(gt=0)] = 3
    z: _Positive = Decimal(4)
    min_share: _Share = Decimal("0.50")
    persist_share: _Share = Decimal("0.20")


def _share(buy: Decimal, sell: Decimal) -> Decimal | None:
    total = buy + sell
    return (buy - sell) / total if total else None


def _transient_rule(config: TransientConfig) -> Callable[[tuple[FlowWindow, ...]], Finding]:
    def rule(windows: tuple[FlowWindow, ...]) -> Finding:
        (window,) = windows
        needed = config.baseline + 1 + config.after_buckets
        buckets = window.buckets[-needed:]
        if len(buckets) < needed:
            raise WarmUp(f"{len(buckets)} buckets, {needed} required")
        baseline = buckets[: config.baseline]
        shock = buckets[config.baseline]
        after = buckets[config.baseline + 1 :]
        shares = [s for b in baseline if (s := _share(b.buy_base, b.sell_base)) is not None]
        if len(shares) < config.baseline // 2:
            raise MissingInput(f"{len(shares)} active baseline buckets")
        shock_share = _share(shock.buy_base, shock.sell_base)
        if shock_share is None:
            raise MissingInput("no trade in the shock bucket")
        center, scale = robust_scale(shares)
        z = (shock_share - center) / scale
        volume_center = median([b.total_base for b in baseline])
        after_share = _share(
            sum((b.buy_base for b in after), Decimal(0)),
            sum((b.sell_base for b in after), Decimal(0)),
        )
        measurements: dict[str, tuple[Decimal, str]] = {
            "shock_delta_share": (shock_share, "1"),
            "shock_z": (z, "robust_z"),
            "shock_volume_ratio": (
                shock.total_base / volume_center if volume_center else Decimal(0),
                "1",
            ),
            "baseline_buckets": (Decimal(len(shares)), "count"),
            **window.coverage_measurements(),
        }
        if after_share is not None:
            measurements["after_delta_share"] = (after_share, "1")
        margin = min(
            nearest_margin(abs(z), (config.z,), config.z),
            nearest_margin(abs(shock_share), (config.min_share,), Decimal(1)),
        )
        if abs(z) < config.z or abs(shock_share) < config.min_share:
            return Finding(
                state="none",
                explanation=f"shock share {shock_share:.3f}, z {z:.2f} below thresholds",
                measurements=measurements,
                margin=margin,
            )
        side = "buy" if shock_share > 0 else "sell"
        direction = sign(shock_share)
        persistent = after_share is not None and direction * after_share >= config.persist_share
        state = f"{'persistent' if persistent else 'transient'}_{side}_imbalance"
        return Finding(
            state=state,
            explanation=(
                f"{side} imbalance {shock_share:.3f} (z {z:.2f}) then "
                f"{'none' if after_share is None else f'{after_share:.3f}'} over "
                f"{config.after_buckets} buckets"
            ),
            measurements=measurements,
            strength=min(Decimal(100), 10 * abs(z)),
            margin=margin,
            contradictions=(
                "alternative: one large parent order or a liquidation burst",
                "alternative: reaction to news or to another venue (latency arbitrage)",
            ),
        )

    return rule


def classify_transient(window: FlowWindow, config: TransientConfig | None = None) -> MarketEvidence:
    config = config or TransientConfig()
    return classify_windows(
        (window,), TRANSIENT, config, _transient_rule(config), nature="inferred"
    )


class AddCancelConfig(BaseModel):
    """Depth within the band that jumps and vanishes while little of it trades."""

    model_config = _FrozenConfig

    baseline: Annotated[int, Field(ge=5)] = 20
    growth: Annotated[ExactDecimal, Field(gt=1)] = Decimal(3)
    retain: Annotated[ExactDecimal, Field(gt=1)] = Decimal("1.5")
    max_life: Annotated[int, Field(gt=0)] = 10
    max_fill_share: _Share = Decimal("0.20")
    max_mid_move_bps: _Positive = Decimal(5)

    @model_validator(mode="after")
    def validate_config(self) -> Self:
        if self.retain >= self.growth:
            raise ValueError("retain must be below growth")
        return self


@dataclass(frozen=True, slots=True)
class _Episode:
    side: str
    added_at: datetime
    removed_at: datetime
    added_base: Decimal
    executed_base: Decimal
    mid_move_bps: Decimal


def _episodes(
    book: BookWindow, flow: FlowWindow, config: AddCancelConfig
) -> tuple[list[_Episode], int]:
    samples = book.samples
    episodes: list[_Episode] = []
    additions = 0
    for side in ("bid", "ask"):
        depth = [
            (s.metrics.band_bid if side == "bid" else s.metrics.band_ask).base for s in samples
        ]
        index = config.baseline
        while index < len(samples):
            base = median(depth[index - config.baseline : index])
            if not base or depth[index] < config.growth * base:
                index += 1
                continue
            additions += 1
            removed = next(
                (
                    j
                    for j in range(index + 1, min(len(samples), index + 1 + config.max_life))
                    if depth[j] <= config.retain * base
                ),
                None,
            )
            if removed is None:
                index += 1
                continue
            start, end = samples[index].at, samples[removed].at
            if end > flow.buckets[-1].end_at:
                break  # executions after the trade window are unknown
            # Overlapping buckets count whole: off-grid samples overstate execution,
            # which biases against a candidate rather than for it.
            hits = [b for b in flow.buckets if b.open_at < end and start < b.end_at]
            # Bid depth is consumed by sell aggressors, ask depth by buy aggressors.
            executed = sum(
                ((b.sell_base if side == "bid" else b.buy_base) for b in hits), Decimal(0)
            )
            mid_a, mid_b = samples[index].metrics.mid, samples[removed].metrics.mid
            episodes.append(
                _Episode(
                    side,
                    start,
                    end,
                    depth[index] - base,
                    executed,
                    10_000 * abs(mid_b / mid_a - 1),
                )
            )
            index = removed + 1
    return episodes, additions


def _add_cancel_rule(
    config: AddCancelConfig,
) -> Callable[[tuple[BookWindow | FlowWindow, ...]], Finding]:
    def rule(windows: tuple[BookWindow | FlowWindow, ...]) -> Finding:
        book, flow = windows
        assert isinstance(book, BookWindow) and isinstance(flow, FlowWindow)
        if len(book.samples) <= config.baseline:
            raise WarmUp(f"{len(book.samples)} samples, more than {config.baseline} required")
        if flow.buckets[0].open_at > book.samples[config.baseline].at:
            raise MissingInput("trade buckets do not cover the book episodes")
        episodes, additions = _episodes(book, flow, config)
        candidates = [
            e
            for e in episodes
            if e.executed_base <= config.max_fill_share * e.added_base
            and e.mid_move_bps <= config.max_mid_move_bps
        ]
        sides = sorted({e.side for e in candidates})
        measurements: dict[str, tuple[Decimal, str]] = {
            "samples": (Decimal(len(book.samples)), "count"),
            "depth_additions": (Decimal(additions), "count"),
            "removed_additions": (Decimal(len(episodes)), "count"),
            "candidate_episodes": (Decimal(len(candidates)), "count"),
            "candidate_rate": (
                Decimal(len(candidates)) / (len(book.samples) - config.baseline),
                "per_sample",
            ),
        }
        if candidates:
            last = candidates[-1]
            measurements |= {
                "last_added_base": (last.added_base, book.series.unit),
                "last_executed_base": (last.executed_base, book.series.unit),
                "last_life_seconds": (
                    Decimal((last.removed_at - last.added_at) / timedelta(seconds=1)),
                    "s",
                ),
                "last_mid_move_bps": (last.mid_move_bps, "bps"),
            }
        state = (
            "none"
            if not sides
            else "two_sided_add_cancel_candidate"
            if len(sides) == 2
            else f"{sides[0]}_add_cancel_candidate"
        )
        return Finding(
            state=state,
            explanation=(
                f"{len(candidates)} of {additions} depth additions vanished within "
                f"{config.max_life} samples with at most {config.max_fill_share} executed"
            ),
            measurements=measurements,
            contradictions=(
                PUBLIC_FEED_NOTE,
                "net depth changes do not separate cancels from replaced orders",
                "alternative: market makers requoting after volatility or inventory change",
                "alternative: liquidity moved outside the sampled band or to another venue",
            ),
        )

    return rule


def classify_add_cancel(
    book: BookWindow, flow: FlowWindow, config: AddCancelConfig | None = None
) -> MarketEvidence:
    """Book and trades of one instrument with the same step (book sampled each step)."""

    config = config or AddCancelConfig()
    if (book.series.venue, book.series.market, book.series.instrument) != (
        flow.series.venue,
        flow.series.market,
        flow.series.instrument,
    ):
        raise ValueError("book and trades must describe the same instrument")
    windows: tuple[BookWindow | FlowWindow, ...] = (book, flow)
    return classify_windows(
        windows, ADD_CANCEL, config, _add_cancel_rule(config), nature="hypothesis"
    )


@dataclass(frozen=True, slots=True)
class TapeWindow:
    """A flow window plus the individual trades of its closed buckets."""

    flow: FlowWindow
    records: tuple[ObservedTrade, ...]

    @property
    def series(self) -> SeriesId:
        return self.flow.series

    @property
    def step(self) -> timedelta:
        return self.flow.step

    @property
    def as_of(self) -> datetime:
        return self.flow.as_of

    @property
    def quality(self) -> EvidenceQuality:
        return self.flow.quality

    @property
    def note(self) -> str:
        return self.flow.note

    @property
    def last_end(self) -> datetime:
        return self.flow.last_end

    @property
    def has_data(self) -> bool:
        return self.flow.has_data

    def evidence_input(self) -> EvidenceInput:
        return self.flow.evidence_input()

    def references(self) -> tuple[str, ...]:
        return self.flow.references()


def tape_window(
    selection: TradeSelection, *, step: timedelta, watermark: datetime | None = None
) -> TapeWindow:
    window = flow_window(selection, step=step, watermark=watermark)
    if not window.buckets:
        return TapeWindow(window, ())
    start, end = window.buckets[0].open_at, window.buckets[-1].end_at
    records = tuple(
        sorted(
            (r for r in selection.records if start <= r.event_at < end),
            key=lambda r: (r.event_at, r.id),
        )
    )
    return TapeWindow(window, records)


class MirrorConfig(BaseModel):
    """Consecutive trades with equal price and size and opposite aggressors."""

    model_config = _FrozenConfig

    max_gap: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(milliseconds=500)
    min_pairs: Annotated[int, Field(gt=0)] = 5
    min_share: _Share = Decimal("0.10")
    min_control_ratio: Annotated[ExactDecimal, Field(gt=0)] = Decimal(2)
    min_records: Annotated[int, Field(gt=1)] = 50


def _pairs(records: Sequence[ObservedTrade], max_gap: timedelta) -> tuple[int, int]:
    mirror = control = 0
    index = 0
    while index + 1 < len(records):
        left, right = records[index], records[index + 1]
        if (
            left.price == right.price
            and left.quantity == right.quantity
            and right.event_at - left.event_at <= max_gap
        ):
            if left.aggressor_side != right.aggressor_side:
                mirror += 1
            else:
                control += 1
            index += 2
            continue
        index += 1
    return mirror, control


def _mirror_rule(config: MirrorConfig) -> Callable[[tuple[TapeWindow, ...]], Finding]:
    def rule(windows: tuple[TapeWindow, ...]) -> Finding:
        (window,) = windows
        records = window.records
        if len(records) < config.min_records:
            raise MissingInput(f"{len(records)} trades, {config.min_records} required")
        mirror, control = _pairs(records, config.max_gap)
        share = Decimal(2 * mirror) / len(records)
        ratio = Decimal(mirror) / control if control else Decimal(mirror)
        measurements: dict[str, tuple[Decimal, str]] = {
            "records": (Decimal(len(records)), "count"),
            "mirror_pairs": (Decimal(mirror), "count"),
            "same_side_control_pairs": (Decimal(control), "count"),
            "mirror_share": (share, "1"),
            "mirror_to_control_ratio": (ratio, "1"),
            **window.flow.coverage_measurements(),
        }
        hit = (
            mirror >= config.min_pairs
            and share >= config.min_share
            and ratio >= config.min_control_ratio
        )
        return Finding(
            state="mirror_pattern_candidate" if hit else "none",
            explanation=(
                f"{mirror} mirror pairs ({share:.3f} of trades) against {control} "
                "same-side pairs of equal price and size"
            ),
            measurements=measurements,
            margin=nearest_margin(share, (config.min_share,), Decimal(1)),
            contradictions=(
                PUBLIC_FEED_NOTE,
                "public trades carry no account IDs: self-trades cannot be identified",
                "alternative: algorithms trading fixed lot sizes on both sides",
                "alternative: one order matched against an iceberg at one price",
            ),
        )

    return rule


def classify_mirror(window: TapeWindow, config: MirrorConfig | None = None) -> MarketEvidence:
    config = config or MirrorConfig()
    return classify_windows((window,), MIRROR, config, _mirror_rule(config), nature="hypothesis")
