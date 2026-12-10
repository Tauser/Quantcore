"""Synthetic cases for backup, restore, retention and the durability settings."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from quantcore.ops.__main__ import main as ops
from quantcore.ops.backup import (
    BackupError,
    assert_no_secret,
    create_backup,
    restore_backup,
    retention,
    verify_backup,
)
from quantcore.storage import apply_durability, journal_settings, wal_safe

pytestmark = pytest.mark.synthetic

SECRET = "synthetic-token-0123456789"
T = datetime(2026, 12, 9, tzinfo=UTC)


def sqlite_file(path: Path, value: str = "row") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE t (v TEXT)")
        db.execute("INSERT INTO t VALUES (?)", (value,))


def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    sqlite_file(root / "macro" / "macro.sqlite3", "macro")
    sqlite_file(root / "news" / "news.sqlite3", "news")
    sqlite_file(root / "market-candles.sqlite3", "PRICE")  # market data: never copied
    return root


def test_a_backup_takes_only_the_allow_list_and_proves_itself(tmp_path: Path) -> None:
    root = data_dir(tmp_path)
    sqlite_file(tmp_path / "paper" / "acct.sqlite3", "fill-price")  # never copied
    (tmp_path / "registry.jsonl").write_text('{"a":1}\n', encoding="utf-8")
    out = create_backup(
        root,
        tmp_path / "backups",
        registry=tmp_path / "registry.jsonl",
        secrets=(SECRET,),
        now=T,
    )
    names = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
    assert names == {
        "manifest.json",
        "macro/macro.sqlite3",
        "news/news.sqlite3",
        "registry/registry.jsonl",
    }
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert any("market data" in x for x in manifest["excluded"])
    assert any("paper account" in x for x in manifest["excluded"])
    assert verify_backup(out) == []


def test_tampering_is_found_and_restore_never_overwrites_by_itself(tmp_path: Path) -> None:
    root = data_dir(tmp_path)
    out = create_backup(root, tmp_path / "backups", now=T)
    target = tmp_path / "restored"
    done = restore_backup(out, target)
    assert len(done) == 2 and (target / "macro" / "macro.sqlite3").is_file()
    with closing(sqlite3.connect(target / "macro" / "macro.sqlite3")) as db:
        assert db.execute("SELECT v FROM t").fetchone() == ("macro",)
    with pytest.raises(BackupError, match="overwrite"):
        restore_backup(out, target)
    restore_backup(out, target, force=True)
    (out / "news" / "news.sqlite3").write_bytes(b"broken")
    assert verify_backup(out) == ["news: content differs from the manifest"]
    with pytest.raises(BackupError, match="does not verify"):
        restore_backup(out, tmp_path / "again")
    assert verify_backup(tmp_path / "nowhere") == ["no manifest"]


def test_secrets_inside_a_source_stop_the_backup_and_leave_nothing(tmp_path: Path) -> None:
    root = data_dir(tmp_path)
    sqlite_file(root / "onchain" / "chain.sqlite3", f"leaked {SECRET}")
    with pytest.raises(BackupError, match="secret"):
        create_backup(root, tmp_path / "backups", secrets=(SECRET,), now=T)
    assert list((tmp_path / "backups").iterdir()) == []
    with pytest.raises(BackupError, match="inside the data"):
        create_backup(root, root / "backups", now=T)
    with pytest.raises(BackupError, match="nothing"):
        create_backup(tmp_path / "empty", tmp_path / "b2", now=T)
    (tmp_path / "clean").mkdir()
    assert_no_secret(tmp_path / "clean", (SECRET,))


def test_retention_only_lists_until_apply_is_asked(tmp_path: Path) -> None:
    root = data_dir(tmp_path)
    made = [create_backup(root, tmp_path / "b", now=T + timedelta(minutes=i)) for i in range(4)]
    old = retention(tmp_path / "b", keep=2)
    assert old == made[:2] and all(p.exists() for p in made)  # dry run
    assert retention(tmp_path / "b", keep=2, apply=True) == made[:2]
    assert [p.exists() for p in made] == [False, False, True, True]
    with pytest.raises(BackupError):
        retention(tmp_path / "b", keep=0)


def test_the_command_line_backs_up_verifies_and_dry_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = data_dir(tmp_path)
    monkeypatch.setenv("QUANTCORE_API_DATA_DIR", str(root))
    monkeypatch.setenv("QUANTCORE_API_TOKEN", SECRET)
    assert ops(["backup", str(tmp_path / "b")]) == 0
    backup = json.loads(capsys.readouterr().out)["backup"]
    assert SECRET not in "".join(
        p.read_bytes().decode(errors="ignore") for p in Path(backup).rglob("*") if p.is_file()
    )
    assert ops(["verify", backup]) == 0
    assert ops(["restore", backup, str(tmp_path / "r")]) == 0
    assert ops(["restore", backup, str(tmp_path / "r")]) == 1
    assert ops(["retention", str(tmp_path / "b"), "--keep", "1"]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["applied"] is False


def test_wal_is_only_used_on_a_corrected_sqlite_and_stores_follow_it(tmp_path: Path) -> None:
    assert not wal_safe((3, 50, 4)) and wal_safe((3, 50, 7)) and wal_safe((3, 51, 3))
    assert not wal_safe((3, 51, 2)) and wal_safe((3, 44, 6)) and not wal_safe((3, 45, 0))
    mode, _sync = journal_settings()
    with closing(sqlite3.connect(tmp_path / "x.db")) as db:
        assert apply_durability(db) == mode
    from quantcore.paper.store import PaperStore

    store = PaperStore(tmp_path / "paper.sqlite3")
    assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == mode
    store.close()


def test_a_busy_database_in_another_mode_never_breaks_an_open(tmp_path: Path) -> None:
    path = tmp_path / "busy.db"
    with closing(sqlite3.connect(path)) as first:
        first.execute("PRAGMA journal_mode=wal")
        first.execute("CREATE TABLE t (v)")
        first.commit()
        first.execute("BEGIN")
        first.execute("SELECT * FROM t").fetchall()  # holds the database
        with closing(sqlite3.connect(path, timeout=0.1)) as second:
            assert apply_durability(second) in ("wal", journal_settings()[0])  # no error
        first.rollback()


def test_a_forged_manifest_cannot_write_outside_the_target(tmp_path: Path) -> None:
    root = data_dir(tmp_path)
    out = create_backup(root, tmp_path / "backups", now=T)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    original = dict(manifest["files"][0])
    for forged in (
        "../x",
        "/abs/x",
        chr(92) + "rooted" + chr(92) + "x",
        "C:x",
        "paper/a.sqlite3",
        "macro/../../x",
    ):
        manifest["files"] = [original | {"path": forged}]
        (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        assert any("not one this tool writes" in p for p in verify_backup(out)), forged
        with pytest.raises(BackupError):
            restore_backup(out, tmp_path / "target")
    assert not (tmp_path / "x").exists()
