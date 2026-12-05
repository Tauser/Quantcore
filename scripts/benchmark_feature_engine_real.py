"""Measure serial feature snapshots on the frozen USD-M candle audit, offline."""

import argparse
import json
import os
import platform
from collections.abc import Callable
from decimal import localcontext
from functools import partial
from math import ceil
from pathlib import Path
from time import perf_counter_ns, process_time_ns

from smoke_feature_engine import (
    _CUTOFF,
    _METRICS,
    _SNAPSHOT,
    _SOURCE_HASH,
    _SOURCE_STEP,
    _WINDOW,
    _aggregate,
    _read_snapshot,
)

from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.feature_engine import FeatureEngine, FeatureSnapshot
from quantcore.quantitative.feature_timeframes import Timeframe


def _cpu_name(system: str) -> str:
    if system == "Windows":
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        ) as key:
            value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
        return str(value).strip()
    if system == "Linux" and Path("/proc/cpuinfo").is_file():
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            field, _, value = line.partition(":")
            if field.strip() == "model name":
                return value.strip()
    return platform.processor() or platform.machine()


def _peak_rss_bytes(system: str) -> int | None:
    if system in {"Darwin", "Linux"}:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak * (1024 if system == "Linux" else 1))
    if system != "Windows":
        return None

    import ctypes
    from ctypes import wintypes

    class ProcessMemoryCounters(ctypes.Structure):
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

    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ProcessMemoryCounters),
        wintypes.DWORD,
    ]
    if not psapi.GetProcessMemoryInfo(
        kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    ):
        raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo failed")
    return int(counters.PeakWorkingSetSize)


def _measure(
    snapshot: Callable[[], FeatureSnapshot],
    reference: FeatureSnapshot,
    repeats: int,
    *,
    cache_enabled: bool,
) -> dict[str, object]:
    timings = []
    cache_hits = 0
    cpu_start = process_time_ns()
    wall_start = perf_counter_ns()
    for _ in range(repeats):
        started = perf_counter_ns()
        result = snapshot()
        timings.append(perf_counter_ns() - started)
        # A cache hit returns the exact snapshot object from the priming call.
        cache_hits += result is reference
    wall_ns = perf_counter_ns() - wall_start
    cpu_ns = process_time_ns() - cpu_start
    if cache_hits != (repeats if cache_enabled else 0) or result != reference:
        raise ValueError("unexpected cache behavior or snapshot result")
    timings.sort()
    return {
        "cache_capacity": int(cache_enabled),
        "cache_hits": cache_hits,
        "repeats": repeats,
        "wall_seconds": wall_ns / 1e9,
        "cpu_seconds": cpu_ns / 1e9,
        "throughput_snapshots_per_second": repeats * 1e9 / wall_ns,
        "latency_ms": {f"p{p}": timings[ceil(repeats * p / 100) - 1] / 1e6 for p in (50, 95, 99)},
    }


def _compare_cache(
    samples: tuple[Sample, ...],
    series: SeriesId,
    frame: Timeframe,
    minutes: int,
    window: int,
    metrics: tuple[str, ...],
    repeats: int,
) -> dict[str, object]:
    parameters = MetricParameters(
        window_size=window, min_samples=window, step=minutes * _SOURCE_STEP
    )
    measurements = {}
    reference = None
    for cache_enabled in (False, True):
        engine = FeatureEngine(cache_capacity=int(cache_enabled))
        snapshot = partial(
            engine.snapshot,
            series=series,
            samples=samples,
            as_of=_CUTOFF,
            window_end=samples[-1].end_at,
            parameters=parameters,
            metrics=metrics,
            complete_revision_set=True,
        )
        primed = snapshot()
        if len(primed.features) != len(metrics) or any(
            feature.quality != "valid" or feature.valid_count != window
            for feature in primed.features
        ):
            raise ValueError("benchmark requires a fully observed feature window")
        if reference is not None and primed != reference:
            raise ValueError("cache modes disagree")
        reference = primed
        mode = "warm_cache" if cache_enabled else "cache_disabled"
        measurements[mode] = _measure(snapshot, primed, repeats, cache_enabled=cache_enabled)
    return {
        "timeframe": frame,
        "metrics": metrics,
        "history_samples": len(samples),
        "window_size": window,
        "snapshots": measurements,
    }


def benchmark(path: Path, repeats: int) -> dict[str, object]:
    if repeats < 1:
        raise ValueError("repeats must be positive")
    bars, identity, _ = _read_snapshot(path)
    frames: tuple[tuple[Timeframe, int], ...] = (("1m", 1), ("5m", 5))
    cases = []
    sample_counts = {}
    with localcontext() as context:
        context.prec = 80
        for frame, minutes in frames:
            samples = _aggregate(bars, frame, minutes)
            sample_counts[frame] = len(samples)
            series = identity.model_copy(update={"dataset": f"ohlcv:{frame}:final:close"})
            for window in (_WINDOW, len(samples)):
                # Keep the predecessor needed to distinguish an incomplete history from a gap.
                history = samples[-(window + 1) :]
                for metrics in (("mean",), _METRICS):
                    cases.append(
                        _compare_cache(history, series, frame, minutes, window, metrics, repeats)
                    )
    system = platform.system()
    return {
        "synthetic": False,
        "source_sha256": _SOURCE_HASH,
        "venue": identity.venue,
        "market": identity.market,
        "instrument": identity.instrument,
        "instruments_sampled": 1,
        "coverage_start": bars[0].open_at.isoformat(),
        "coverage_end": bars[-1].end_at.isoformat(),
        "cutoff": _CUTOFF.isoformat(),
        "available_samples_by_timeframe": sample_counts,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_model": _cpu_name(system),
        "logical_cpus": os.cpu_count(),
        "process_logical_cpus": os.process_cpu_count(),
        "process_peak_rss_bytes": _peak_rss_bytes(system),
        "rss_scope": "process lifetime, including setup and all cases",
        "concurrency": 1,
        "latency_percentile_method": "nearest rank",
        "timed_operation": "in-memory FeatureEngine.snapshot after one unmeasured call per mode",
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=_SNAPSHOT)
    parser.add_argument("--repeats", type=int, default=1000, help="timed calls per cache mode")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    print(json.dumps(benchmark(args.snapshot, args.repeats), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
