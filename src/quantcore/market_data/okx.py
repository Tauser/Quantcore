"""Read-only adapter for OKX public Spot candles, the second venue of F3.4 (ADR 0009).

Only one dataset is qualified: Spot OHLCV candles from ``/api/v5/market/candles``
(recent) and ``/api/v5/market/history-candles`` (older). Pages arrive newest first
and are normalized into ``OHLCVCandleV3`` under venue ``okx`` with the canonical
``BASE/QUOTE`` symbol, so they share the candle store and the evidence contracts
with Binance. A candle is final only if OKX flags it complete (``confirm == "1"``)
and its window closed before the receipt; the incomplete candle is stored as
partial. The UTC clock is not qualified (``clock_qualified`` stays false): OKX
evidence is research-only, as Binance USD-M (ADR 0008).

Terms: OKX licenses Market Data for personal, non-commercial use and forbids
redistribution (OKX API Agreement, section 9.4). Collected rows stay local.
"""

import argparse
import asyncio
import json
from asyncio import sleep
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Annotated, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from quantcore.domain.ohlcv import CandleKey, OHLCVCandleV3, UTCTimestamp
from quantcore.market_data.sqlite import SQLiteCandleStore

BASE_URL = "https://www.okx.com"
CANDLES = "/api/v5/market/candles"
HISTORY_CANDLES = "/api/v5/market/history-candles"
INSTRUMENTS = "/api/v5/public/instruments"
SERVER_TIME = "/api/v5/public/time"
VENUE = "okx"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MILLISECOND = timedelta(milliseconds=1)
#: OKX bar names for the fixed UTC intervals supported here (``1H`` and above
#: would need the ``utc`` suffix and are left out on purpose).
BARS = {"1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m"}
#: Page sizes documented by OKX: 300 for recent candles, 100 for history.
PAGE_LIMIT = {CANDLES: 300, HISTORY_CANDLES: 100}
_RETRY_STATUS = {408, 429}
_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)


class OkxError(Exception):
    """Sanitized OKX failure: no body or parameters leak into messages."""


class OkxSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    timeout_seconds: Annotated[float, Field(gt=0, le=120)] = 10.0
    max_retries: Annotated[int, Field(ge=0, le=8)] = 3
    backoff_seconds: Annotated[float, Field(gt=0, le=60)] = 1.0
    #: 0.2 s between requests stays at a quarter of the documented 20 requests
    #: per 2 seconds of the history endpoint.
    spacing_seconds: Annotated[float, Field(ge=0.1, le=60)] = 0.2


@dataclass(frozen=True, slots=True)
class OkxSpotInstrument:
    inst_id: str
    base_asset: str
    quote_asset: str

    @property
    def canonical_symbol(self) -> str:
        return CandleKey.normalize_symbol(f"{self.base_asset}/{self.quote_asset}")


@dataclass(frozen=True, slots=True)
class OkxPage:
    candles: tuple[OHLCVCandleV3, ...]
    partial: int


def _ms(value: datetime) -> int:
    return (value - EPOCH) // MILLISECOND


def _stamp(raw: object) -> datetime:
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdecimal() or len(raw) > 15:
        raise OkxError("invalid OKX millisecond timestamp")
    return EPOCH + timedelta(milliseconds=int(raw))


def _data(payload: object) -> list[object]:
    if not isinstance(payload, dict) or payload.get("code") != "0":
        raise OkxError("OKX returned an error envelope")
    data = payload.get("data")
    if not isinstance(data, list):
        raise OkxError("OKX payload has no data list")
    return data


