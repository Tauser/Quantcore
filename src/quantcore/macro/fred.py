"""Read-only FRED/ALFRED client: series metadata, vintaged observations, release dates.

Public data behind a free key. The key travels only as a request parameter and is never
placed in a log line, an exception or a repr; errors name the resource and the status,
nothing else. Requests are spaced to stay far under the source limit (120 per minute) and a
429 or 5xx is retried a few times with backoff. Nothing here writes anywhere.
"""

import logging
import time
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import httpx

from quantcore.macro.contracts import (
    OPEN_END,
    FredKey,
    Observation,
    decimal_or_none,
)

BASE_URL = "https://api.stlouisfed.org/fred"
FIRST_VINTAGE = date(1776, 7, 4)  # the date FRED documents as the earliest real-time start
PAGE = 100_000


class FredError(RuntimeError):
    """A sanitized failure: the resource and the HTTP status, never the request."""

    def __init__(self, resource: str, status: int | None = None, detail: str = "") -> None:
        suffix = f" ({detail})" if detail else ""
        super().__init__(f"FRED {resource} failed with status {status}{suffix}")
        self.resource, self.status = resource, status


def _iso(value: date) -> str:
    return value.isoformat()


class FredClient:
    def __init__(
        self,
        key: FredKey,
        *,
        client: httpx.Client | None = None,
        spacing: float = 0.55,
        retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._key = key
        # httpx logs full URLs at INFO, and the key is a query parameter.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        self._client = client or httpx.Client(timeout=30.0)
        self._spacing = spacing
        self._retries = retries
        self._sleep = sleep
        self._last = 0.0
        self.requests = 0

    def close(self) -> None:
        self._client.close()

    def _get(self, resource: str, params: dict[str, Any]) -> dict[str, Any]:
        query = {**params, "api_key": self._key.reveal(), "file_type": "json"}
        for attempt in range(self._retries + 1):
            wait = self._spacing - (time.monotonic() - self._last)
            if wait > 0:
                self._sleep(wait)
            self._last = time.monotonic()
            self.requests += 1
            try:
                response = self._client.get(f"{BASE_URL}/{resource}", params=query)
            except httpx.HTTPError as exc:
                if attempt == self._retries:
                    raise FredError(resource, None, type(exc).__name__) from None
                self._sleep(0.5 * 2**attempt)
                continue
            if response.status_code in (429, 500, 502, 503, 504) and attempt < self._retries:
                self._sleep(0.5 * 2**attempt)
                continue
            if response.status_code != 200:
                raise FredError(resource, response.status_code)
            try:
                payload = response.json()
            except ValueError:
                raise FredError(resource, 200, "invalid JSON") from None
            if not isinstance(payload, dict):
                raise FredError(resource, 200, "unexpected payload")
            return payload
        raise FredError(resource)  # pragma: no cover - the loop always returns or raises

    def series_info(self, series_id: str) -> dict[str, Any]:
        payload = self._get("series", {"series_id": series_id})
        items = payload.get("seriess")
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise FredError("series", 200, "series not found or ambiguous")
        return items[0]

    def observations(
        self, series_id: str, *, since: date | None = None, vintages: bool = True
    ) -> Iterator[Observation]:
        """Every (period, vintage) of the series from ``since``; one page at a time.

        With ``vintages`` the whole real-time history is requested (ALFRED), so a revised
        value appears once per vintage. Without it only the current vintage is read.
        """

        params: dict[str, Any] = {
            "series_id": series_id,
            "realtime_start": _iso(FIRST_VINTAGE if vintages else date.today()),
            "realtime_end": _iso(OPEN_END if vintages else date.today()),
            "limit": PAGE,
            "sort_order": "asc",
        }
        if since is not None:
            params["observation_start"] = _iso(since)
        offset = 0
        while True:
            payload = self._get("series/observations", {**params, "offset": offset})
            rows = payload.get("observations")
            count = payload.get("count")
            if not isinstance(rows, list) or not isinstance(count, int):
                raise FredError("series/observations", 200, "unexpected payload")
            for row in rows:
                try:
                    yield Observation(
                        series_id=series_id,
                        period=date.fromisoformat(row["date"]),
                        value=decimal_or_none(row["value"]),
                        realtime_start=date.fromisoformat(row["realtime_start"]),
                        realtime_end=date.fromisoformat(row["realtime_end"]),
                    )
                except KeyError, ValueError, ArithmeticError:
                    raise FredError("series/observations", 200, "malformed observation") from None
            offset += len(rows)
            if not rows or offset >= count:
                return

    def release_dates(self, release_id: int, *, since: date) -> list[date]:
        """Release dates including future scheduled ones the source already lists."""

        payload = self._get(
            "release/dates",
            {
                "release_id": release_id,
                "realtime_start": _iso(since),
                "realtime_end": _iso(OPEN_END),
                "include_release_dates_with_no_data": "true",
                "sort_order": "asc",
                "limit": 10_000,
            },
        )
        rows = payload.get("release_dates")
        if not isinstance(rows, list):
            raise FredError("release/dates", 200, "unexpected payload")
        try:
            return sorted({date.fromisoformat(row["date"]) for row in rows})
        except KeyError, ValueError:
            raise FredError("release/dates", 200, "malformed date") from None
