"""Benchmark causal selection and observed flow on synthetic, in-memory trades."""

import argparse
import json
import platform
import tracemalloc
from time import perf_counter_ns, process_time_ns

from test_orderflow_trades import _obs, _trade, _window


def trial(size: int, repeats: int) -> dict[str, int | float]:
    rows = tuple(
        _obs(
            _trade(
                index,
                price=str(100 + index % 31),
                quantity=str(1 + index % 11),
                maker=index % 2 == 0,
            )
        )
        for index in range(size)
    )
    _window(*rows)
    latency = []
    cpu = process_time_ns()
    for _ in range(repeats):
        start = perf_counter_ns()
        _window(*rows)
        latency.append(perf_counter_ns() - start)
    cpu_elapsed = process_time_ns() - cpu
    latency.sort()
    tracemalloc.start()
    _window(*rows)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "records": size,
        "repeats": repeats,
        "records_per_second": 1e9 * size * repeats / sum(latency),
        "p50_ms": latency[(repeats * 50 - 1) // 100] / 1e6,
        "p95_ms": latency[(repeats * 95 - 1) // 100] / 1e6,
        "p99_ms": latency[(repeats * 99 - 1) // 100] / 1e6,
        "cpu_seconds": cpu_elapsed / 1e9,
        "peak_python_bytes": peak,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    print(
        json.dumps(
            {
                "synthetic": True,
                "platform": platform.platform(),
                "python": platform.python_version(),
                "runs": [trial(size, args.repeats) for size in (256, 1024, 4096)],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
