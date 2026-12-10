"""Backup, verify, restore and retention of the local stores (F9.3).

What is backed up is an **allow list**: the macro, news and on-chain stores and the model
registry. Market data is never copied (candle stores and paper journals, whose entries carry
prices), and neither is any secret: ``.env`` and the
API token are not part of any source, and each backup is scanned to prove it. Copies are
consistent snapshots (SQLite backup API), checked with ``integrity_check`` and hashed into a
manifest. Restore never overwrites without ``force``; retention only *lists* what is old and
deletes nothing unless ``apply`` is given.
"""

import hashlib
import json
import re
import shutil
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

MANIFEST = "manifest.json"
PREFIX = "backup-"
MIN_FREE_BYTES = 100_000_000
STORES = {
    "macro": Path("macro/macro.sqlite3"),
    "news": Path("news/news.sqlite3"),
    "onchain": Path("onchain/chain.sqlite3"),
}


class BackupError(RuntimeError):
    """A backup that cannot be trusted, or an operation that would lose data."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _snapshot(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)


def _integrity(path: Path) -> str:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        return str(db.execute("PRAGMA integrity_check").fetchone()[0])


def assert_no_secret(directory: Path, secrets: Sequence[str]) -> None:
    """Fail if any secret appears, as bytes, in any file of the backup."""

    needles = [s.encode() for s in secrets if s]
    for item in directory.rglob("*"):
        if item.is_file():
            body = item.read_bytes()
            if any(n in body for n in needles):
                raise BackupError(f"a secret appears in {item.name}: backup refused")


def create_backup(
    data_dir: Path,
    destination: Path,
    *,
    registry: Path | None = None,
    secrets: Sequence[str] = (),
    now: datetime | None = None,
) -> Path:
    destination = destination.resolve()
    if destination.is_relative_to(data_dir.resolve()):
        raise BackupError("the backup folder cannot be inside the data folder")
    destination.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(destination).free < MIN_FREE_BYTES:
        raise BackupError("not enough free disk for a backup")
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S%fZ")
    final = destination / f"{PREFIX}{stamp}"
    partial = destination / f".{PREFIX}{stamp}.partial"
    if final.exists() or partial.exists():
        raise BackupError("a backup with this time already exists")
    files: list[dict[str, object]] = []
    sources: list[tuple[str, Path, Path]] = [
        (name, data_dir / rel, rel) for name, rel in STORES.items() if (data_dir / rel).is_file()
    ]
    try:
        partial.mkdir(parents=True)
        for name, source, relative in sources:
            target = partial / relative
            _snapshot(source, target)
            check = _integrity(target)
            if check != "ok":
                raise BackupError(f"{name}: integrity check failed")
            files.append(
                {
                    "name": name,
                    "path": relative.as_posix(),
                    "sha256": _sha256(target),
                    "bytes": target.stat().st_size,
                }
            )
        if registry is not None and registry.is_file():
            target = partial / "registry" / registry.name
            target.parent.mkdir(parents=True)
            shutil.copyfile(registry, target)
            files.append(
                {
                    "name": "registry",
                    "path": f"registry/{registry.name}",
                    "sha256": _sha256(target),
                    "bytes": target.stat().st_size,
                }
            )
        if not files:
            raise BackupError("nothing to back up")
        manifest = {
            "created_at": (now or datetime.now(UTC)).isoformat(),
            "files": files,
            "excluded": [
                "market data (candle, trade, book and derivative stores)",
                "paper account journals (they carry prices)",
                "secrets (.env, API token)",
            ],
        }
        (partial / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        assert_no_secret(partial, secrets)
        partial.rename(final)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return final


def _allowed(relative: str) -> bool:
    """Only the paths this module writes: nothing a manifest says can leave the folder."""

    if relative in {p.as_posix() for p in STORES.values()}:
        return True
    return re.fullmatch(r"registry/[A-Za-z0-9_][A-Za-z0-9_.-]*", relative) is not None


def verify_backup(directory: Path) -> list[str]:
    """Check every file against the manifest; return the problems found."""

    manifest_path = directory / MANIFEST
    if not manifest_path.is_file():
        return ["no manifest"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    problems: list[str] = []
    for entry in manifest["files"]:
        if not _allowed(str(entry["path"])):
            problems.append(f"{entry['name']}: path is not one this tool writes")
            continue
        path = directory / entry["path"]
        if not path.is_file():
            problems.append(f"{entry['name']}: missing")
        elif _sha256(path) != entry["sha256"]:
            problems.append(f"{entry['name']}: content differs from the manifest")
        elif path.suffix == ".sqlite3" and _integrity(path) != "ok":
            problems.append(f"{entry['name']}: integrity check failed")
    return problems


def restore_backup(directory: Path, data_dir: Path, *, force: bool = False) -> list[Path]:
    """Copy a verified backup into ``data_dir``; existing files stop it unless ``force``."""

    problems = verify_backup(directory)
    if problems:
        raise BackupError(f"backup does not verify: {'; '.join(problems)}")
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    root = data_dir.resolve()
    plan: list[tuple[Path, Path]] = []
    for entry in manifest["files"]:
        target = (root / entry["path"]).resolve()
        if not target.is_relative_to(root):
            raise BackupError("manifest path escapes the target folder")
        plan.append((directory / entry["path"], target))
    existing = [target for _, target in plan if target.exists()]
    if existing and not force:
        raise BackupError(f"restore would overwrite {len(existing)} file(s); pass force")
    done = []
    for source, target in plan:
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(f".{target.name}.restoring")
        shutil.copyfile(source, staged)
        try:
            # Sidecars of the old database go first: left behind after the swap they would be
            # replayed over the restored one.
            for suffix in ("-wal", "-shm", "-journal"):
                Path(f"{target}{suffix}").unlink(missing_ok=True)
            staged.replace(target)
        except PermissionError:
            staged.unlink(missing_ok=True)
            raise BackupError(f"{target.name} is in use: stop the API first") from None
        done.append(target)
    return done


def retention(destination: Path, *, keep: int, apply: bool = False) -> list[Path]:
    """Backups beyond the ``keep`` newest. Nothing is removed unless ``apply``."""

    if keep < 1:
        raise BackupError("keep at least one backup")
    backups = sorted(p for p in destination.glob(f"{PREFIX}*") if (p / MANIFEST).is_file())
    old = backups[:-keep] if len(backups) > keep else []
    if apply:
        for item in old:
            shutil.rmtree(item)
    return old
