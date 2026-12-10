"""Process metrics of the API, measured, never promised."""

import shutil
import time
from collections import Counter, deque
from pathlib import Path

from quantcore.market_data.operational import resident_memory_bytes

_SAMPLES = 2048


class Metrics:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.requests: Counter[str] = Counter()
        self.latencies_ms: deque[float] = deque(maxlen=_SAMPLES)
        self.streams = 0
        self.rejected: Counter[str] = Counter()

    def record(self, route: str, status: int, ms: float) -> None:
        self.requests[f"{route}|{status}"] += 1
        self.latencies_ms.append(ms)

    def snapshot(self, data_dir: Path) -> dict[str, object]:
        ordered = sorted(self.latencies_ms)

        def percentile(q: float) -> float | None:
            if not ordered:
                return None
            return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3)

        usage = shutil.disk_usage(data_dir if data_dir.exists() else Path.cwd())
        return {
            "uptime_seconds": round(time.monotonic() - self.started, 1),
            "requests_by_route_status": dict(sorted(self.requests.items())),
            "rejected": dict(self.rejected),
            "latency_ms": {
                "p50": percentile(0.5),
                "p95": percentile(0.95),
                "samples": len(ordered),
            },
            "open_streams": self.streams,
            "cpu_seconds": round(time.process_time(), 2),
            "resident_memory_bytes": resident_memory_bytes(),
            "disk_free_bytes": usage.free,
            "disk_total_bytes": usage.total,
        }
