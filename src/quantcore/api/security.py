"""Loopback-only access with a bearer token, rate limit and safe request ids.

The API is for this machine. A request is served only if the peer and the ``Host`` header
are loopback (the second stops a browser page from reaching it through DNS rebinding) and it
carries ``Authorization: Bearer <token>`` equal to the configured one. Without a configured
token nothing is served: the safe failure is closed. No CORS headers are ever sent.
"""

import hmac
import re
import time
import uuid
from collections.abc import Callable

from quantcore.api.errors import ApiError

LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MIN_TOKEN_LENGTH = 16
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def host_name(header: str) -> str:
    """The host part of a ``Host`` header, without port or IPv6 brackets."""

    value = header.strip()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def check_loopback(peer: str | None, host: str) -> None:
    if peer not in LOOPBACK_PEERS or host_name(host) not in LOOPBACK_HOSTS:
        raise ApiError(403, "forbidden", "this API serves loopback clients only")


def check_token(authorization: str | None, token: str | None) -> None:
    if token is None or len(token) < MIN_TOKEN_LENGTH:
        raise ApiError(503, "auth_not_configured", "no usable API token is configured")
    scheme, _, value = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(value.encode(), token.encode()):
        raise ApiError(401, "unauthorized", "a valid bearer token is required")


def request_id(header: str | None) -> str:
    """Keep the caller's id only when it is plain; otherwise make one."""

    if header and _REQUEST_ID.fullmatch(header):
        return header
    return uuid.uuid4().hex


class TokenBucket:
    """Process-wide rate limit: ``rate`` per second with bursts up to ``burst``."""

    def __init__(self, rate: float, burst: int, clock: Callable[[], float] = time.monotonic):
        self.rate, self.burst, self._clock = rate, burst, clock
        self._tokens = float(burst)
        self._last = clock()

    def take(self) -> bool:
        now = self._clock()
        self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
        self._last = now
        if self._tokens < 1:
            return False
        self._tokens -= 1
        return True
