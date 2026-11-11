import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from panoptes.db.migrate import upgrade_to_head
from panoptes.errors import StartupError


def current_revision(db: Path) -> str | None:
    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return None if row is None else str(row[0])


def set_revision(db: Path, revision: str) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE alembic_version SET version_num = ?", (revision,))


def test_creates_database_at_head(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db)
    assert current_revision(db) == "0004"


def test_is_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db)
    upgrade_to_head(db)


def test_refuses_database_from_newer_version(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db)
    # The hub's own connections use WAL, where even opening a database can write to it.
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    set_revision(db, "9999")
    before = db.read_bytes()
    with pytest.raises(StartupError) as e:
        upgrade_to_head(db)
    assert "newer" in str(e.value) and "9999" in str(e.value)
    assert db.read_bytes() == before


def test_file_that_is_not_a_database_is_one_plain_sentence(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    db.write_text("this is not a database, and it is long enough to be mistaken for a header" * 4)
    with pytest.raises(StartupError) as e:
        upgrade_to_head(db)
    assert str(db) in str(e.value) and "\n" not in str(e.value)
