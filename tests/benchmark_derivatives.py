"""Benchmark synthetic open-interest metrics with preconstructed observations."""

import json
import platform
import tracemalloc
from decimal import Decimal
from time import perf_counter_ns, process_time_ns

from test_derivatives_oi import START, row

from quantcore.quantitative.derivatives_oi import open_interest_metrics


def trial(size: int, repeats: int = 10) -> dict[str, object]:
    from datetime import timedelta

    rows = tuple(row(str(index % 200 + 1), index, index) for index in range(size))
    cutoff = START + timedelta(seconds=size)

    def run():
        return open_interest_metrics(rows, as_of=cutoff, percentile=Decimal(50))

    run()
    elapsed = []
    cpu = process_time_ns()
    for _ in range(repeats):
        start = perf_counter_ns()
        run()
        elapsed.append(perf_counter_ns() - start)
    cpu_ns = process_time_ns() - cpu
    elapsed.sort()
    tracemalloc.start()
    run()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "observations": size,
        "repeats": repeats,
        "observations_per_second": size * repeats * 1e9 / sum(elapsed),
        "p50_ms": elapsed[(repeats * 50 - 1) // 100] / 1e6,
        "p95_ms": elapsed[(repeats * 95 - 1) // 100] / 1e6,
        "p99_ms": elapsed[(repeats * 99 - 1) // 100] / 1e6,
        "cpu_seconds": cpu_ns / 1e9,
        "peak_python_bytes": peak,
    }


def main() -> None:
    print(
        json.dumps(
            {
                "synthetic": True,
                "platform": platform.platform(),
                "python": platform.python_version(),
                "runs": [trial(size) for size in (128, 512, 2048)],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
