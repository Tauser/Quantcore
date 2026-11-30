"""Probe a real ephemeral loopback HTTP server, then stop it."""

import json
import socket
import threading
import time
from urllib.error import URLError
from urllib.request import urlopen

import uvicorn

from quantcore.api import create_app


def main() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address, port = listener.getsockname()
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level="warning", access_log=False))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    with urlopen(f"http://{address}:{port}/api/v1/health", timeout=1) as response:
                        health = json.load(response)
                        if response.status != 200 or health != {"status": "ok"}:
                            raise RuntimeError("Unexpected health response")
                        break
                except URLError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            with urlopen(f"http://{address}:{port}/api/v1/openapi.json", timeout=2) as response:
                schema = json.load(response)
                if response.status != 200 or "/api/v1/health" not in schema["paths"]:
                    raise RuntimeError("Missing health contract in OpenAPI")
            print("Loopback HTTP smoke passed: health=200, OpenAPI=200")
        finally:
            server.should_exit = True
            worker.join(timeout=5)
            if worker.is_alive():
                raise RuntimeError("Smoke server failed to stop")


if __name__ == "__main__":
    main()
