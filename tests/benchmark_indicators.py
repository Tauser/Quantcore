"""Benchmark repeated evaluations of MACD on synthetic closed candles."""

import argparse
import json
import platform
import tracemalloc
from time import perf_counter_ns, process_time_ns

from test_indicators import SERIES, STEP, bar

from quantcore.quantitative.indicators import IndicatorWindow


def benchmark(size: int) -> dict[str, int | float]:
    rows = [bar(index, 100 + index % 97) for index in range(size)]
    engine = IndicatorWindow("macd", SERIES, STEP, max_bars=size)
    latencies = []
    cpu = process_time_ns()
    start = perf_counter_ns()
    for row in rows:
        before = perf_counter_ns()
        engine.advance(row, as_of=row.end_at)
        latencies.append(perf_counter_ns() - before)
    elapsed = perf_counter_ns() - start
    cpu_elapsed = process_time_ns() - cpu
    ordered = sorted(latencies)
    tracemalloc.start()
    engine = IndicatorWindow("macd", SERIES, STEP, max_bars=size)
    for row in rows:
        engine.advance(row, as_of=row.end_at)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "observations": size,
        "wall_seconds": elapsed / 1e9,
        "cpu_seconds": cpu_elapsed / 1e9,
        "updates_per_second": size * 1e9 / elapsed,
        "p50_us": ordered[(size * 50 - 1) // 100] / 1000,
        "p95_us": ordered[(size * 95 - 1) // 100] / 1000,
        "p99_us": ordered[(size * 99 - 1) // 100] / 1000,
        "peak_python_bytes": peak,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, action="append")
    args = parser.parse_args()
    sizes = args.size or [64, 256]
    if min(sizes) < 34:
        parser.error("the default MACD requires at least 34 closed candles")
    print(
        json.dumps(
            {
                "synthetic": True,
                "platform": platform.platform(),
                "python": platform.python_version(),
                "runs": [benchmark(size) for size in sizes],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
