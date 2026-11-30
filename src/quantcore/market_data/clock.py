"""Clock supervision for Binance market data. Wall readings are never corrected."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Literal

type ClockHealth = Literal["healthy", "degraded", "inconsistent"]


@dataclass(frozen=True)
class ClockOptions:
    interval: float = 5
    warn_offset_ms: float = 1_000
    max_offset_ms: float = 30_000
    max_uncertainty_ms: float = 1_000
    jump_ms: float = 1_000
    future_ms: float = 2_000

    def __post_init__(self) -> None:
        if (
            not all(
                isfinite(value) and value > 0
                for value in (
                    self.interval,
                    self.warn_offset_ms,
                    self.max_offset_ms,
                    self.max_uncertainty_ms,
                    self.jump_ms,
                    self.future_ms,
                )
            )
            or self.warn_offset_ms >= self.max_offset_ms
        ):
            raise ValueError("invalid clock monitoring limits")


@dataclass(frozen=True)
class ClockSample:
    exchange_at: datetime
    received_at: datetime
    offset_ms: float
    uncertainty_ms: float
    request_rtt_ms: float


@dataclass(frozen=True)
class ClockStatus:
    health: ClockHealth
    reason: str
    sample: ClockSample | None
    sample_age_seconds: float | None
    local_jumps: int


class ClockMonitor:
    def __init__(
        self, options: ClockOptions, now: Callable[[], datetime], tick: Callable[[], float]
    ) -> None:
        self.options = options
        self.now = now
        self.tick = tick
        self.sample: ClockSample | None = None
        self.sample_tick: float | None = None
        self.anchor: tuple[datetime, float] | None = None
        self.started: float | None = None
        self.generation = 0
        self.jumps = 0
        self.failed = False

    def read(self) -> tuple[datetime, float]:
        wall, tick = self.now(), self.tick()
        if self.started is None:
            self.started = tick
        if self.anchor is not None:
            old_wall, old_tick = self.anchor
            drift = abs((wall - old_wall).total_seconds() - (tick - old_tick)) * 1_000
            if drift >= self.options.jump_ms:
                self.jumps += 1
                self.generation += 1
                self.sample_tick = None
        self.anchor = wall, tick
        return wall, tick

    def observe(
        self, exchange: datetime, received: datetime, request_rtt_ms: float, tick: float
    ) -> None:
        half = request_rtt_ms / 2
        self.sample = ClockSample(
            exchange,
            received,
            (exchange - received).total_seconds() * 1_000 + half,
            half + 1,
            request_rtt_ms,
        )
        self.sample_tick = tick
        self.failed = False

    def status(self, tick: float) -> ClockStatus:
        age = None if self.sample_tick is None else tick - self.sample_tick
        sample = self.sample
        health: ClockHealth = "degraded"
        if age is None and self.jumps:
            health, reason = "inconsistent", "local_clock_jump"
        elif (
            age is None
            and self.started is not None
            and tick - self.started > self.options.interval * 3
        ):
            health, reason = "inconsistent", "missing_sample"
        elif age is None or sample is None:
            reason = "probe_failed" if self.failed else "awaiting_sample"
        elif age > self.options.interval * 3:
            health, reason = "inconsistent", "stale_sample"
        elif abs(sample.offset_ms) + sample.uncertainty_ms > self.options.max_offset_ms:
            health, reason = "inconsistent", "offset_limit"
        elif self.failed or sample.uncertainty_ms > self.options.max_uncertainty_ms:
            reason = "probe_failed" if self.failed else "uncertain_sample"
        elif abs(sample.offset_ms) + sample.uncertainty_ms > self.options.warn_offset_ms:
            reason = "offset_warning"
        else:
            health, reason = "healthy", "within_limits"
        return ClockStatus(health, reason, sample, age, self.jumps)

    def qualified_generation(self) -> int | None:
        """Return a receipt token only when the local clock is healthy."""
        _, tick = self.read()
        return self.generation if self.status(tick).health == "healthy" else None

    def accepts(self, event: datetime, received: datetime, tick: float) -> bool:
        status = self.status(tick)
        if status.health == "inconsistent":
            return False
        margin = self.options.future_ms
        if status.sample is not None and status.sample_age_seconds is not None:
            sample = status.sample
            if sample.uncertainty_ms <= self.options.max_uncertainty_ms:
                margin += sample.offset_ms + sample.uncertainty_ms
        return (event - received).total_seconds() * 1_000 <= margin