def parse_candles(
    payload: object,
    instrument: OkxSpotInstrument,
    timeframe: str,
    *,
    resource: str,
    collected_at: datetime,
) -> OkxPage:
    """Normalize one OKX candle page (any order) into ascending ``OHLCVCandleV3``."""

    if timeframe not in BARS:
        raise ValueError("unsupported OKX bar")
    step = timedelta(seconds=60 * int(timeframe[:-1]))
    rows = _data(payload)
    by_open: dict[datetime, OHLCVCandleV3] = {}
    partial = 0
    for raw in rows:
        if not isinstance(raw, list) or len(raw) != 9:
            raise OkxError("invalid OKX candle row")
        ts, op, high, low, close, volume, _vol_ccy, quote, confirm = raw
        if confirm not in ("0", "1"):
            raise OkxError("invalid OKX candle confirmation flag")
        opening = _stamp(ts)
        if (opening - EPOCH) % step:
            raise OkxError("OKX candle outside the UTC grid")
        end = opening + step
        final = confirm == "1" and end <= collected_at
        partial += not final
        try:
            candle = OHLCVCandleV3.model_validate(
                {
                    "key": {
                        "venue": VENUE,
                        "market": "spot",
                        "symbol": instrument.canonical_symbol,
                        "timeframe": timeframe,
                        "open_time": opening,
                    },
                    "end_time": end,
                    "open": op,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                    "event_at": None,
                    "available_at": collected_at,
                    "is_final": final,
                    "provenance": {
                        "source_symbol": instrument.inst_id,
                        "resource": resource,
                        "transport": "rest",
                        "collected_at": collected_at,
                    },
                }
            )
        except ValidationError:
            raise OkxError("OKX candle violates the OHLCV contract") from None
        # OKX keeps the quote volume in ``volCcyQuote``; the V3 statistics block
        # is Binance-shaped (taker volumes), so the quote volume is checked only.
        if not isinstance(quote, str):
            raise OkxError("invalid OKX quote volume")
        existing = by_open.get(opening)
        if existing is not None and existing != candle:
            raise OkxError("conflicting duplicate in OKX candle page")
        by_open[opening] = candle
    return OkxPage(tuple(by_open[key] for key in sorted(by_open)), partial)


