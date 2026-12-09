"""08.2 smoke: observe the Bitcoin chain through mempool.space and report what it can say.

Online and explicit, read-only, no key. Reads the latest blocks into a local SQLite chain
store (``data/onchain``, git-ignored), then watches the tip for ``--watch`` seconds so any
block that arrives is observed live (its lag is real, unlike the backfilled ones, whose lag
is just the time since they were mined). Reports raw and derived metrics with their scope,
the halving schedule, the four historical halvings as events (a sample of four) and the
advanced metrics that stay unqualified. Nothing here predicts a price.
"""

import argparse
import json
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from quantcore.onchain.advanced import ADVANCED
from quantcore.onchain.chain import ChainStore
from quantcore.onchain.contracts import ObservedBlock
from quantcore.onchain.events import KNOWN_HALVING_HEIGHTS, block_events, halving_events
from quantcore.onchain.metrics import (
    fee_summary,
    halving_info,
    hashrate_estimate,
    header_intervals,
    mean_interval,
    observation_lag,
    retarget_progress,
)
from quantcore.onchain.source import SOURCE, MempoolSpaceClient


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--blocks", type=int, default=60)
    parser.add_argument("--watch", type=int, default=90)
    parser.add_argument("--store", type=Path, default=Path("data/onchain/chain.sqlite3"))
    parser.add_argument("--out", type=Path, default=Path(".artifacts/phase8.2/smoke-onchain.json"))
    args = parser.parse_args()
    client = MempoolSpaceClient()
    store = ChainStore(args.store)
    tip = client.tip_height()
    pulled: list[ObservedBlock] = []
    height = tip
    while len(pulled) < args.blocks:
        page = client.blocks(height)
        now = datetime.now(UTC)
        pulled.extend(ObservedBlock(header=b, observed_at=now, source=SOURCE) for b in page)
        height = page[-1].height - 1
    reorgs = store.observe(pulled)

    live = 0
    live_hashes: set[str] = set()
    deadline = time.monotonic() + args.watch
    while time.monotonic() < deadline:
        time.sleep(20)
        now = datetime.now(UTC)
        fresh = client.blocks()
        known = {b.header.block_hash for b in store.chain(now)}
        news = [
            ObservedBlock(header=b, observed_at=now, source=SOURCE)
            for b in fresh
            if b.block_hash not in known
        ]
        if news:
            try:
                reorgs += store.observe(news)
                live += len(news)
                live_hashes.update(n.header.block_hash for n in news)
            except Exception as exc:  # a gap is refused, never guessed: report it
                print(f"live observation refused: {exc}")

    now = datetime.now(UTC)
    chain = store.chain(now)
    top = chain[-1]
    adjustment = client.difficulty_adjustment()
    fees = fee_summary(client.fees(), client.mempool())
    live_blocks = [b for b in chain if b.header.block_hash in live_hashes]
    halvings = []
    for h in KNOWN_HALVING_HEIGHTS:
        header = client.blocks(h)[0]
        halvings.append(ObservedBlock(header=header, observed_at=now, source=SOURCE))
    report = {
        "source": SOURCE,
        "scope": "explorer view of its own node set; mempool is not global",
        "tip": {
            "height": top.header.height,
            "hash": top.header.block_hash,
            "confirmations": store.confirmations(top.header.block_hash, now),
        },
        "blocks_stored": len(chain),
        "reorgs_seen": [json.loads(r.model_dump_json()) for r in reorgs],
        "blocks_observed_live": live,
        "header_intervals": asdict(header_intervals(chain)),
        "observation_lag_backfilled_not_a_real_lag": asdict(observation_lag(chain)),
        "observation_lag_live": asdict(observation_lag(live_blocks)),
        "difficulty": top.header.difficulty,
        "hashrate_estimate_hs_assuming_600s": hashrate_estimate(top.header.difficulty),
        "halving": asdict(halving_info(top.header.height, mean_interval(chain))),
        "retarget_blocks_into_and_remaining": retarget_progress(top.header.height),
        "source_retarget_view": {
            k: adjustment.get(k) for k in ("progressPercent", "remainingBlocks", "difficultyChange")
        },
        "fees_and_mempool": fees,
        "halving_events_sample": [
            json.loads(e.model_dump_json()) for e in halving_events(halvings)
        ],
        "block_events_example": json.loads(block_events(chain[-1:])[0].model_dump_json()),
        "advanced_metrics": {m.name: m.status for m in ADVANCED},
        "requests": client.requests,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {k: report[k] for k in ("tip", "blocks_stored", "blocks_observed_live", "requests")},
            default=str,
        )
    )
    store.close()
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
