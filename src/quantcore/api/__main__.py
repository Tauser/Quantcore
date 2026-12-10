"""``python -m quantcore.api``: serve the API on loopback only, with a token configured."""

import argparse

from quantcore.api import create_app
from quantcore.api.security import LOOPBACK_HOSTS, MIN_TOKEN_LENGTH
from quantcore.api.server import build_server, run_server
from quantcore.settings import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m quantcore.api")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    if args.host not in LOOPBACK_HOSTS:
        parser.error("only loopback hosts are allowed")
    settings = Settings.from_env()
    token = settings.api.token
    if token is None or len(token.get_secret_value()) < MIN_TOKEN_LENGTH:
        parser.error(f"set QUANTCORE_API_TOKEN with at least {MIN_TOKEN_LENGTH} characters")
    run_server(build_server(create_app(settings), args.host, args.port))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
