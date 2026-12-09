"""Raw and derived Bitcoin metrics, versioned (F8.2).

Nothing here says what a block means for price. The header time is miner-written and can
repeat or go backwards; a mean interval of ten minutes does not close a block at any fixed
hour; a hashrate is an *estimate* from difficulty under that assumption; an explorer's
mempool is one node set's view, not the network. Each figure keeps its scope.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import fmean, median
from typing import Any

from quantcore.onchain.contracts import ObservedBlock

METRIC_VERSION = "1"
HALVING_INTERVAL = 210_000
INITIAL_SUBSIDY_SATS = 50 * 100_000_000
TARGET_SPACING = timedelta(minutes=10)
RETARGET_INTERVAL = 2016


def subsidy_sats(height: int) -> int:
    """Block subsidy in satoshis: 50 BTC halved every 210,000 blocks (zero after 64 halvings)."""

    if height < 0:
        raise ValueError("height cannot be negative")
    halvings = height // HALVING_INTERVAL
    return 0 if halvings >= 64 else INITIAL_SUBSIDY_SATS >> halvings


@dataclass(frozen=True, slots=True)
class HalvingInfo:
    epoch: int
    subsidy_sats: int
    next_halving_height: int
    blocks_remaining: int
    estimated_seconds_remaining: float | None
    note: str = (
        "estimate from the mean interval of the observed window; the average interval does "
        "not fix the time of a block or of the halving"
    )


def halving_info(tip_height: int, mean_interval: timedelta | None = None) -> HalvingInfo:
    epoch = tip_height // HALVING_INTERVAL
    nxt = (epoch + 1) * HALVING_INTERVAL
    remaining = nxt - tip_height
    spacing = mean_interval or TARGET_SPACING
    return HalvingInfo(
        epoch=epoch,
        subsidy_sats=subsidy_sats(tip_height),
        next_halving_height=nxt,
        blocks_remaining=remaining,
        estimated_seconds_remaining=remaining * spacing.total_seconds(),
    )


@dataclass(frozen=True, slots=True)
class IntervalStats:
    n: int
    mean_seconds: float | None
    median_seconds: float | None
    non_positive: int
    note: str = "header times are written by miners: intervals can be zero or negative"


def header_intervals(blocks: Sequence[ObservedBlock]) -> IntervalStats:
    """Intervals between consecutive canonical blocks by *header* time."""

    gaps = [
        (b.header.header_time - a.header.header_time).total_seconds()
        for a, b in zip(blocks, blocks[1:], strict=False)
        if b.header.height == a.header.height + 1
    ]
    if not gaps:
        return IntervalStats(0, None, None, 0)
    return IntervalStats(len(gaps), fmean(gaps), median(gaps), sum(1 for g in gaps if g <= 0))


@dataclass(frozen=True, slots=True)
class ObservationLag:
    n: int
    median_seconds: float | None
    max_seconds: float | None
    negative: int
    note: str = (
        "first local observation minus header time; negative means the miner's clock is ahead "
        "of ours. Only the observation says when a consumer could know the block"
    )


def observation_lag(blocks: Sequence[ObservedBlock]) -> ObservationLag:
    lags = [(b.observed_at - b.header.header_time).total_seconds() for b in blocks]
    if not lags:
        return ObservationLag(0, None, None, 0)
    return ObservationLag(len(lags), median(lags), max(lags), sum(1 for x in lags if x < 0))


def hashrate_estimate(difficulty: float, spacing: timedelta = TARGET_SPACING) -> float:
    """Hashes per second implied by difficulty if blocks come every ``spacing``: an estimate."""

    if difficulty <= 0:
        raise ValueError("difficulty must be positive")
    return difficulty * 2**32 / spacing.total_seconds()


def retarget_progress(tip_height: int) -> tuple[int, int]:
    """(blocks into the current difficulty period, blocks remaining in it)."""

    into = tip_height % RETARGET_INTERVAL
    return into, RETARGET_INTERVAL - into


def fee_summary(fees: Mapping[str, Any], mempool: Mapping[str, Any]) -> dict[str, object]:
    """Recommended fees and mempool size as the *source's node set* sees them."""

    try:
        return {
            "scope": "source_node_view_not_global",
            "fastest_sat_vb": float(fees["fastestFee"]),
            "hour_sat_vb": float(fees["hourFee"]),
            "minimum_sat_vb": float(fees["minimumFee"]),
            "mempool_tx": int(mempool["count"]),
            "mempool_vsize": int(mempool["vsize"]),
            "mempool_total_fee_sats": int(mempool["total_fee"]),
        }
    except KeyError, TypeError, ValueError:
        raise ValueError("fee or mempool payload is missing fields") from None


def mean_interval(blocks: Sequence[ObservedBlock]) -> timedelta | None:
    stats = header_intervals(blocks)
    return (
        None
        if stats.mean_seconds is None or stats.mean_seconds <= 0
        else timedelta(seconds=stats.mean_seconds)
    )


def observed_window(blocks: Sequence[ObservedBlock]) -> tuple[datetime, datetime] | None:
    return None if not blocks else (blocks[0].observed_at, blocks[-1].observed_at)
