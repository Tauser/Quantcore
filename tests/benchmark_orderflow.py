"""Benchmark causal selection and book replay on synthetic in-memory inputs."""

import argparse
import json
import platform
import tracemalloc
from collections.abc import Callable
from datetime import timedelta
from itertools import pairwise
from time import perf_counter_ns, process_time_ns

from test_orderflow_book_replay import NOW, SPOT, _record, delta, level, snapshot
from test_orderflow_trades import _obs, _trade, _window

from quantcore.market_data.book_evidence import replay_book_depth
from quantcore.market_data.order_book import LocalBook
from quantcore.quantitative.orderflow_book_changes import compare_book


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
    return _measure(size, repeats, lambda: _window(*rows))


def book_trial(size: int, repeats: int) -> dict[str, int | float]:
    seed = snapshot()
    book = LocalBook("spot", seed)
    rows = [_record(seed, 0, 0)]
    for index in range(1, size + 1):
        update = delta(10 + index, 10 + index, bids=(level("9", str(1 + index % 31)),))
        state = book.apply(update)
        if state is None:
            raise RuntimeError("synthetic book delta did not apply")
        rows.extend((_record(update, index, index), _record(state, index, index)))

    def evaluate():
        cutoff = NOW + timedelta(seconds=size)
        views = replay_book_depth(rows, instrument=SPOT, as_of=cutoff)
        return tuple(
            compare_book(
                previous, current, as_of=current.available_at, max_age=timedelta(seconds=2)
            )
            for previous, current in pairwise(views)
        )

    return _measure(size, repeats, evaluate)


def _measure(size: int, repeats: int, run: Callable[[], object]) -> dict[str, int | float]:
    run()
    latency = []
    cpu = process_time_ns()
    for _ in range(repeats):
        start = perf_counter_ns()
        run()
        latency.append(perf_counter_ns() - start)
    cpu_elapsed = process_time_ns() - cpu
    latency.sort()
    tracemalloc.start()
    run()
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
    parser.add_argument("--kind", choices=("trades", "book"), default="trades")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    task = trial if args.kind == "trades" else book_trial
    sizes = (256, 1024, 4096) if args.kind == "trades" else (64, 256, 1024)
    print(
        json.dumps(
            {
                "synthetic": True,
                "workload": args.kind,
                "platform": platform.platform(),
                "python": platform.python_version(),
                "runs": [task(size, args.repeats) for size in sizes],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
