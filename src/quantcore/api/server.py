"""Run the app with uvicorn on an event loop that survives hostile local clients.

On Windows the default Proactor loop stops accepting for good when a client resets a
connection before it is accepted (``WinError 64``): any local process could silence the API.
The selector loop does not, so the server always runs on it.
"""

import asyncio
import socket
import sys

import uvicorn
from starlette.types import ASGIApp

LOOP_FACTORY = asyncio.SelectorEventLoop if sys.platform == "win32" else None


def build_server(app: ASGIApp, host: str = "127.0.0.1", port: int = 8000) -> uvicorn.Server:
    return uvicorn.Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            access_log=False,
            log_level="warning",
            proxy_headers=False,  # the peer is the socket's, never a header
        )
    )


def run_server(server: uvicorn.Server, sockets: list[socket.socket] | None = None) -> None:
    asyncio.run(server.serve(sockets=sockets), loop_factory=LOOP_FACTORY)
