"""Bounded retries for SQLite contention in asynchronous collectors."""

import asyncio
import sqlite3
from collections.abc import Callable

from quantcore.market_data.streaming import _storage_call


async def write_with_retry[Result, **Params](
    write: Callable[Params, Result], /, *args: Params.args, **kwargs: Params.kwargs
) -> Result:
    for delay in (0.05, 0.2, 0.8):
        try:
            return await _storage_call(write, *args, **kwargs)
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0)
            if code & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            await asyncio.sleep(delay)
    return await _storage_call(write, *args, **kwargs)
