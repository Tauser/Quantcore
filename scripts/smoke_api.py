"""Probe a real loopback server over HTTP: access control, a few routes and a light load.

Runs the application with a random token on an ephemeral loopback port, checks that the
token is required, calls the main routes and sends a burst of concurrent requests, then stops
the server. It writes only measured latencies and statuses (no data, no token).
"""

import argparse
import asyncio
import json
import secrets
import socket
import statistics
import threading
import time
from collections import Counter
from pathlib import Path

import httpx

from quantcore.api import create_app
from quantcore.api.server import build_server, run_server
from quantcore.market_data.operational import resident_memory_bytes
from quantcore.settings import ApiSettings, Settings

ROUTES = (
    "/api/v1/health",
    "/api/v1/ready",
    "/api/v1/catalog",
    "/api/v1/strategies",
    "/api/v1/context/BTC",
    "/api/v1/metrics",
)


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3)


async def load(base: str, token: str, requests: int, concurrency: int) -> dict[str, object]:
    headers = {"Authorization": f"Bearer {token}"}
    results: dict[str, list[float]] = {r: [] for r in ROUTES}
    statuses: Counter[int] = Counter()
    gate = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(base_url=base, headers=headers, timeout=30) as client:
        denied = (await client.get(ROUTES[0], headers={"Authorization": "Bearer nope"})).status_code

        async def one(index: int) -> None:
            route = ROUTES[index % len(ROUTES)]
            async with gate:
                started = time.perf_counter()
                response = await client.get(route)
                results[route].append((time.perf_counter() - started) * 1000)
                statuses[response.status_code] += 1

        started = time.perf_counter()
        await asyncio.gather(*(one(i) for i in range(requests)))
        elapsed = time.perf_counter() - started
    return {
        "denied_without_token": denied,
        "requests": requests,
        "concurrency": concurrency,
        "requests_per_second": round(requests / elapsed, 1),
        "statuses": dict(statuses),
        "latency_ms": {
            route: {
                "p50": _percentile(v, 0.5),
                "p95": _percentile(v, 0.95),
                "mean": round(statistics.fmean(v), 3),
            }
            for route, v in results.items()
            if v
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--requests", type=int, default=600)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--out", type=Path, default=Path(".artifacts/phase9.2/api-load.json"))
    args = parser.parse_args()
    token = secrets.token_urlsafe(24)
    config = Settings(
        log_level="WARNING",
        api=ApiSettings.model_validate({"token": token, "rate_per_second": 1000, "burst": 10_000}),
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address, port = listener.getsockname()
        server = build_server(create_app(config))
        worker = threading.Thread(target=run_server, args=(server, [listener]), daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("the server did not start")
            report = asyncio.run(
                load(f"http://{address}:{port}", token, args.requests, args.concurrency)
            )
        finally:
            server.should_exit = True
            worker.join(timeout=10)
    report["resident_memory_bytes"] = resident_memory_bytes()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    ok = report["denied_without_token"] == 401 and set(report["statuses"]) <= {200, 503}  # type: ignore[arg-type]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
