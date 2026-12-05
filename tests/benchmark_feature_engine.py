"""Synthetic bounded feature-engine benchmark, deliberately outside pytest."""

import ctypes
import json
import platform
import tracemalloc
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import perf_counter_ns, process_time_ns

from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.feature_engine import FeatureEngine


def process_peak_working_set() -> int | None:
    if platform.system() != "Windows":
        return None
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t)
            for name in (
                "PeakWorkingSetSize",
                "WorkingSetSize",
                "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage",
                "PagefileUsage",
                "PeakPagefileUsage",
            )
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(Counters),
        wintypes.DWORD,
    ]
    if not psapi.GetProcessMemoryInfo(
        kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    ):
        raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo failed")
    return int(counters.PeakWorkingSetSize)


def main() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    size, repeats = 256, 30
    rows = tuple(
        Sample(
            end_at=start + timedelta(minutes=i + 1),
            available_at=start + timedelta(minutes=i + 1),
            value=Decimal(i + 1),
            reference=f"synthetic:{i}",
        )
        for i in range(size)
    )
    series = SeriesId(
        venue="synthetic",
        market="synthetic",
        instrument="BTC",
        source="synthetic",
        dataset="close",
        version="1",
        unit="quote",
    )
    request = dict(
        series=series,
        samples=rows,
        as_of=rows[-1].available_at,
        window_end=rows[-1].end_at,
        parameters=MetricParameters(window_size=size, min_samples=size, step=timedelta(minutes=1)),
        metrics=("mean", "zscore", "normalization_min_max"),
        complete_revision_set=True,
    )
    engine = FeatureEngine(cache_capacity=1)
    elapsed = []
    cpu = process_time_ns()
    for _ in range(repeats):
        begin = perf_counter_ns()
        engine.snapshot(**request)
        elapsed.append(perf_counter_ns() - begin)
    cpu = process_time_ns() - cpu
    elapsed.sort()
    tracemalloc.start()
    FeatureEngine(cache_capacity=0).snapshot(**request)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(
        json.dumps(
            {
                "synthetic": True,
                "platform": platform.platform(),
                "python": platform.python_version(),
                "instruments": 1,
                "timeframes": 1,
                "features": 3,
                "history": size,
                "repeats": repeats,
                "cache_hits": repeats - 1,
                "throughput_snapshots_s": repeats * 1e9 / sum(elapsed),
                "p50_ms": elapsed[14] / 1e6,
                "p95_ms": elapsed[28] / 1e6,
                "p99_ms": elapsed[29] / 1e6,
                "cpu_seconds": cpu / 1e9,
                "peak_python_bytes_uncached": peak,
                "process_peak_working_set_bytes": process_peak_working_set(),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
