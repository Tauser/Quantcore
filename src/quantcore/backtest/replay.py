"""Causal replay over a frozen dataset with a simulated event clock (05.1).

Records are applied in availability order with a stable tie-break, so the state at a
cutoff holds exactly what was knowable then. A view is bound to one clock instant and
refuses to be read after the replay advances, so a consumer cannot keep a handle that
later shows the future. The replay never touches the network: it reads only the
dataset it was given, after verifying it, and refuses an ineligible one.
"""

import bisect
import hashlib
import random
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from quantcore.backtest.dataset import (
    Dataset,
    DatasetRefused,
    Purpose,
    ReplayRecord,
    SeriesRef,
    verify_dataset,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.quantitative.contracts import Sample
from quantcore.quantitative.indicator_types import IndicatorBar

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
type BarField = Literal["open", "high", "low", "close", "base_volume", "quote_volume"]


class ReplayError(RuntimeError):
    """The replay was driven against its causal contract (time travel, bad resume)."""


class ReplayConfig(BaseModel):
    """Replay settings; the fingerprint enters checkpoints and run hashes."""

    model_config = _Frozen

    purpose: Purpose
    seed: Annotated[int, Field(ge=0)] = 0
    page_size: Annotated[int, Field(ge=1, le=100_000)] = 1_000

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class ReplayCheckpoint(BaseModel):
    """Where a replay stopped; resuming verifies dataset, config and applied state."""

    model_config = _Frozen

    manifest_hash: str
    config_fingerprint: str
    position: Annotated[int, Field(ge=0)]
    clock: UTCTimestamp | None
    state_hash: str


@dataclass(slots=True)
class _Series:
    opens: list[datetime] = field(default_factory=list)
    revisions: dict[datetime, list[ReplayRecord]] = field(default_factory=dict)
    quarantined: dict[datetime, list[ReplayRecord]] = field(default_factory=dict)

    def apply(self, record: ReplayRecord) -> None:
        opened = record.open_time
        if opened not in self.revisions and opened not in self.quarantined:
            bisect.insort(self.opens, opened)
        if record.kind == "bar":
            self.revisions.setdefault(opened, []).append(record)
        else:
            self.quarantined.setdefault(opened, []).append(record)


class Replay:
    """Deterministic replay of one verified, eligible dataset."""

    def __init__(
        self,
        dataset: Dataset,
        config: ReplayConfig,
        *,
        expected_manifest_hash: str | None = None,
    ) -> None:
        verify_dataset(dataset, manifest_hash=expected_manifest_hash)
        manifest = dataset.manifest
        if config.purpose != manifest.spec.purpose:
            raise DatasetRefused(
                f"dataset was frozen for {manifest.spec.purpose}, not {config.purpose}"
            )
        if not manifest.eligible:
            raise DatasetRefused("dataset is ineligible: " + ", ".join(manifest.refusals))
        self.dataset = dataset
        self.config = config
        self.manifest_hash = dataset.manifest_hash
        self._records = dataset.records
        self._series = {item.key: _Series() for item in manifest.spec.universe}
        self._position = 0
        self._clock: datetime | None = None
        self._epoch = 0
        self._digest = hashlib.sha256(f"{self.manifest_hash}:{config.fingerprint()}".encode())

    @property
    def clock(self) -> datetime | None:
        return self._clock

    @property
    def position(self) -> int:
        return self._position

    @property
    def total(self) -> int:
        return len(self._records)

    @property
    def done(self) -> bool:
        return self._position == len(self._records)

    @property
    def knowledge(self) -> str:
        return self.dataset.manifest.spec.mode

    def _apply(self, record: ReplayRecord) -> None:
        self._series[record.series.key].apply(record)
        self._digest.update(record.model_dump_json().encode())
        self._position += 1

    def _move(self, instant: datetime) -> None:
        if self._clock is not None and instant < self._clock:
            raise ReplayError("the replay clock cannot move backwards")
        self._clock = instant
        self._epoch += 1

    def advance_to(self, cutoff: datetime) -> tuple[ReplayRecord, ...]:
        """Apply every record available at or before ``cutoff`` and set the clock."""

        instant = _TIMESTAMP.validate_python(cutoff)
        self._move(instant)
        start = self._position
        while self._position < len(self._records):
            record = self._records[self._position]
            if record.available_at > instant:
                break
            self._apply(record)
        return self._records[start : self._position]

    def pages(self) -> Iterator[tuple[ReplayRecord, ...]]:
        """Stream the remaining records in pages, moving the clock with each page.

        A page never splits records that share an availability instant, so the clock
        after a page shows complete knowledge at that instant.
        """

        size = self.config.page_size
        while self._position < len(self._records):
            end = min(self._position + size, len(self._records))
            last = self._records[end - 1].available_at
            while end < len(self._records) and self._records[end].available_at == last:
                end += 1
            self._move(last)
            start = self._position
            for record in self._records[start:end]:
                self._apply(record)
            yield self._records[start:end]

    def view(self) -> ReplayView:
        if self._clock is None:
            raise ReplayError("advance the replay before reading it")
        return ReplayView(self, self._epoch, self._clock)

    def checkpoint(self) -> ReplayCheckpoint:
        return ReplayCheckpoint(
            manifest_hash=self.manifest_hash,
            config_fingerprint=self.config.fingerprint(),
            position=self._position,
            clock=self._clock,
            state_hash=self._digest.hexdigest(),
        )

    @classmethod
    def resume(cls, dataset: Dataset, config: ReplayConfig, checkpoint: ReplayCheckpoint) -> Replay:
        """Rebuild the state up to the checkpoint and verify it is the same state."""

        replay = cls(dataset, config)
        if checkpoint.manifest_hash != replay.manifest_hash:
            raise ReplayError("checkpoint belongs to another dataset")
        if checkpoint.config_fingerprint != config.fingerprint():
            raise ReplayError("checkpoint belongs to another replay configuration")
        if checkpoint.position > replay.total:
            raise ReplayError("checkpoint position is beyond the dataset")
        for record in replay._records[: checkpoint.position]:
            replay._apply(record)
        if checkpoint.clock is not None:
            if checkpoint.position and checkpoint.clock < (
                replay._records[checkpoint.position - 1].available_at
            ):
                raise ReplayError("checkpoint clock precedes its applied records")
            if (
                checkpoint.position < replay.total
                and replay._records[checkpoint.position].available_at <= checkpoint.clock
            ):
                raise ReplayError("checkpoint left out records known at its clock")
            replay._move(checkpoint.clock)
        elif checkpoint.position:
            raise ReplayError("checkpoint with applied records needs a clock")
        if replay._digest.hexdigest() != checkpoint.state_hash:
            raise ReplayError("checkpoint state hash mismatch")
        return replay

    def rng(self, name: str) -> random.Random:
        """Deterministic generator for a named consumer, derived from the seed."""

        material = f"{self.config.seed}:{self.manifest_hash}:{name}".encode()
        return random.Random(int.from_bytes(hashlib.sha256(material).digest()[:8], "big"))


class ReplayView:
    """Read-only knowledge at one clock instant; it expires when the replay moves."""

    def __init__(self, replay: Replay, epoch: int, as_of: datetime) -> None:
        self._replay = replay
        self._epoch = epoch
        self.as_of = as_of
        self.knowledge = replay.knowledge
        self.anchor = replay.dataset.manifest.spec.start

    def _state(self, series: SeriesRef) -> _Series:
        if self._replay._epoch != self._epoch:
            raise ReplayError("view expired: the replay clock has moved")
        try:
            return self._replay._series[series.key]
        except KeyError as exc:
            raise ReplayError(f"series outside the dataset: {series.label}") from exc

    def bars(self, series: SeriesRef, window: int | None = None) -> tuple[IndicatorBar, ...]:
        """Latest known revision of each non-quarantined candle, oldest first."""

        state = self._state(series)
        result: list[IndicatorBar] = []
        for opened in reversed(state.opens):
            if window is not None and len(result) >= window:
                break
            if opened in state.quarantined or opened not in state.revisions:
                continue
            bar = state.revisions[opened][-1].bar
            if bar is not None:
                result.append(bar)
        result.reverse()
        return tuple(result)

    def samples(
        self, series: SeriesRef, field_name: BarField = "close", window: int | None = None
    ) -> tuple[Sample, ...]:
        """Every known revision as a ``Sample``; quarantined candles become conflicts.

        This is the complete revision set at the cutoff that ``FeatureEngine`` needs.
        """

        state = self._state(series)
        opens = state.opens[-window:] if window is not None else state.opens
        result: list[Sample] = []
        for opened in opens:
            for record in state.revisions.get(opened, ()):
                bar = record.bar
                if bar is None:  # pragma: no cover - guarded by the record contract
                    continue
                value: Decimal | None = getattr(bar, field_name)
                result.append(
                    Sample(
                        end_at=bar.end_at,
                        available_at=bar.available_at,
                        value=value,
                        reference=bar.reference,
                        quality="valid" if value is not None else "insufficient",
                    )
                )
            for record in state.quarantined.get(opened, ()):
                result.append(
                    Sample(
                        end_at=record.end_time,
                        available_at=max(record.end_time, record.available_at),
                        value=None,
                        reference=f"{series.label}:{opened.isoformat()}:{record.reason}",
                        quality="conflict",
                    )
                )
        return tuple(result)

    def aggregate(
        self, series: SeriesRef, step: timedelta, window: int | None = None
    ) -> tuple[IndicatorBar, ...]:
        """Complete larger candles only: every constituent known, none quarantined.

        Windows are aligned to the dataset start (declare a start on the venue's own
        boundary, e.g. Monday for weeks). The window still forming at the cutoff,
        or one missing any constituent, is left out instead of being shown partial.
        """

        base = series.step
        if step <= base or step % base:
            raise ValueError("aggregation step must be a larger multiple of the series step")
        epoch = self._replay.dataset.manifest.spec.start
        size = step // base
        groups: dict[datetime, list[IndicatorBar]] = {}
        for bar in self.bars(series):
            start = bar.open_at - (bar.open_at - epoch) % step
            groups.setdefault(start, []).append(bar)
        result: list[IndicatorBar] = []
        state = self._state(series)
        for start in sorted(groups):
            group = groups[start]
            if len(group) != size or any(
                opened in state.quarantined
                for opened in (start + base * index for index in range(size))
            ):
                continue
            result.append(
                IndicatorBar(
                    open_at=start,
                    end_at=start + step,
                    available_at=max(bar.available_at for bar in group),
                    open=group[0].open,
                    high=max(bar.high for bar in group),
                    low=min(bar.low for bar in group),
                    close=group[-1].close,
                    base_volume=sum((bar.base_volume for bar in group), Decimal(0)),
                    quote_volume=(
                        sum((bar.quote_volume or Decimal(0) for bar in group), Decimal(0))
                        if all(bar.quote_volume is not None for bar in group)
                        else None
                    ),
                    reference=f"{group[0].reference}+{int(step.total_seconds())}s",
                )
            )
        return tuple(result[-window:] if window is not None else result)


def replay_cutoffs(start: datetime, end: datetime, every: timedelta) -> Sequence[datetime]:
    """Evenly spaced decision instants in ``[start, end]``."""

    first, last = _TIMESTAMP.validate_python(start), _TIMESTAMP.validate_python(end)
    if every <= timedelta(0) or last < first:
        raise ValueError("cutoffs need a positive spacing and an ordered range")
    count = (last - first) // every
    return tuple(first + every * index for index in range(count + 1))
