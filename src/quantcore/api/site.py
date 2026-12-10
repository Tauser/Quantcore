"""The compiled panel: a fixed set of static files read once at start (ADR 0012).

Only these exact paths are served without a token, because a browser cannot send one when it
opens a page. They hold no data. The table is built from the build folder, never from the
request, so no request can name another file.
"""

import re
from pathlib import Path

_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
}
_ASSET = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.(?:js|css|svg)")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def load_site(directory: str | None) -> dict[str, tuple[bytes, str]]:
    """Request path to body and content type; empty when the panel was not built."""

    if directory is None:
        return {}
    root = Path(directory)
    index = root / "index.html"
    if not index.is_file():
        return {}
    site = {"/": (index.read_bytes(), _TYPES[".html"])}
    assets = root / "assets"
    if assets.is_dir():
        for path in assets.iterdir():
            if path.is_file() and _ASSET.fullmatch(path.name):
                site[f"/assets/{path.name}"] = (path.read_bytes(), _TYPES[path.suffix])
    return site
