"""Fail-closed health of the incoming data (F7.1).

The guard answers one question: may a *new* decision be taken now? Anything it cannot
affirm is a reason to say no: a feed never reported connected, a series that has not
produced a bar, a bar older than the stale limit, a book flagged invalid. Blocked
decisions are journaled with their reasons; the account itself (open orders, stops,
funding, reconciliation) keeps running, so a position is never left without its exits
because the data went bad.
"""

from collections.abc import Callable, Sequence
from datetime import datetime

from quantcore.paper.config import GuardPolicy


class DataGuard:
    def __init__(self, policy: GuardPolicy, keys: Sequence[str], now: Callable[[], datetime]):
        self.policy = policy
        self.keys = tuple(keys)
        self._now = now
        self.connected = False
        self.connection_note = "feed has not reported a connection"
        self._last: dict[str, datetime] = {}
        self._book: dict[str, str] = {}

    def set_connected(self, connected: bool, note: str = "") -> None:
        self.connected = connected
        self.connection_note = note or ("connected" if connected else "disconnected")

    def note_bar(self, key: str, available_at: datetime) -> None:
        previous = self._last.get(key)
        if previous is None or available_at > previous:
            self._last[key] = available_at

    def set_book(self, key: str, valid: bool, reason: str = "") -> None:
        if valid:
            self._book.pop(key, None)
        else:
            self._book[key] = reason or "invalid"

    def last_seen(self, key: str) -> datetime | None:
        return self._last.get(key)

    def reasons(self) -> tuple[str, ...]:
        """Reasons new decisions are blocked now; empty only when everything is affirmed."""

        found: list[str] = []
        if not self.connected:
            found.append(f"disconnected:{self.connection_note}")
        now = self._now()
        for key in self.keys:
            last = self._last.get(key)
            if last is None:
                found.append(f"no_data:{key}")
            elif now - last > self.policy.stale_after:
                found.append(f"stale:{key}")
            if key in self._book:
                found.append(f"book_invalid:{key}:{self._book[key]}")
        return tuple(found)

    def snapshot(self) -> dict[str, object]:
        return {
            "connected": self.connected,
            "note": self.connection_note,
            "last_bar": {k: v.isoformat() for k, v in sorted(self._last.items())},
            "book_invalid": dict(sorted(self._book.items())),
            "blocked_by": list(self.reasons()),
        }
