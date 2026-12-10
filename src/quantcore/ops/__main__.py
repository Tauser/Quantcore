"""``python -m quantcore.ops``: backup, verify, restore and retention."""

import argparse
import json
from pathlib import Path

from quantcore.ops.backup import (
    BackupError,
    create_backup,
    restore_backup,
    retention,
    verify_backup,
)
from quantcore.settings import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m quantcore.ops")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("backup")
    make.add_argument("destination", type=Path)
    check = commands.add_parser("verify")
    check.add_argument("directory", type=Path)
    back = commands.add_parser("restore")
    back.add_argument("directory", type=Path)
    back.add_argument("target", type=Path)
    back.add_argument("--force", action="store_true")
    old = commands.add_parser("retention")
    old.add_argument("destination", type=Path)
    old.add_argument("--keep", type=int, default=7)
    old.add_argument("--apply", action="store_true", help="really delete (needs approval)")
    args = parser.parse_args(argv)
    config = Settings.from_env()
    token = config.api.token.get_secret_value() if config.api.token else ""
    try:
        if args.command == "backup":
            path = create_backup(
                Path(config.api.data_dir),
                args.destination,
                registry=Path(config.api.registry) if config.api.registry else None,
                secrets=(token,),
            )
            print(json.dumps({"backup": str(path), "problems": verify_backup(path)}))
        elif args.command == "verify":
            problems = verify_backup(args.directory)
            print(json.dumps({"problems": problems}))
            return 1 if problems else 0
        elif args.command == "restore":
            done = restore_backup(args.directory, args.target, force=args.force)
            print(json.dumps({"restored": [str(p) for p in done]}))
        else:
            found = retention(args.destination, keep=args.keep, apply=args.apply)
            print(json.dumps({"applied": args.apply, "older_than_kept": [str(p) for p in found]}))
    except BackupError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
