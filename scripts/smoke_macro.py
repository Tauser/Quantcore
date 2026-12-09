"""08.1 smoke: qualify every macro dataset against FRED/ALFRED and read it point in time.

Online and explicit. Reads public FRED series with the key of the environment variable
``QUANTCORE_FRED_API_KEY`` (or a git-ignored ``.env``) and never prints or stores it. The
series are kept in a local SQLite file (``data/macro``, git-ignored): small public data the
Product Owner allowed to keep. Nothing here is a trading input or a result: it reports what
each dataset is, how many vintages it has, what a point-in-time read returns and what stays
unavailable.
"""

import argparse
import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from quantcore.macro.catalog import BY_ID, DATASETS
from quantcore.macro.contracts import FredKey
from quantcore.macro.fred import FredClient
from quantcore.macro.pit import as_of, association, changes, initial_releases, release_events
from quantcore.macro.qualify import qualify
from quantcore.macro.store import MacroStore


def _key() -> FredKey:
    value = os.environ.get("QUANTCORE_FRED_API_KEY")
    env = Path(".env")
    if not value and env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            text = line.removeprefix("export ").strip()
            if text.startswith("QUANTCORE_FRED_API_KEY="):
                value = text.split("=", 1)[1].strip().strip("\"'")
    if not value:
        raise SystemExit("QUANTCORE_FRED_API_KEY is not set")
    return FredKey(value)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--since", type=date.fromisoformat, default=date(2016, 1, 1))
    parser.add_argument("--store", type=Path, default=Path("data/macro/macro.sqlite3"))
    parser.add_argument("--out", type=Path, default=Path(".artifacts/phase8.1/smoke-macro.json"))
    args = parser.parse_args()
    now = datetime.now(UTC)
    client = FredClient(_key())
    store = MacroStore(args.store)
    report: dict[str, object] = {"checked_at": now.isoformat(), "since": args.since.isoformat()}
    qualifications = {}
    for spec in DATASETS:
        result = qualify(client, spec, now, args.since, store)
        qualifications[spec.dataset_id] = json.loads(result.model_dump_json())
        print(
            f"{spec.dataset_id}: {result.status} "
            f"({result.observations} obs, {result.vintages} vintages)"
        )
    report["qualification"] = qualifications

    calendars = {}
    for release_id in sorted({s.release_id for s in DATASETS if s.release_id is not None}):
        days = client.release_dates(release_id, since=date(2024, 1, 1))
        store.add_release_dates(release_id, days, now)
        events = release_events(store, release_id, now)
        calendars[str(release_id)] = {
            "dates": len(days),
            "occurred": sum(e.state == "occurred" for e in events),
            "scheduled": sum(e.state == "scheduled" for e in events),
            "retrospective": sum(e.knowledge == "retrospective" for e in events),
            "next": next((e.day.isoformat() for e in events if e.state == "scheduled"), None),
        }
    report["release_calendar"] = calendars

    pit: dict[str, object] = {}
    for dataset in ("payroll-total-nonfarm", "unemployment-rate", "cpi-all-items"):
        rows = store.vintages(BY_ID[dataset].series_id)
        if not rows:
            continue
        cutoff = now - timedelta(days=180)
        first = initial_releases(rows)
        then = as_of(rows, cutoff)
        revised = sum(
            1 for a, b in zip(first, as_of(rows, now), strict=False) if a.value != b.value
        )
        pit[dataset] = {
            "periods": len(first),
            "periods_revised_since_first_release": revised,
            "as_of_cutoff": cutoff.isoformat(),
            "periods_known_then": len(then),
            "last_known_then": then[-1].period.isoformat() if then else None,
            "reproducible": [r.value for r in then] == [r.value for r in as_of(rows, cutoff)],
            "consensus": "unavailable: no demonstrably prior consensus source (never filled in)",
        }
    report["point_in_time"] = pit

    context: dict[str, object] = {}
    sp = store.vintages(BY_ID["sp500-close"].series_id)
    pay = store.vintages(BY_ID["payroll-total-nonfarm"].series_id)
    if sp and pay:
        closes = [
            (datetime.combine(r.period, datetime.min.time(), UTC) + timedelta(hours=21), r.value)
            for r in as_of(sp, now)
            if r.value is not None
        ]
        result = association(changes(initial_releases(pay), "diff"), closes, timedelta(days=1))
        context["payroll_initial_change_vs_sp500_next_close"] = json.loads(result.model_dump_json())
    report["context"] = context
    report["requests"] = client.requests
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
    )
    statuses = [q["status"] for q in qualifications.values()]  # type: ignore[index]
    print(
        json.dumps(
            {
                "statuses": {s: statuses.count(s) for s in sorted(set(statuses))},
                "requests": client.requests,
            }
        )
    )
    store.close()
    client.close()
    return 0 if "unavailable" not in statuses[:1] else 1


if __name__ == "__main__":
    raise SystemExit(main())
