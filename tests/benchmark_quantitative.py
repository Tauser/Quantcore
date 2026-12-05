"""Measure rolling means on explicitly synthetic minute samples."""

import argparse
import json
import platform
import tracemalloc
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import perf_counter_ns, process_time_ns

from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.rolling import RollingWindow

STEP = timedelta(minutes=1)
SERIES = SeriesId(
    venue="synthetic",
    market="synthetic",
    instrument="SYN",
    source="benchmark",
    dataset="rolling_mean",
    version="1",
    unit="1",
)


def trial(size: int, events: int) -> dict[str, int | float]:
    params = MetricParameters(window_size=size, min_samples=size, step=STEP)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    samples = [
        Sample(
            end_at=start + index * STEP,
            available_at=start + index * STEP,
            value=Decimal(index % 251),
            reference=f"synthetic:{index}",
        )
        for index in range(events)
    ]
    window = RollingWindow("mean", (SERIES,), params)
    timings: list[int] = []
    cpu_start = process_time_ns()
    wall_start = perf_counter_ns()
    for sample in samples:
        then = perf_counter_ns()
        window.advance(sample, as_of=sample.available_at)
        timings.append(perf_counter_ns() - then)
    wall_ns = perf_counter_ns() - wall_start
    cpu_ns = process_time_ns() - cpu_start
    timings.sort()

    # Allocation tracking is separate so it does not perturb the latency run.
    tracemalloc.start()
    tracked_window = RollingWindow("mean", (SERIES,), params)
    for sample in samples:
        tracked_window.advance(sample, as_of=sample.available_at)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "window": size,
        "events": events,
        "wall_seconds": wall_ns / 1e9,
        "cpu_seconds": cpu_ns / 1e9,
        "events_per_second": events * 1e9 / wall_ns,
        "p50_us": timings[(events * 50 - 1) // 100] / 1000,
        "p95_us": timings[(events * 95 - 1) // 100] / 1000,
        "p99_us": timings[(events * 99 - 1) // 100] / 1000,
        "peak_traced_bytes": peak,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=1000)
    parser.add_argument("--window", type=int, action="append")
    args = parser.parse_args()
    sizes = args.window or [16, 64, 256]
    if any(not 1 <= size <= args.events for size in sizes):
        parser.error("each window must be positive and no larger than the number of events")
    print(
        json.dumps(
            {
                "data": "synthetic",
                "python": platform.python_version(),
                "system": platform.platform(),
                "processor": platform.processor(),
                "runs": [trial(size, args.events) for size in sizes],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
