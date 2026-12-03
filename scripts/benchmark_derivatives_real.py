"""Benchmark the bounded, locally frozen USD-M smoke dataset; no network access."""

import argparse
import json
import platform
import tracemalloc
from pathlib import Path
from time import perf_counter_ns, process_time_ns

from smoke_derivatives import run


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    run(args.db)
    timings = []
    cpu = process_time_ns()
    for _ in range(10):
        start = perf_counter_ns()
        result = run(args.db)
        timings.append(perf_counter_ns() - start)
    cpu = process_time_ns() - cpu
    timings.sort()
    tracemalloc.start()
    run(args.db)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(
        json.dumps(
            {
                "synthetic": False,
                "platform": platform.platform(),
                "python": platform.python_version(),
                "repeats": len(timings),
                "smokes_per_second": len(timings) * 1e9 / sum(timings),
                "p50_ms": timings[4] / 1e6,
                "p95_ms": timings[9] / 1e6,
                "p99_ms": timings[9] / 1e6,
                "cpu_seconds": cpu / 1e9,
                "peak_python_bytes": peak,
                "last_result": result,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
