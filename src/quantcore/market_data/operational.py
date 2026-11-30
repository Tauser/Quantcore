"""Typed process and per-series status for local operation and future API use."""

import ctypes
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from quantcore.domain.ohlcv import CandleSeries
from quantcore.market_data.clock import ClockStatus

type SeriesHealth = Literal[
    "initializing", "healthy", "degraded", "recovering", "unavailable", "stopped"
]


@dataclass(frozen=True)
class SeriesStatus:
    series: CandleSeries
    health: SeriesHealth
    last_event_at: datetime | None
    last_received_at: datetime | None
    last_processed_at: datetime | None
    last_persisted_at: datetime | None
    last_effectively_available_at: datetime | None
    latest_final_open: datetime | None
    raw_receive_delay_ms: float | None
    last_receive_age_seconds: float | None
    checkpoint: datetime | None
    pending_gap_ranges: int | None
    conflict_records: int | None
    recovery: Literal["idle", "running", "pending", "failed", "blocked"]


@dataclass(frozen=True)
class OperationalStatus:
    observed_at: datetime
    clock: ClockStatus
    connection_state: str
    series: tuple[SeriesStatus, ...]
    counters: dict[str, int]
    events_per_second: float | None
    persisted_per_second: float | None
    last_processing_ms: float | None
    last_persistence_ms: float | None
    cpu_percent_of_one_core: float | None
    resident_memory_bytes: int | None
    queue_depth: int
    queue_capacity: int
    queue_high_water: int
    sqlite_bytes: int | None
    storage_status_available: bool


def resident_memory_bytes() -> int | None:
    if sys.platform == "linux":
        try:
            return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except OSError, ValueError, IndexError:
            return None
    if sys.platform == "win32":

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_uint32),
                ("faults", ctypes.c_uint32),
                ("peak_working_set", ctypes.c_size_t),
                ("working_set", ctypes.c_size_t),
                ("pool", ctypes.c_size_t * 6),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        get_memory = ctypes.windll.kernel32.K32GetProcessMemoryInfo
        get_memory.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_uint32]
        get_memory.restype = ctypes.c_int
        if get_memory(ctypes.c_void_p(-1), ctypes.byref(counters), counters.cb):
            return int(counters.working_set)
    return None
