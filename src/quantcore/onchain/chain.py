"""Observed canonical chain with reorg handling, in SQLite (F8.2).

The store records blocks as they are *observed*, not as they are mined. Each block keeps
its first observation time and, if the chain later replaces it, the time it was seen to be
orphaned. Canonical status and confirmations are therefore always answered **as of** an
instant: a block is canonical at ``t`` if it was observed by ``t`` and not yet seen
orphaned. The canonical chain is the one ending at the best tip (greatest height, first
observed on a tie); a reorg is recorded when blocks that were canonical stop being so.
A block whose parent is unknown (a gap) is refused, never linked by guess.
Writes are idempotent and atomic.
"""

import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from quantcore.onchain.contracts import BlockHeader, ObservedBlock, Reorg
from quantcore.storage import apply_durability, connect_read_only

SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks (
    block_hash TEXT PRIMARY KEY,
    height INTEGER NOT NULL,
    previous_hash TEXT,
    header_time TEXT NOT NULL,
    median_time TEXT,
    difficulty REAL NOT NULL,
    tx_count INTEGER,
    reward_sats INTEGER,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS blocks_by_height ON blocks(height);
CREATE TABLE IF NOT EXISTS status_log (
    block_hash TEXT NOT NULL,
    at TEXT NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY (block_hash, at)
);
CREATE TABLE IF NOT EXISTS reorgs (
    observed_at TEXT NOT NULL,
    fork_height INTEGER NOT NULL,
    depth INTEGER NOT NULL,
    old_tip TEXT NOT NULL,
    new_tip TEXT NOT NULL,
    PRIMARY KEY (observed_at, new_tip)
);
"""


class ChainError(RuntimeError):
    """A block that cannot be placed without guessing."""


def _iso(moment: datetime) -> str:
    if moment.utcoffset() is None:
        raise ValueError("observation time must be timezone aware")
    return moment.astimezone(UTC).isoformat()


class ChainStore:
    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        if read_only:
            self._db = connect_read_only(path)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None, timeout=30)
        apply_durability(self._db)
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    # ------------------------------------------------------------------ writes

    def observe(self, blocks: Sequence[ObservedBlock]) -> list[Reorg]:
        """Add blocks (oldest first); return the reorgs this observation revealed."""

        ordered = sorted(blocks, key=lambda b: (b.observed_at, b.header.height))
        reorgs: list[Reorg] = []
        self._db.execute("BEGIN IMMEDIATE")
        try:
            index = 0
            while index < len(ordered):
                instant = ordered[index].observed_at
                group = [b for b in ordered[index:] if b.observed_at == instant]
                index += len(group)
                inserted = [b for b in group if self._insert(b)]
                if inserted:
                    # One settlement per instant: what was canonical *at* that instant is
                    # the end state of the group, so no intermediate state is ever logged.
                    reorg = self._settle(inserted, _iso(instant))
                    if reorg is not None:
                        reorgs.append(reorg)
            self._db.execute("COMMIT")
        except BaseException:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
        return reorgs

    def _insert(self, item: ObservedBlock) -> bool:
        header, stamp = item.header, _iso(item.observed_at)
        seen = self._db.execute(
            "SELECT height, previous_hash, header_time, difficulty, tx_count FROM blocks "
            "WHERE block_hash = ?",
            (header.block_hash,),
        ).fetchone()
        if seen is not None:
            same = (seen[0], seen[1], seen[2], seen[3], seen[4]) == (
                header.height,
                header.previous_hash,
                _iso(header.header_time),
                header.difficulty,
                header.tx_count,
            )
            if not same:
                raise ChainError(f"block {header.block_hash} was seen with other content")
            return False  # the first observation time is kept
        latest = self._db.execute("SELECT MAX(observed_at) FROM blocks").fetchone()[0]
        if latest is not None:
            if stamp < latest:
                raise ChainError("observations must not go back in time")
            parent = self._db.execute(
                "SELECT height, observed_at FROM blocks WHERE block_hash = ?",
                (header.previous_hash,),
            ).fetchone()
            if parent is None or parent[0] != header.height - 1:
                raise ChainError("block with an unknown parent: refusing to guess the link")
            if parent[1] > stamp:
                raise ChainError("a block cannot be observed before its parent")
        self._db.execute(
            "INSERT INTO blocks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                header.block_hash,
                header.height,
                header.previous_hash,
                _iso(header.header_time),
                None if header.median_time is None else _iso(header.median_time),
                header.difficulty,
                header.tx_count,
                header.reward_sats,
                stamp,
                item.source,
            ),
        )
        return True

    def _current(self) -> set[str]:
        """Hashes whose latest logged status is canonical."""

        rows = self._db.execute(
            "SELECT block_hash, status FROM status_log s WHERE at = "
            "(SELECT MAX(at) FROM status_log WHERE block_hash = s.block_hash)"
        ).fetchall()
        return {r[0] for r in rows if r[1] == "canonical"}

    def _best_chain(self) -> list[str]:
        """Hashes from the best tip back as far as the stored parents go."""

        tip = self._db.execute(
            "SELECT block_hash FROM blocks ORDER BY height DESC, observed_at ASC, rowid ASC LIMIT 1"
        ).fetchone()
        chain: list[str] = []
        current: str | None = None if tip is None else tip[0]
        while current is not None:
            chain.append(current)
            row = self._db.execute(
                "SELECT previous_hash FROM blocks WHERE block_hash = ?", (current,)
            ).fetchone()
            current = None if row is None else row[0]
            if (
                current is not None
                and self._db.execute(
                    "SELECT 1 FROM blocks WHERE block_hash = ?", (current,)
                ).fetchone()
                is None
            ):
                break
        return chain

    def _settle(self, items: Sequence[ObservedBlock], stamp: str) -> Reorg | None:
        before = self._current()
        marks = ",".join("?" * len(before))
        old_tip = (
            self._db.execute(
                f"SELECT block_hash FROM blocks WHERE block_hash IN ({marks}) "
                "ORDER BY height DESC LIMIT 1",
                tuple(before),
            ).fetchone()
            if before
            else None
        )
        best = self._best_chain()
        after = set(best)
        for block_hash in after - before:
            self._db.execute(
                "INSERT OR REPLACE INTO status_log VALUES (?, ?, 'canonical')", (block_hash, stamp)
            )
        lost = before - after
        for block_hash in lost:
            self._db.execute(
                "INSERT OR REPLACE INTO status_log VALUES (?, ?, 'orphaned')", (block_hash, stamp)
            )
        # A block seen but never on the best chain is logged orphaned from its observation.
        for item in items:
            block_hash = item.header.block_hash
            if block_hash not in after and block_hash not in lost:
                self._db.execute(
                    "INSERT OR IGNORE INTO status_log VALUES (?, ?, 'orphaned')",
                    (block_hash, stamp),
                )
        if not lost or old_tip is None:
            return None
        heights = [
            int(r[0])
            for r in self._db.execute(
                f"SELECT height FROM blocks WHERE block_hash IN ({','.join('?' * len(lost))})",
                tuple(lost),
            )
        ]
        reorg = Reorg(
            observed_at=items[-1].observed_at,
            fork_height=min(heights),
            depth=len(lost),
            old_tip=str(old_tip[0]),
            new_tip=best[0],
        )
        self._db.execute(
            "INSERT OR IGNORE INTO reorgs VALUES (?, ?, ?, ?, ?)",
            (stamp, reorg.fork_height, reorg.depth, reorg.old_tip, reorg.new_tip),
        )
        return reorg

    # ------------------------------------------------------------------- reads

    def status(self, block_hash: str, as_of: datetime) -> str:
        """``canonical``, ``orphaned`` or ``unseen`` for a block at an instant."""

        stamp = _iso(as_of)
        row = self._db.execute(
            "SELECT status FROM status_log WHERE block_hash = ? AND at <= ? "
            "ORDER BY at DESC LIMIT 1",
            (block_hash, stamp),
        ).fetchone()
        return "unseen" if row is None else str(row[0])

    def _canonical_hashes(self, as_of: datetime) -> list[tuple[int, str]]:
        stamp = _iso(as_of)
        rows = self._db.execute(
            "SELECT b.height, b.block_hash FROM blocks b WHERE b.observed_at <= ? AND "
            "(SELECT status FROM status_log s WHERE s.block_hash = b.block_hash AND s.at <= ? "
            "ORDER BY s.at DESC LIMIT 1) = 'canonical' ORDER BY b.height",
            (stamp, stamp),
        ).fetchall()
        return [(int(h), str(x)) for h, x in rows]

    def tip(self, as_of: datetime | None = None) -> tuple[int, str] | None:
        chain = self._canonical_hashes(as_of or datetime.now(UTC))
        return chain[-1] if chain else None

    def confirmations(self, block_hash: str, as_of: datetime) -> int | None:
        """Blocks on top of a canonical block (itself counts as 1), against the tip at ``as_of``."""

        if self.status(block_hash, as_of) != "canonical":
            return None
        row = self._db.execute(
            "SELECT height FROM blocks WHERE block_hash = ?", (block_hash,)
        ).fetchone()
        tip = self.tip(as_of)
        return None if tip is None else tip[0] - int(row[0]) + 1

    def chain(self, as_of: datetime) -> list[ObservedBlock]:
        """The canonical chain as it was known at ``as_of``, oldest first."""

        hashes = [h for _, h in self._canonical_hashes(as_of)]
        out: list[ObservedBlock] = []
        for block_hash in hashes:
            r = self._db.execute(
                "SELECT height, block_hash, previous_hash, header_time, median_time, difficulty, "
                "tx_count, reward_sats, observed_at, source FROM blocks WHERE block_hash = ?",
                (block_hash,),
            ).fetchone()
            out.append(
                ObservedBlock(
                    header=BlockHeader(
                        height=r[0],
                        block_hash=r[1],
                        previous_hash=r[2],
                        header_time=datetime.fromisoformat(r[3]),
                        median_time=None if r[4] is None else datetime.fromisoformat(r[4]),
                        difficulty=r[5],
                        tx_count=r[6],
                        reward_sats=r[7],
                    ),
                    observed_at=datetime.fromisoformat(r[8]),
                    source=r[9],
                )
            )
        return out

    def reorgs(self) -> list[Reorg]:
        rows = self._db.execute(
            "SELECT observed_at, fork_height, depth, old_tip, new_tip "
            "FROM reorgs ORDER BY observed_at"
        ).fetchall()
        return [
            Reorg(
                observed_at=datetime.fromisoformat(a), fork_height=b, depth=c, old_tip=d, new_tip=e
            )
            for a, b, c, d, e in rows
        ]