class OkxSpotClient:
    def __init__(
        self,
        settings: OkxSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings or OkxSettings()
        self._http = httpx.AsyncClient(
            base_url=BASE_URL, timeout=self._settings.timeout_seconds, transport=transport
        )
        self._next = 0.0

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._http.aclose()

    async def _get(self, resource: str, params: dict[str, str]) -> tuple[object, datetime]:
        for attempt in range(self._settings.max_retries + 1):
            delay = self._next - monotonic()
            if delay > 0:
                await sleep(delay)
            self._next = monotonic() + self._settings.spacing_seconds
            status: int | None = None
            try:
                response = await self._http.get(resource, params=params)
            except httpx.TransportError:
                pass
            else:
                status = response.status_code
                if status == 200:
                    collected = datetime.now(UTC)
                    try:
                        payload = response.json()
                    except ValueError, RecursionError:
                        raise OkxError(f"invalid JSON from OKX {resource}") from None
                    # 50011: rate limit exceeded; retried like HTTP 429.
                    if isinstance(payload, dict) and payload.get("code") == "50011":
                        status = 429
                    else:
                        return payload, collected
            retryable = status is None or status in _RETRY_STATUS or 500 <= status < 600
            if not retryable or attempt == self._settings.max_retries:
                reason = f"HTTP {status}" if status is not None else "transport failure"
                raise OkxError(f"OKX {resource}: {reason}")
            await sleep(self._settings.backoff_seconds * 2**attempt)
        raise AssertionError("request attempts must be positive")

    async def server_time(self) -> datetime:
        payload, _ = await self._get(SERVER_TIME, {})
        rows = _data(payload)
        if len(rows) != 1 or not isinstance(rows[0], dict):
            raise OkxError("invalid OKX time payload")
        return _stamp(rows[0].get("ts"))

    async def resolve_spot(self, symbol: str) -> OkxSpotInstrument:
        """Resolve ``BASE/QUOTE`` (or ``BASE-QUOTE``) to a live OKX Spot instrument."""

        canonical = CandleKey.normalize_symbol(symbol.strip().replace("-", "/"))
        inst_id = canonical.replace("/", "-")
        payload, _ = await self._get(INSTRUMENTS, {"instType": "SPOT", "instId": inst_id})
        rows = _data(payload)
        if len(rows) != 1 or not isinstance(row := rows[0], dict):
            raise OkxError("OKX did not return exactly the requested instrument")
        base, quote, state = row.get("baseCcy"), row.get("quoteCcy"), row.get("state")
        if row.get("instId") != inst_id or state != "live":
            raise OkxError("requested OKX instrument is not a live Spot instrument")
        if not isinstance(base, str) or not isinstance(quote, str):
            raise OkxError("invalid OKX instrument currencies")
        instrument = OkxSpotInstrument(inst_id, base, quote)
        if instrument.canonical_symbol != canonical:
            raise OkxError("OKX instrument currencies differ from the requested symbol")
        return instrument

    async def candle_page(
        self,
        instrument: OkxSpotInstrument,
        timeframe: str,
        *,
        before_open: datetime,
        history: bool,
    ) -> OkxPage:
        """Candles opening strictly before ``before_open``, newest first on the wire."""

        resource = HISTORY_CANDLES if history else CANDLES
        payload, collected = await self._get(
            resource,
            {
                "instId": instrument.inst_id,
                "bar": BARS[timeframe],
                "after": str(_ms(before_open)),
                "limit": str(PAGE_LIMIT[resource]),
            },
        )
        return parse_candles(
            payload, instrument, timeframe, resource=resource, collected_at=collected
        )


@dataclass(frozen=True)
class OkxCollection:
    symbol: str
    timeframe: str
    exchange_time: datetime
    pages: int
    candles: int
    partial: int
    inserted: int
    updated: int
    unchanged: int
    missing_opens: int


async def walk_back(
    client: OkxSpotClient,
    instrument: OkxSpotInstrument,
    timeframe: str,
    start: datetime,
    end: datetime,
) -> AsyncIterator[OkxPage]:
    """Pages covering opens in ``[start, end)``, newest first; recent then history."""

    cursor = end
    history = False
    while cursor > start:
        page = await client.candle_page(instrument, timeframe, before_open=cursor, history=history)
        kept = tuple(row for row in page.candles if start <= row.key.open_time < cursor)
        if not page.candles:
            if history:
                return
            history = True
            continue
        yield OkxPage(kept, sum(not row.is_final for row in kept))
        oldest = page.candles[0].key.open_time
        if oldest >= cursor:
            raise OkxError("OKX pagination did not move back in time")
        cursor = oldest
        history = True


async def collect(
    client: OkxSpotClient,
    store: SQLiteCandleStore,
    symbol: str,
    timeframe: str,
    start: datetime,
    end: datetime,
) -> OkxCollection:
    start, end = _TIMESTAMP.validate_python(start), _TIMESTAMP.validate_python(end)
    if timeframe not in BARS or end <= start:
        raise ValueError("expected a supported bar and a nonempty UTC range")
    instrument = await client.resolve_spot(symbol)
    exchange_time = await client.server_time()
    end = min(end, exchange_time + timedelta(minutes=1))
    pages = candles = partial = inserted = updated = unchanged = 0
    opens: set[datetime] = set()
    async for page in walk_back(client, instrument, timeframe, start, end):
        outcome = await asyncio.to_thread(store.write_page, page.candles)
        pages += 1
        candles += len(page.candles)
        partial += page.partial
        inserted += outcome.inserted
        updated += outcome.updated
        unchanged += outcome.unchanged
        opens.update(row.key.open_time for row in page.candles if row.is_final)
    step = timedelta(minutes=int(timeframe[:-1]))
    first = start + (EPOCH - start) % step
    expected = 0
    moment = first
    while moment + step <= min(end, exchange_time):
        expected += 1
        moment += step
    return OkxCollection(
        instrument.canonical_symbol,
        timeframe,
        exchange_time,
        pages,
        candles,
        partial,
        inserted,
        updated,
        unchanged,
        max(expected - len(opens), 0),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect OKX Spot candles (research only)")
    parser.add_argument("symbol", help="BASE/QUOTE, for example BTC/USDT")
    parser.add_argument("timeframe", choices=sorted(BARS))
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    start = _TIMESTAMP.validate_python(args.start)
    end = _TIMESTAMP.validate_python(args.end)

    async def run() -> OkxCollection:
        store = await asyncio.to_thread(SQLiteCandleStore, args.database)
        async with OkxSpotClient() as client:
            return await collect(client, store, args.symbol, args.timeframe, start, end)

    try:
        report = asyncio.run(run())
    except OkxError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(asdict(report), default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
