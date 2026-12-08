"""Append-only JSON-lines persistence of trials (F6.1) and a small shared helper.

A log holds experiment results, never market data. Each line is one sealed record; a line
that does not parse, or whose hash does not match, raises ``LogError`` instead of being
skipped, because a silently dropped trial would change what the selection saw. One writer
per file (no locking): a search owns its log.
"""

import os
from collections.abc import Iterator
from pathlib import Path

from quantcore.optimization.contracts import TrialRecord


class LogError(ValueError):
    """The persisted log is corrupt or inconsistent."""


def append_line(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def read_lines(path: Path) -> Iterator[tuple[int, str]]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as handle:
        for number, raw in enumerate(handle, start=1):
            text = raw.rstrip("\n")
            if text:
                yield number, text


class TrialLog:
    """Cache of evaluations by identity, optionally persisted to ``path``."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._records: dict[str, TrialRecord] = {}
        if path is not None:
            for number, text in read_lines(path):
                try:
                    record = TrialRecord.model_validate_json(text)
                except ValueError as exc:
                    raise LogError(f"{path.name}:{number}: unreadable record") from exc
                if record.record_hash != record.compute_hash():
                    raise LogError(f"{path.name}:{number}: record hash mismatch")
                self._records[record.identity] = record

    def __len__(self) -> int:
        return len(self._records)

    def get(self, identity: str) -> TrialRecord | None:
        return self._records.get(identity)

    def put(self, record: TrialRecord) -> None:
        if record.record_hash != record.compute_hash():
            raise LogError("only sealed records are stored")
        self._records[record.identity] = record
        if self._path is not None:
            append_line(self._path, record.model_dump_json())
