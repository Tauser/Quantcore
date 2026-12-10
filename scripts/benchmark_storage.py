"""09.3: DELETE/EXTRA against WAL/FULL on this machine, with crash and full-disk checks.

Measurement only, on temporary files: it does not enable WAL anywhere (the running SQLite
release decides that, ADR 0004). Each mode writes the same number of small transactions with a
concurrent reader, then a writer is killed mid-transaction, and a database is given a hard page
limit to simulate a full disk; both must leave every committed row and ``integrity_check`` ok.
"""

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

from quantcore.storage import journal_settings, wal_safe

MODES = {"delete_extra": ("delete", "EXTRA"), "wal_full": ("wal", "FULL")}
PAYLOAD = "x" * 200


def _open(path: Path, mode: str, sync: str) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=30)
    db.execute(f"PRAGMA journal_mode={mode}")
    db.execute(f"PRAGMA synchronous={sync}")
    db.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, body TEXT)")
    db.commit()
    return db


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3)


def write_load(path: Path, mode: str, sync: str, count: int) -> dict[str, object]:
    db = _open(path, mode, sync)
    stop = threading.Event()
    reads = [0]
    errors = [0]

    def reader() -> None:
        with closing(sqlite3.connect(path, timeout=30)) as other:
            while not stop.is_set():
                try:
                    other.execute("SELECT COUNT(*) FROM t").fetchone()
                    reads[0] += 1
                except sqlite3.OperationalError:
                    errors[0] += 1

    thread = threading.Thread(target=reader)
    thread.start()
    latencies = []
    started = time.perf_counter()
    for _ in range(count):
        begun = time.perf_counter()
        with db:
            db.execute("INSERT INTO t (body) VALUES (?)", (PAYLOAD,))
        latencies.append((time.perf_counter() - begun) * 1000)
    elapsed = time.perf_counter() - started
    stop.set()
    thread.join()
    db.close()
    return {
        "commits": count,
        "commits_per_second": round(count / elapsed, 1),
        "commit_ms": {"p50": _percentile(latencies, 0.5), "p95": _percentile(latencies, 0.95)},
        "reader_queries": reads[0],
        "reader_errors": errors[0],
        "bytes": path.stat().st_size,
    }


def crash(path: Path, mode: str, sync: str) -> dict[str, object]:
    _open(path, mode, sync).close()
    script = (
        "import os, sqlite3\n"
        f"db = sqlite3.connect({str(path)!r}, isolation_level=None)\n"
        f"db.execute('PRAGMA journal_mode={mode}')\n"
        f"db.execute('PRAGMA synchronous={sync}')\n"
        "db.execute('BEGIN'); db.execute(\"INSERT INTO t (body) VALUES ('kept')\")\n"
        "db.execute('COMMIT')\n"
        "db.execute('BEGIN'); db.execute(\"INSERT INTO t (body) VALUES ('lost')\")\n"
        "os._exit(9)\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60)
    with closing(sqlite3.connect(path)) as db:
        rows = [r[0] for r in db.execute("SELECT body FROM t")]
        check = db.execute("PRAGMA integrity_check").fetchone()[0]
    return {
        "killed": done.returncode == 9,
        "committed_kept": rows == ["kept"],
        "integrity": check,
    }


def disk_full(path: Path, mode: str, sync: str) -> dict[str, object]:
    db = _open(path, mode, sync)
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    db.execute(f"PRAGMA max_page_count={pages + 5}")
    committed = 0
    refused = ""
    try:
        for _ in range(10_000):
            with db:
                db.execute("INSERT INTO t (body) VALUES (?)", (PAYLOAD,))
            committed += 1
    except sqlite3.OperationalError as exc:
        refused = str(exc)
    count = db.execute("SELECT COUNT(*) FROM t").fetchone()[0]
    check = db.execute("PRAGMA integrity_check").fetchone()[0]
    db.close()
    return {"refused": refused, "committed_kept": count == committed, "integrity": check}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--commits", type=int, default=2000)
    parser.add_argument("--out", type=Path, default=Path(".artifacts/phase9.3/storage.json"))
    args = parser.parse_args()
    report: dict[str, object] = {
        "sqlite": sqlite3.sqlite_version,
        "wal_safe_here": wal_safe(),
        "in_use": "/".join(journal_settings()),
        "modes": {},
    }
    results: dict[str, object] = {}
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        for name, (mode, sync) in MODES.items():
            results[name] = {
                "load": write_load(root / f"{name}.db", mode, sync, args.commits),
                "crash": crash(root / f"{name}-crash.db", mode, sync),
                "disk_full": disk_full(root / f"{name}-full.db", mode, sync),
            }
    report["modes"] = results
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
