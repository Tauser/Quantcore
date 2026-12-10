"""Server-sent events of a paper account, read from its durable journal.

The sequence is the journal's own, so a client that reconnects with ``Last-Event-ID`` (or
``?cursor=``) gets exactly what it missed: there is no ring buffer that can overflow and
nothing is dropped silently. The first message is a snapshot of the account. If the journal
is now shorter than the cursor (the store was replaced) a ``reset`` says so. Streams are
pull based (a slow client slows its own reads), bounded in number, and end when the client
goes away.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Header, Query, Request
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from quantcore.api.errors import ApiError, invalid
from quantcore.api.metrics import Metrics
from quantcore.api.sources import Sources

BATCH = 200
MAX_CURSOR = 2**62


def frame(event: str, data: object, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


class _SlotResponse(StreamingResponse):
    """Holds one stream slot for as long as the response runs, however it ends.

    The slot is taken here, not by the handler: a client that disconnects before the first
    message never starts the generator, so a ``finally`` inside it would not run.
    """

    def __init__(self, metrics: Metrics, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self._metrics.streams += 1
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._metrics.streams -= 1


def build_stream_router(
    sources: Sources, metrics: Metrics, max_streams: int, poll_seconds: float = 1.0
) -> APIRouter:
    router = APIRouter()

    @router.get("/events/paper/{account}")
    async def paper_stream(
        request: Request,
        account: str,
        cursor: int = Query(default=0, ge=0, le=MAX_CURSOR),
        follow: bool = True,
        last_event_id: str | None = Header(default=None),
    ) -> StreamingResponse:
        start = cursor
        if last_event_id is not None:
            if not last_event_id.isdecimal() or len(last_event_id) > 18:
                raise invalid("Last-Event-ID is a sequence number")
            start = int(last_event_id)
        status = await asyncio.to_thread(sources.paper_status, account)
        if metrics.streams >= max_streams:
            raise ApiError(429, "too_many_streams", "too many open event streams")

        async def generate() -> AsyncIterator[str]:
            position = start
            idle = 0.0
            yield frame("snapshot", status)
            while not await request.is_disconnected():
                events, tip = await asyncio.to_thread(
                    sources.paper_events, account, position, BATCH
                )
                if tip < position:
                    yield frame("reset", {"previous_cursor": position, "tip": tip})
                    position = 0
                    continue
                for event in events:
                    position = int(str(event["seq"]))
                    yield frame(str(event["kind"]), event, position)
                if events:
                    idle = 0.0
                    continue
                if not follow:
                    return
                await asyncio.sleep(poll_seconds)
                idle += poll_seconds
                if idle >= 10:
                    idle = 0.0
                    yield ": heartbeat\n\n"

        return _SlotResponse(
            metrics,
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    return router
