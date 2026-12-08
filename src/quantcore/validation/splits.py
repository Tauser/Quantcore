"""Chronological splits and walk-forward folds with purging and embargo (F6.2).

Segments are half-open ``[start, end)`` and strictly ordered. Between two consecutive
segments (train -> validation -> test) there is a gap of ``label_horizon + embargo``: the
horizon *purges* training samples whose label window would reach into the next segment, and
the embargo covers residual serial dependence. In walk-forward the validation segments of
different folds are disjoint (``step >= validation_length``), so the out-of-sample results
are not reused. ``verify_folds`` re-checks every one of these invariants.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import UTCTimestamp

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Role = Literal["train", "validation", "test"]
type WalkMode = Literal["rolling", "expanding"]


class SplitError(ValueError):
    """The requested split is impossible or breaks an invariant."""


class Segment(BaseModel):
    model_config = _Frozen

    role: Role
    start: UTCTimestamp
    end: UTCTimestamp

    @model_validator(mode="after")
    def validate_segment(self) -> Self:
        if not self.start < self.end:
            raise ValueError("a segment has a positive length")
        return self

    @property
    def length(self) -> timedelta:
        return self.end - self.start


class Fold(BaseModel):
    model_config = _Frozen

    index: Annotated[int, Field(ge=0)]
    train: Segment
    validation: Segment
    gap: Annotated[timedelta, Field(ge=timedelta(0))]


def _scaled(span: timedelta, share: Decimal) -> timedelta:
    return timedelta(seconds=int(Decimal(span.total_seconds()) * share))


def chronological_split(
    start: datetime,
    end: datetime,
    *,
    train_share: Decimal,
    validation_share: Decimal,
    label_horizon: timedelta,
    embargo: timedelta,
) -> tuple[Segment, Segment, Segment]:
    """Train, validation and test in time order, separated by ``label_horizon + embargo``."""

    if not (train_share > 0 and validation_share > 0 and train_share + validation_share < 1):
        raise SplitError("shares must be positive and leave room for the test segment")
    if label_horizon < timedelta(0) or embargo < timedelta(0) or not start < end:
        raise SplitError("horizon and embargo are non-negative and the window is positive")
    gap = label_horizon + embargo
    total = end - start
    train_end = start + _scaled(total, train_share)
    val_start = train_end + gap
    val_end = val_start + _scaled(total, validation_share)
    test_start = val_end + gap
    if not (start < train_end and val_start < val_end and test_start < end):
        raise SplitError("the gaps leave no room for one of the segments")
    return (
        Segment(role="train", start=start, end=train_end),
        Segment(role="validation", start=val_start, end=val_end),
        Segment(role="test", start=test_start, end=end),
    )


def walk_forward_folds(
    start: datetime,
    end: datetime,
    *,
    mode: WalkMode,
    train_length: timedelta,
    validation_length: timedelta,
    step: timedelta,
    label_horizon: timedelta,
    embargo: timedelta,
) -> tuple[Fold, ...]:
    """Rolling (fixed-length train window) or expanding (anchored at ``start``) folds."""

    if min(train_length, validation_length, step) <= timedelta(0):
        raise SplitError("lengths and step are positive")
    if step < validation_length:
        raise SplitError("step must be at least the validation length (disjoint OOS segments)")
    if label_horizon < timedelta(0) or embargo < timedelta(0):
        raise SplitError("horizon and embargo are non-negative")
    gap = label_horizon + embargo
    folds: list[Fold] = []
    index = 0
    while True:
        train_end = start + train_length + index * step
        val_start = train_end + gap
        val_end = val_start + validation_length
        if val_end > end:
            break
        train_start = start if mode == "expanding" else train_end - train_length
        folds.append(
            Fold(
                index=index,
                train=Segment(role="train", start=train_start, end=train_end),
                validation=Segment(role="validation", start=val_start, end=val_end),
                gap=gap,
            )
        )
        index += 1
    if not folds:
        raise SplitError("the window is too short for one fold")
    verify_folds(tuple(folds), start, end, label_horizon=label_horizon, embargo=embargo)
    return tuple(folds)


def verify_folds(
    folds: tuple[Fold, ...],
    start: datetime,
    end: datetime,
    *,
    label_horizon: timedelta,
    embargo: timedelta,
) -> None:
    """Raise ``SplitError`` unless every fold is causal, purged and disjoint in OOS."""

    previous_validation_end: datetime | None = None
    for fold in folds:
        if fold.train.start < start or fold.validation.end > end:
            raise SplitError(f"fold {fold.index} leaves the window")
        if fold.validation.start - fold.train.end < label_horizon + embargo:
            raise SplitError(f"fold {fold.index}: purge/embargo gap too small")
        if previous_validation_end is not None and fold.validation.start < previous_validation_end:
            raise SplitError(f"fold {fold.index}: validation overlaps the previous one")
        previous_validation_end = fold.validation.end
