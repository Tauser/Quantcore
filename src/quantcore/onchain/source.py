"""Read-only mempool.space client (public, no key): blocks, difficulty, fees, mempool.

mempool.space is an *explorer's* view of one node set, not the network: its mempool is not
global, and its block list reflects its own tip. The client spaces requests, retries
transient failures and reports failures without the request. Nothing here writes anywhere.
"""

import time
from collections.abc import Callable
from typing import Any

import httpx

from quantcore.onchain.contracts import BlockHeader, utc

BASE_URL = "https://mempool.space"
SOURCE = "mempool.space"


class SourceError(RuntimeError):
    def __init__(self, resource: str, status: int | None = None, detail: str = "") -> None:
        super().__init__(f"{SOURCE} {resource} failed ({status}{': ' + detail if detail else ''})")
        self.resource, self.status = resource, status


def parse_block(raw: dict[str, Any]) -> BlockHeader:
    try:
        extras = raw.get("extras") or {}
        return BlockHeader(
            height=int(raw["height"]),
            block_hash=str(raw["id"]),
            previous_hash=raw.get("previousblockhash"),
            header_time=utc(int(raw["timestamp"])),
            median_time=utc(int(raw["mediantime"])) if "mediantime" in raw else None,
            difficulty=float(raw["difficulty"]),
            tx_count=int(raw["tx_count"]) if "tx_count" in raw else None,
            reward_sats=int(extras["reward"]) if "reward" in extras else None,
        )
    except KeyError, TypeError, ValueError:
        raise SourceError("block", 200, "malformed block") from None


class MempoolSpaceClient:
    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        spacing: float = 0.5,
        retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client or httpx.Client(timeout=20.0, base_url=BASE_URL)
        self._spacing, self._retries, self._sleep = spacing, retries, sleep
        self._last = 0.0
        self.requests = 0

    def close(self) -> None:
        self._client.close()

    def _get(self, path: str, *, text: bool = False) -> Any:
        for attempt in range(self._retries + 1):
            wait = self._spacing - (time.monotonic() - self._last)
            if wait > 0:
                self._sleep(wait)
            self._last = time.monotonic()
            self.requests += 1
            try:
                response = self._client.get(path)
            except httpx.HTTPError as exc:
                if attempt == self._retries:
                    raise SourceError(path, None, type(exc).__name__) from None
                self._sleep(0.5 * 2**attempt)
                continue
            if response.status_code in (429, 500, 502, 503, 504) and attempt < self._retries:
                self._sleep(0.5 * 2**attempt)
                continue
            if response.status_code != 200:
                raise SourceError(path, response.status_code)
            if text:
                return response.text.strip()
            try:
                return response.json()
            except ValueError:
                raise SourceError(path, 200, "invalid JSON") from None
        raise SourceError(path)  # pragma: no cover

    def tip_height(self) -> int:
        try:
            return int(self._get("/api/blocks/tip/height", text=True))
        except ValueError:
            raise SourceError("tip/height", 200, "not an integer") from None

    def blocks(self, height: int | None = None) -> list[BlockHeader]:
        """Up to 15 blocks, newest first, ending at ``height`` (default: the tip)."""

        data = self._get("/api/v1/blocks" + ("" if height is None else f"/{height}"))
        if not isinstance(data, list):
            raise SourceError("blocks", 200, "unexpected payload")
        return [parse_block(item) for item in data]

    def difficulty_adjustment(self) -> dict[str, Any]:
        data = self._get("/api/v1/difficulty-adjustment")
        if not isinstance(data, dict):
            raise SourceError("difficulty-adjustment", 200, "unexpected payload")
        return data

    def fees(self) -> dict[str, Any]:
        data = self._get("/api/v1/fees/recommended")
        if not isinstance(data, dict):
            raise SourceError("fees", 200, "unexpected payload")
        return data

    def mempool(self) -> dict[str, Any]:
        data = self._get("/api/mempool")
        if not isinstance(data, dict):
            raise SourceError("mempool", 200, "unexpected payload")
        return data

    def block_hash_at(self, height: int) -> str:
        value = str(self._get(f"/api/block-height/{height}", text=True))
        if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise SourceError("block-height", 200, "not a block hash")
        return value
