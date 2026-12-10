"""Read-only access to what the machine already holds; absent stays absent.

Stores are opened read-only (``mode=ro``) and queries are bounded, so a request can neither
change a dataset nor read one whole. A dataset that is not configured or whose file does not
exist is reported unavailable with the reason; nothing is fetched or invented to fill it.
"""

import base64
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from quantcore.api.errors import ApiError, invalid, not_found, unavailable
from quantcore.settings import ApiSettings

ACCOUNT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
SERIES_PART = re.compile(r"[A-Za-z0-9_.-]{1,32}")
MAX_LIMIT = 500


def encode_cursor(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> str | None:
    if cursor is None:
        return None
    if len(cursor) > 128 or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
        raise invalid("malformed cursor")
    try:
        return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except ValueError, UnicodeDecodeError:
        raise invalid("malformed cursor") from None


def _connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)


class Sources:
    def __init__(self, settings: ApiSettings) -> None:
        root = Path(settings.data_dir)
        self.data_dir = root
        self.candles = Path(settings.candles_db) if settings.candles_db else None
        self.paper = Path(settings.paper_dir) if settings.paper_dir else None
        self.registry = Path(settings.registry) if settings.registry else None
        self.macro = root / "macro" / "macro.sqlite3"
        self.onchain = root / "onchain" / "chain.sqlite3"
        self.news = root / "news" / "news.sqlite3"

    def _need(self, path: Path | None, dataset: str) -> Path:
        if path is None:
            raise unavailable(dataset, "no store is configured")
        if not path.is_file():
            raise unavailable(dataset, "no data has been collected into the store")
        return path

    def macro_path(self) -> Path:
        return self._need(self.macro, "macro")

    def onchain_path(self) -> Path:
        return self._need(self.onchain, "onchain")

    def news_path(self) -> Path:
        return self._need(self.news, "news")

    def availability(self) -> dict[str, bool]:
        return {
            "candles": self.candles is not None and self.candles.is_file(),
            "macro": self.macro.is_file(),
            "onchain": self.onchain.is_file(),
            "news": self.news.is_file(),
            "paper": self.paper is not None and self.paper.is_dir(),
            "experiments": self.registry is not None and self.registry.is_file(),
            "trades": False,
            "book": False,
            "derivatives": False,
        }

    # ------------------------------------------------------------------ candles

    def candle_page(
        self,
        series: tuple[str, str, str, str],
        *,
        limit: int,
        cursor: str | None,
        as_of: datetime | None,
    ) -> tuple[list[dict[str, str | bool]], str | None]:
        path = self._need(self.candles, "candles")
        after = decode_cursor(cursor)
        query = (
            "SELECT open_time, observation FROM candles "
            "WHERE venue = ? AND market = ? AND symbol = ? AND timeframe = ?"
        )
        args: list[Any] = list(series)
        if after is not None:
            query += " AND open_time > ?"
            args.append(after)
        query += " ORDER BY open_time LIMIT ?"
        args.append(limit + 1)
        try:
            with closing(_connect(path)) as db:
                rows = db.execute(query, args).fetchall()
        except sqlite3.Error:
            raise unavailable("candles", "the store cannot be read") from None
        more = len(rows) > limit
        items: list[dict[str, str | bool]] = []
        last = None
        for open_time, body in rows[:limit]:
            last = open_time
            row = json.loads(body)
            if not row.get("is_final"):
                continue
            end = datetime.fromisoformat(str(row["end_time"]).replace("Z", "+00:00"))
            if as_of is not None and end > as_of:
                return items, None
            items.append(
                {
                    "open_time": str(row["key"]["open_time"]),
                    "end_time": str(row["end_time"]),
                    "open": str(row["open"]),
                    "high": str(row["high"]),
                    "low": str(row["low"]),
                    "close": str(row["close"]),
                    "volume": str(row["volume"]),
                    "is_final": True,
                }
            )
        return items, encode_cursor(last) if more and last is not None else None

    def candle_quality(self, series: tuple[str, str, str, str]) -> dict[str, object]:
        path = self._need(self.candles, "candles")
        where = "venue = ? AND market = ? AND symbol = ? AND timeframe = ?"
        try:
            with closing(_connect(path)) as db:
                count, first, last = db.execute(
                    f"SELECT COUNT(*), MIN(open_time), MAX(open_time) FROM candles WHERE {where}",
                    series,
                ).fetchone()
        except sqlite3.Error:
            raise unavailable("candles", "the store cannot be read") from None
        if not count:
            raise not_found("series")
        return {"stored": count, "first_open": first, "last_open": last, "completeness": "unknown"}

    # ------------------------------------------------------------------- paper

    def paper_accounts(self) -> list[str]:
        if self.paper is None or not self.paper.is_dir():
            raise unavailable("paper", "no account directory is configured")
        return sorted(p.stem for p in self.paper.glob("*.sqlite3") if ACCOUNT.fullmatch(p.stem))

    def _account(self, name: str) -> Path:
        if not ACCOUNT.fullmatch(name) or name not in self.paper_accounts():
            raise not_found("paper account")
        assert self.paper is not None
        return self.paper / f"{name}.sqlite3"

    def paper_status(self, name: str) -> dict[str, object]:
        path = self._account(name)
        try:
            with closing(_connect(path)) as db:
                row = db.execute("SELECT state, event_seq FROM checkpoint WHERE id = 1").fetchone()
        except sqlite3.Error:
            raise unavailable("paper", "the account cannot be read") from None
        if row is None:
            raise unavailable("paper", "the account has no checkpoint yet")
        state = json.loads(row[0])
        ledger = state["ledger"]
        return {
            "account": name,
            "simulated": True,
            "label": state["label"],
            "halted": state["halted"],
            "breaker": state["breaker"]["status"],
            "units": state["units"],
            "unobserved_bars": state.get("unobserved_bars", 0),
            "cash": ledger["cash"],
            "peak_equity": ledger["peak"],
            "positions": [p["key"] for p in ledger["positions"] if p["quantity"] != "0"],
            "ledger_entries": len(ledger["entries"]),
            "event_seq": row[1],
        }

    def paper_events(
        self, name: str, after: int, limit: int
    ) -> tuple[list[dict[str, object]], int]:
        path = self._account(name)
        try:
            with closing(_connect(path)) as db:
                rows = db.execute(
                    "SELECT seq, kind, at, payload FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                    (after, limit),
                ).fetchall()
                tip = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
        except sqlite3.Error:
            raise unavailable("paper", "the account cannot be read") from None
        events = [
            {"seq": r[0], "kind": r[1], "at": r[2], "payload": json.loads(r[3])} for r in rows
        ]
        return events, int(tip)

    def utc(self, value: datetime | None) -> datetime:
        if value is None:
            return datetime.now(UTC)
        if value.tzinfo is None:
            raise ApiError(422, "invalid_request", "timestamps need a time zone")
        if not 2000 <= value.year <= 2100:
            raise ApiError(422, "invalid_request", "timestamp outside the supported years")
        return value.astimezone(UTC)
