import os
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from panoptes.backup import (
    BACKUP_DIR,
    KEEP,
    Backup,
    BackupFailed,
    backup_dir,
    list_backups,
    nightly_name,
    premigrate_name,
    prune_backups,
    write_backup,
)


def make_database(path: Path) -> Path:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE rows (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        conn.executemany("INSERT INTO rows (value) VALUES (?)", [("one",), ("two",)])
    return path


def test_names_follow_the_fixed_shapes() -> None:
    assert nightly_name(date(2026, 11, 19), "0012") == "panoptes-nightly-2026-11-19-r0012.db"
    at = datetime(2026, 11, 19, 3, 4, 5, tzinfo=UTC)
    assert premigrate_name(at, "0011", "0012") == (
        "panoptes-premigrate-20261119T030405Z-r0011-to-r0012.db"
    )


def test_premigrate_name_is_in_utc() -> None:
    # In July, when London is an hour ahead of UTC.
    at = datetime(2026, 7, 19, 5, 0, 0, tzinfo=UTC).astimezone(ZoneInfo("Europe/London"))
    assert premigrate_name(at, "a", "b").startswith("panoptes-premigrate-20260719T050000Z-")


def test_backup_dir_is_beside_the_database(tmp_path: Path) -> None:
    assert backup_dir(tmp_path / "panoptes.db") == tmp_path / BACKUP_DIR


def test_copy_is_consistent_while_a_writer_holds_a_transaction(tmp_path: Path) -> None:
    db = make_database(tmp_path / "panoptes.db")
    with closing(sqlite3.connect(db, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO rows (value) VALUES ('uncommitted')")
        copy = write_backup(db, "panoptes-nightly-2026-11-19-r0012.db")
        writer.execute("ROLLBACK")
    assert copy == tmp_path / "backups" / "panoptes-nightly-2026-11-19-r0012.db"
    with closing(sqlite3.connect(f"{copy.as_uri()}?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT value FROM rows ORDER BY id").fetchall() == [
            ("one",),
            ("two",),
        ]
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)


def test_copy_is_private(tmp_path: Path) -> None:
    db = make_database(tmp_path / "panoptes.db")
    copy = write_backup(db, "panoptes-nightly-2026-11-19-r0012.db")
    assert copy.stat().st_mode & 0o777 == 0o600
    assert copy.parent.stat().st_mode & 0o777 == 0o700


def test_an_existing_folder_is_made_private(tmp_path: Path) -> None:
    db = make_database(tmp_path / "panoptes.db")
    (tmp_path / "backups").mkdir(mode=0o755)
    write_backup(db, "panoptes-nightly-2026-11-19-r0012.db")
    assert (tmp_path / "backups").stat().st_mode & 0o777 == 0o700


def test_failure_leaves_no_partial(tmp_path: Path) -> None:
    db = make_database(tmp_path / "panoptes.db")
    (tmp_path / "backups").write_text("not a folder")
    with pytest.raises(BackupFailed) as e:
        write_backup(db, "panoptes-nightly-2026-11-19-r0012.db")
    assert e.value.reason and str(tmp_path) not in e.value.reason
    assert list(tmp_path.rglob("*.partial")) == []


def test_a_failed_copy_removes_its_partial(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    db.write_bytes(b"this is not a database, and it is long enough to be read as one" * 8)
    with pytest.raises(BackupFailed) as e:
        write_backup(db, "panoptes-nightly-2026-11-19-r0012.db")
    assert e.value.reason == "the database could not be read"
    assert list(tmp_path.rglob("*.partial")) == []
    assert list((tmp_path / "backups").iterdir()) == []


def test_a_copy_that_fails_its_check_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = make_database(tmp_path / "panoptes.db")
    monkeypatch.setattr("panoptes.backup._QUICK_CHECK", "SELECT 'damaged'")
    with pytest.raises(BackupFailed) as e:
        write_backup(db, "panoptes-nightly-2026-11-19-r0012.db")
    assert e.value.reason == "the copy did not pass its check"
    assert list((tmp_path / "backups").iterdir()) == []


def test_prune_keeps_seven_nightly_and_three_premigrate(tmp_path: Path) -> None:
    db = make_database(tmp_path / "panoptes.db")
    folder = tmp_path / "backups"
    folder.mkdir()
    first = date(2026, 11, 1)
    nightly = [nightly_name(first + timedelta(days=n), "0012") for n in range(10)]
    start = datetime(2026, 11, 1, tzinfo=UTC)
    premigrate = [premigrate_name(start + timedelta(hours=n), "0011", "0012") for n in range(10)]
    for name in [*nightly, *premigrate]:
        (folder / name).write_bytes(b"")
    (folder / "panoptes-nightly-2026-11-30-r0012.db.partial").write_bytes(b"")
    removed = prune_backups(db)
    assert removed == 3 + 7 + 1
    remaining = sorted(path.name for path in folder.iterdir())
    assert remaining == sorted(nightly[-KEEP["nightly"] :] + premigrate[-KEEP["premigrate"] :])


def test_prune_leaves_what_is_not_a_file_without_a_kept_place(tmp_path: Path) -> None:
    db = make_database(tmp_path / "panoptes.db")
    folder = tmp_path / "backups"
    folder.mkdir()
    first = date(2026, 11, 1)
    names = [nightly_name(first + timedelta(days=n), "0012") for n in range(KEEP["nightly"])]
    for name in names:
        (folder / name).write_bytes(b"")
    # Named like the newest copy, but a folder, so that it must not take a place from a real one.
    (folder / nightly_name(first + timedelta(days=30), "0012")).mkdir()
    assert prune_backups(db) == 0
    assert all((folder / name).is_file() for name in names)


def test_prune_without_a_folder_removes_nothing(tmp_path: Path) -> None:
    assert prune_backups(tmp_path / "panoptes.db") == 0


def test_list_ignores_foreign_files(tmp_path: Path) -> None:
    db = make_database(tmp_path / "panoptes.db")
    folder = tmp_path / "backups"
    folder.mkdir()
    for name in [
        "notes.txt",
        "panoptes-nightly-2026-11-19.db",
        "panoptes-nightly-2026-13-19-r0012.db",
        "panoptes-premigrate-20261119T030405-r0011-to-r0012.db",
        "panoptes-nightly-2026-11-19-r0012.db.partial",
    ]:
        (folder / name).write_bytes(b"")
    (folder / "panoptes-nightly-2026-11-20-r0012.db").mkdir()
    older = folder / "panoptes-nightly-2026-11-18-r0012.db"
    newer = folder / "panoptes-premigrate-20261119T030405Z-r0011-to-r0012.db"
    older.write_bytes(b"")
    newer.write_bytes(b"")
    os.utime(older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(newer, ns=(1_800_000_000_000_000_000, 1_800_000_000_000_000_000))
    assert list_backups(db) == [
        Backup(path=newer, kind="premigrate", revision="0011", made_ms=1_800_000_000_000),
        Backup(path=older, kind="nightly", revision="0012", made_ms=1_700_000_000_000),
    ]


def test_list_without_a_folder_is_empty(tmp_path: Path) -> None:
    assert list_backups(tmp_path / "panoptes.db") == []
