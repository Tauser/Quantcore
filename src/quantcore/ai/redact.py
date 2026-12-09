"""Redaction of secrets before text leaves the process or reaches a log (best effort)."""

import re

_PATTERNS = (
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|xox[abprs]|AKIA|ASIA)[-_]?[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*)?"),
    re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@\S+", re.IGNORECASE),
    re.compile(r"\b[0-9a-f]{32,64}\b"),
    re.compile(r"(authorization:\s*)\S+(?:\s+\S+)?", re.IGNORECASE),
    re.compile(
        r"\b(api[ _-]?key|token|secret|password|passwd|bearer)\b\s*[:=]?\s*\S{4,}",
        re.IGNORECASE,
    ),
)
REDACTED = "[REDACTED]"


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.re.groups == 1 else "") + REDACTED, text)
    return text
