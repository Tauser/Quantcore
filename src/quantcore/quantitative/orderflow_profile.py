"""Observed trade volume at price, grouped on a zero-anchored tick grid.

POC is the lower boundary of the bin with greatest base volume. Starting there,
the value area expands one occupied bin at a time toward the adjacent candidate
with greater base volume. Both ties favor the lower price. VAL is inclusive and
VAH exclusive. A span can cross unobserved prices without imputing volume.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from quantcore.domain.microstructure import MicroContract
from quantcore.domain.ohlcv import ExactDecimal
from quantcore.quantitative.metrics import _decimal, _fraction
from quantcore.quantitative.orderflow_trades import TradeSelection, TradeWindow


class ProfileBin(MicroContract):
    lower: ExactDecimal
    upper: ExactDecimal
    total_base: ExactDecimal
    total_quote: ExactDecimal
    delta_base: ExactDecimal
    delta_quote: ExactDecimal


class VolumeProfile(MicroContract):
    bins: tuple[ProfileBin, ...]
    poc: ExactDecimal
    val: ExactDecimal
    vah: ExactDecimal
    total_base: ExactDecimal
    total_quote: ExactDecimal
    value_area_base: ExactDecimal


class VolumeProfileResult(TradeWindow):
    """Source revision and profile parameters jointly identify this calculation."""

    tick_size: ExactDecimal
    ticks_per_bin: int
    value_area_fraction: ExactDecimal
    quality: Literal["observed", "empty", "conflict", "off_tick"]
    off_tick_ids: tuple[int, ...]
    profile: VolumeProfile | None


@dataclass(slots=True)
class _Totals:
    base: Fraction = Fraction(0)
    quote: Fraction = Fraction(0)
    delta_base: Fraction = Fraction(0)
    delta_quote: Fraction = Fraction(0)


def _profile(
    occupied: dict[int, _Totals], width: Fraction, area_fraction: Fraction
) -> VolumeProfile:
    ordered = sorted(occupied.items())
    base = sum((totals.base for _, totals in ordered), Fraction(0))
    quote = sum((totals.quote for _, totals in ordered), Fraction(0))
    poc = max(range(len(ordered)), key=lambda i: ordered[i][1].base)
    left = right = poc
    area = ordered[poc][1].base
    target = base * area_fraction
    while area < target:
        if left > 0 and (
            right + 1 == len(ordered) or ordered[left - 1][1].base >= ordered[right + 1][1].base
        ):
            left -= 1
            area += ordered[left][1].base
        else:
            right += 1
            area += ordered[right][1].base
    bins = tuple(
        ProfileBin(
            lower=_decimal(index * width),
            upper=_decimal((index + 1) * width),
            total_base=_decimal(totals.base),
            total_quote=_decimal(totals.quote),
            delta_base=_decimal(totals.delta_base),
            delta_quote=_decimal(totals.delta_quote),
        )
        for index, totals in ordered
    )
    return VolumeProfile(
        bins=bins,
        poc=bins[poc].lower,
        val=bins[left].lower,
        vah=bins[right].upper,
        total_base=_decimal(base),
        total_quote=_decimal(quote),
        value_area_base=_decimal(area),
    )


def volume_profile(
    selection: TradeSelection,
    *,
    tick_size: Decimal,
    ticks_per_bin: int = 1,
    value_area_fraction: Decimal = Decimal("0.70"),
) -> VolumeProfileResult:
    """Evaluate one qualified selection. An off-tick trade invalidates the profile."""
    tick, fraction = _fraction(tick_size), _fraction(value_area_fraction)
    if tick <= 0 or type(ticks_per_bin) is not int or ticks_per_bin <= 0:
        raise ValueError("a positive tick size and positive integer ticks_per_bin are required")
    if not 0 < fraction <= 1:
        raise ValueError("value area fraction must be in (0, 1]")
    occupied: dict[int, _Totals] = defaultdict(_Totals)
    off_tick = []
    profile = None
    quality: Literal["observed", "empty", "conflict", "off_tick"]
    if selection.coverage.conflicts:
        quality = "conflict"
    elif not selection.records:
        quality = "empty"
    else:
        for record in selection.records:
            price = _fraction(record.price)
            ticks = price / tick
            if ticks.denominator != 1:
                off_tick.append(record.id)
                continue
            totals = occupied[ticks.numerator // ticks_per_bin]
            base = _fraction(record.quantity)
            quote = price * base
            sign = 1 if record.aggressor_side == "buy" else -1
            totals.base += base
            totals.quote += quote
            totals.delta_base += sign * base
            totals.delta_quote += sign * quote
        quality = "off_tick" if off_tick else "observed"
        if not off_tick:
            profile = _profile(occupied, tick * ticks_per_bin, fraction)
    return VolumeProfileResult(
        **selection.model_dump(exclude={"records"}),
        tick_size=tick_size,
        ticks_per_bin=ticks_per_bin,
        value_area_fraction=value_area_fraction,
        quality=quality,
        off_tick_ids=tuple(sorted(off_tick)),
        profile=profile,
    )
