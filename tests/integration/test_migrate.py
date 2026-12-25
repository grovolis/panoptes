import hashlib
import json
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.operations import Operations
from httpx import ASGITransport, AsyncClient

import panoptes
from accounts import KEY, PASSWORD, SECRET, USERNAME, Clock, Owner, sign_in
from panoptes.api.app import create_app
from panoptes.auth import passwords
from panoptes.backup import UNREADABLE, BackupFailed
from panoptes.config import load_settings
from panoptes.crypto import SecretBox
from panoptes.db import migrate
from panoptes.db.engine import create_engine
from panoptes.db.migrate import _config, head_revision, stored_revision, upgrade_to_head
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
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_is_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    upgrade_to_head(db, KEY)


def test_refuses_database_from_newer_version(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    # The hub's own connections use WAL, where even opening a database can write to it.
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    set_revision(db, "9999")
    before = db.read_bytes()
    with pytest.raises(StartupError) as e:
        upgrade_to_head(db, KEY)
    sentence = str(e.value)
    assert "newer" in sentence and "9999" in sentence
    assert panoptes.__version__ in sentence and f"newest revision {head_revision()}" in sentence
    assert "docs/backups.md" in sentence
    assert db.read_bytes() == before
    assert not (tmp_path / "backups").exists()


def premigrate_copies(db: Path) -> list[Path]:
    folder = db.parent / "backups"
    return sorted(folder.glob("panoptes-premigrate-*.db")) if folder.exists() else []


def test_migrating_an_old_database_takes_a_backup_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0011")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
    seen: list[list[Path]] = []
    real_upgrade = command.upgrade

    def recording_upgrade(*args: Any, **kwargs: Any) -> None:
        seen.append(premigrate_copies(db))
        real_upgrade(*args, **kwargs)

    monkeypatch.setattr(command, "upgrade", recording_upgrade)
    upgrade_to_head(db, KEY)
    head = head_revision()
    assert len(seen) == 1 and len(seen[0]) == 1
    (copy,) = seen[0]
    assert copy.name.startswith("panoptes-premigrate-")
    assert copy.name.endswith(f"-r0011-to-r{head}.db")
    assert current_revision(copy) == "0011"
    assert current_revision(db) == head
    assert copy.stat().st_mode & 0o777 == 0o600


def test_backup_failure_refuses_to_migrate(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0011")
    (tmp_path / "backups").write_text("not a folder")
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with pytest.raises(StartupError) as e:
        upgrade_to_head(db, KEY)
    sentence = str(e.value)
    assert "could not be written" in sentence and "/backups" in sentence
    assert str(db) in sentence and "\n" not in sentence
    assert current_revision(db) == "0011"
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert list(tmp_path.rglob("*.partial")) == []


def test_a_copy_that_could_not_read_the_database_says_to_restore_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0011")

    def unreadable(database_path: Path, name: str) -> Path:
        raise BackupFailed(UNREADABLE)

    monkeypatch.setattr(migrate, "write_backup", unreadable)
    with pytest.raises(StartupError) as e:
        upgrade_to_head(db, KEY)
    sentence = str(e.value)
    assert UNREADABLE in sentence and "docs/backups.md" in sentence
    assert "Free some space" not in sentence
    assert current_revision(db) == "0011"


def test_fresh_database_takes_no_backup(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    assert not (tmp_path / "backups").exists()


def test_at_head_takes_no_backup(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    upgrade_to_head(db, KEY)
    assert not (tmp_path / "backups").exists()


def test_stored_revision_reads_without_writing(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    assert stored_revision(db) is None
    upgrade_to(db, "0011")
    assert stored_revision(db) == "0011"
    assert not (tmp_path / "panoptes.db-wal").exists()


class _FailingConnection:
    def __init__(self, message: str) -> None:
        self.message = message

    def execute(self, *args: object) -> None:
        raise sqlite3.OperationalError(self.message)

    def close(self) -> None:
        pass


@pytest.mark.parametrize("message", ["database is locked", "disk I/O error"])
def test_a_revision_that_cannot_be_read_refuses_rather_than_skipping_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0011")
    monkeypatch.setattr(migrate, "_open_read_only", lambda path: _FailingConnection(message))
    with pytest.raises(StartupError) as e:
        upgrade_to_head(db, KEY)
    assert "could not be migrated" in str(e.value) and message not in str(e.value)
    assert current_revision(db) == "0011"
    assert not (tmp_path / "backups").exists()


def test_a_database_without_a_revision_table_reads_as_fresh(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE other (id INTEGER)")
    assert stored_revision(db) is None


def test_file_that_is_not_a_database_is_one_plain_sentence(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    db.write_text("this is not a database, and it is long enough to be mistaken for a header" * 4)
    with pytest.raises(StartupError) as e:
        upgrade_to_head(db, KEY)
    assert str(db) in str(e.value) and "\n" not in str(e.value)


def files_holding(directory: Path, text: bytes) -> list[str]:
    return [
        path.name for path in directory.iterdir() if path.is_file() and text in path.read_bytes()
    ]


def upgrade_to(db: Path, revision: str) -> None:
    command.upgrade(_config(db, KEY), revision)


async def test_upgrade_from_0006_seals_the_totp_secret(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0006")
    clock = Clock(1_800_000_000_000)
    password_hash = await passwords.hash_password(PASSWORD)
    with closing(sqlite3.connect(db)) as conn, conn:
        # As the hub leaves it.
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "INSERT INTO account (id, username, password_hash, totp_secret, totp_last_step, "
            "created_ms, password_changed_ms) VALUES (1, ?, ?, ?, 0, 1, 1)",
            (USERNAME, password_hash, SECRET),
        )
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('setup.completed_ms', '1')",
        )
    upgrade_to_head(db, KEY)
    assert current_revision(db) == head_revision()
    with closing(sqlite3.connect(db)) as conn:
        (stored,) = conn.execute("SELECT totp_secret FROM account").fetchone()
        (check,) = conn.execute("SELECT value FROM settings WHERE key = 'secrets.check'").fetchone()
    assert stored.startswith("v1.") and SECRET not in stored
    # The format the migration froze is the one the hub reads.
    box = SecretBox(KEY)
    assert box.open(stored, purpose="account.totp_secret") == SECRET
    assert box.open(json.loads(check), purpose="check") == "panoptes"
    # Nothing of the plaintext is left in the files, not even in a freed page.
    assert files_holding(tmp_path, SECRET.encode()) == []
    # Except the copy taken before the upgrade, which is the database as it was.
    assert [copy.name for copy in premigrate_copies(db)] == files_holding(
        tmp_path / "backups", SECRET.encode()
    )
    engine = create_engine(db)
    try:
        app = create_app(load_settings(_env(tmp_path)), engine, box=box, clock=clock)
        owner = Owner(USERNAME, PASSWORD, SECRET, [], clock)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await sign_in(client, owner)).status_code == 200
    finally:
        await engine.dispose()


def _env(data_dir: Path) -> dict[str, str]:
    return {"PANOPTES_DATA_DIR": str(data_dir), "PANOPTES_DOCKER_HOST": "none"}


def test_a_new_database_has_a_check_and_no_secrets(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        (check,) = conn.execute("SELECT value FROM settings WHERE key = 'secrets.check'").fetchone()
        assert conn.execute("SELECT count(*) FROM secrets").fetchone() == (0,)
    assert SecretBox(KEY).open(json.loads(check), purpose="check") == "panoptes"


def test_downgrade_from_0007_opens_the_totp_secret_back(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0006")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO account (id, username, password_hash, totp_secret, created_ms, "
            "password_changed_ms) VALUES (1, 'owner', 'h', ?, 1, 1)",
            (SECRET,),
        )
    upgrade_to_head(db, KEY)
    command.downgrade(_config(db, KEY), "0006")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT totp_secret FROM account").fetchone() == (SECRET,)
        assert conn.execute("SELECT count(*) FROM settings").fetchone() == (0,)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert "secrets" not in tables


def test_the_migration_needs_the_key(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0006")
    config = _config(db, KEY)
    del config.attributes["secret_key"]
    with pytest.raises(RuntimeError, match="secret key"):
        command.upgrade(config, "head")
    assert current_revision(db) == "0006"


def test_a_source_has_no_network_after_upgrading_from_0011_and_downgrade_drops_the_column(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0011")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (id, kind, name, config, created_ms, learning_until_ms) "
            "VALUES (1, 'docker_local', 'local', '{}', 1, 1)"
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT name, network FROM sources").fetchall() == [("local", None)]
        conn.execute("UPDATE sources SET network = 'Office'")
    command.downgrade(_config(db, KEY), "0011")
    with closing(sqlite3.connect(db)) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(sources)")]
        assert conn.execute("SELECT name FROM sources").fetchall() == [("local",)]
    assert "network" not in columns


def test_0013_stamps_existing_placeholders(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0012")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO placeholders (kind, value, number) VALUES ('ip', '192.0.2.1', 1)")
    before = time.time_ns() // 1_000_000
    upgrade_to_head(db, KEY)
    after = time.time_ns() // 1_000_000
    with closing(sqlite3.connect(db)) as conn:
        ((stamped,),) = conn.execute("SELECT last_used_ms FROM placeholders").fetchall()
        not_null = {row[1]: row[3] for row in conn.execute("PRAGMA table_info(placeholders)")}
        months = conn.execute("SELECT count(*) FROM spend_months").fetchone()
    assert before <= stamped <= after
    assert not_null["last_used_ms"] == 1
    assert months == (0,)


def placeholder_columns(db: Path) -> list[str]:
    with closing(sqlite3.connect(db)) as conn:
        return [row[1] for row in conn.execute("PRAGMA table_info(placeholders)")]


def fail_create_table(monkeypatch: pytest.MonkeyPatch) -> None:
    # 0013 adds a column first and creates a table last, so this fails it after its first change.
    def failing(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("simulated failure")

    monkeypatch.setattr(Operations, "create_table", failing)


def unique_copy_names(monkeypatch: pytest.MonkeyPatch) -> None:
    # One name per attempt, as attempts seconds apart would have.
    stamps = iter(range(10, 60))

    def name(at: datetime, old: str, new: str) -> str:
        return f"panoptes-premigrate-20261119T0300{next(stamps)}Z-r{old}-to-r{new}.db"

    monkeypatch.setattr(migrate, "premigrate_name", name)


def test_a_migration_that_fails_midway_changes_nothing_and_a_retry_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0012")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
    before = placeholder_columns(db)
    with monkeypatch.context() as patch:
        fail_create_table(patch)
        with pytest.raises(StartupError):
            upgrade_to_head(db, KEY)
    assert placeholder_columns(db) == before
    assert current_revision(db) == "0012"
    upgrade_to_head(db, KEY)
    assert current_revision(db) == head_revision()
    assert "last_used_ms" in placeholder_columns(db)


def test_failed_upgrades_keep_the_first_copy_and_add_no_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0012")
    unique_copy_names(monkeypatch)
    with monkeypatch.context() as patch:
        fail_create_table(patch)
        for _ in range(4):
            with pytest.raises(StartupError):
                upgrade_to_head(db, KEY)
            (first,) = premigrate_copies(db)
            assert "last_used_ms" not in placeholder_columns(first)
    upgrade_to_head(db, KEY)
    assert first in premigrate_copies(db)


def test_older_copies_are_pruned_only_once_the_upgrade_has_succeeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0012")
    folder = tmp_path / "backups"
    folder.mkdir()
    for stamp in ("01", "02", "03"):
        (folder / f"panoptes-premigrate-20260101T0000{stamp}Z-r0010-to-r0011.db").write_bytes(b"")
    unique_copy_names(monkeypatch)
    with monkeypatch.context() as patch:
        fail_create_table(patch)
        with pytest.raises(StartupError):
            upgrade_to_head(db, KEY)
    assert len(premigrate_copies(db)) == 4
    upgrade_to_head(db, KEY)
    names = [path.name for path in premigrate_copies(db)]
    assert len(names) == 3 and not any("T000001Z" in name for name in names)


def leave_hot_journal(db: Path) -> None:
    # A process killed inside a write in rollback-journal mode, as a restored copy runs in.
    child = (
        "import os, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "c.execute('PRAGMA journal_mode=DELETE')\n"
        "c.execute('PRAGMA cache_size=5')\n"
        "c.execute('BEGIN IMMEDIATE')\n"
        "c.execute('CREATE TABLE junk (x)')\n"
        "c.executemany('INSERT INTO junk VALUES (?)', [('x' * 500,) for _ in range(20000)])\n"
        "os._exit(0)\n"
    )
    subprocess.run(  # noqa: S603  (runs this interpreter on a fixed script)
        [sys.executable, "-I", "-c", child, str(db)], check=True
    )
    assert (db.parent / f"{db.name}-journal").exists()


def test_a_journal_left_by_a_killed_write_is_rolled_back_and_the_upgrade_goes_on(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0012")
    leave_hot_journal(db)
    assert stored_revision(db) == "0012"
    with closing(sqlite3.connect(db)) as conn:
        junk = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'junk'").fetchone()
    assert junk is None
    upgrade_to_head(db, KEY)
    assert current_revision(db) == head_revision()
    (copy,) = premigrate_copies(db)
    assert current_revision(copy) == "0012"


def test_issues_carry_a_topic_with_an_index_by_source(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0015")
    with closing(sqlite3.connect(db)) as conn:
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(issues)")}
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(issues)")}
    assert "topic" in columns
    assert columns["topic"][3] == 0  # nullable: a verdict made without the model has none
    # On the topic in lower case, which is how every query compares it.
    assert "ix_issues_source_id_lower_topic" in indexes
    with closing(sqlite3.connect(db)) as conn:
        [sql] = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'ix_issues_source_id_lower_topic'"
        ).fetchone()
    assert "lower(topic)" in sql


def topic_indexes(db: Path) -> dict[str, str]:
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'issues' "
            "AND sql LIKE '%topic%'"
        ).fetchall()
    return dict(rows)


def test_0016_moves_the_topic_index(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0015")
    upgrade_to_head(db, KEY)
    found = topic_indexes(db)
    # Topics are the hub's, so the index no longer leads with the source.
    assert list(found) == ["ix_issues_lower_topic"]
    assert "lower(topic)" in found["ix_issues_lower_topic"]
    assert "source_id" not in found["ix_issues_lower_topic"]
    command.downgrade(_config(db, KEY), "0015")
    assert list(topic_indexes(db)) == ["ix_issues_source_id_lower_topic"]


def test_migration_0017_adds_passkeys_and_via(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0016")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO sessions VALUES ('old', 'csrf', 1, 1)")
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT via FROM sessions WHERE id = 'old'").fetchone() == ("password",)
        assert conn.execute("SELECT count(*) FROM passkeys").fetchone() == (0,)
    command.downgrade(_config(db, KEY), "0016")
    with closing(sqlite3.connect(db)) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(sessions)")]
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        # The session itself is kept, so that going back does not sign the owner out.
        assert conn.execute("SELECT count(*) FROM sessions").fetchone() == (1,)
    assert "via" not in columns
    assert "passkeys" not in tables


def test_migration_0018_adds_pending_streams_and_restore_flags(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0017")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO channels (name, kind, alerts, digest, notices, enabled, created_ms)"
            " VALUES ('ops', 'apprise', 1, 0, 0, 1, 1)"
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        pending = {row[1]: row for row in conn.execute("PRAGMA table_info(pending_streams)")}
        assert list(pending) == [
            "source_id",
            "key",
            "pin",
            "rules",
            "quiet_hours",
            "facts",
            "routines",
        ]
        assert pending["rules"][3] == 1 and pending["rules"][4] == "'[]'"
        assert pending["pin"][3] == 0
        assert [pending[c][5] for c in ("source_id", "key")] == [1, 2]
        assert conn.execute("PRAGMA foreign_key_list(pending_streams)").fetchone()[2:4] == (
            "sources",
            "source_id",
        )
        for table in ("channels", "sources"):
            columns = {row[1]: row for row in conn.execute(f"PRAGMA table_info({table})")}
            assert columns["restore_enabled"][2] == "BOOLEAN" and columns["restore_enabled"][3] == 0
        # What exists already is not marked as restored.
        assert conn.execute("SELECT restore_enabled FROM channels").fetchone() == (None,)
    command.downgrade(_config(db, KEY), "0017")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "pending_streams" not in tables
        for table in ("channels", "sources"):
            assert "restore_enabled" not in [
                row[1] for row in conn.execute(f"PRAGMA table_info({table})")
            ]
        assert conn.execute("SELECT count(*) FROM channels").fetchone() == (1,)


def test_migration_0019_adds_start_times_facts_and_the_maintenance_tables(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0018")
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:

        def columns(table: str) -> dict[str, tuple[Any, ...]]:
            return {row[1]: row for row in conn.execute(f"PRAGMA table_info({table})")}

        assert columns("streams")["started_ms"][2:4] == ("BIGINT", 0)
        assert columns("sources")["facts"][2:4] == ("JSON", 0)
        issues = columns("issues")
        assert issues["maintenance_id"][2:4] == ("INTEGER", 0)
        assert issues["maintenance_alert"][2:5] == ("BOOLEAN", 1, "0")
        assert list(columns("maintenance_windows")) == [
            "id",
            "start_ms",
            "end_ms",
            "limit_ms",
            "settled_ms",
            "notification_id",
        ]
        assert list(columns("maintenance_events")) == [
            "id",
            "window_id",
            "source_id",
            "stream_id",
            "kind",
            "at_ms",
            "detected_ms",
            "detail",
        ]

        def keys(table: str) -> set[tuple[str, str, str]]:
            return {
                (row[2], row[3], row[6])
                for row in conn.execute(f"PRAGMA foreign_key_list({table})")
            }

        assert keys("maintenance_windows") == {("notifications", "notification_id", "SET NULL")}
        assert keys("maintenance_events") == {
            ("maintenance_windows", "window_id", "CASCADE"),
            ("sources", "source_id", "CASCADE"),
            ("streams", "stream_id", "CASCADE"),
        }
        assert ("maintenance_windows", "maintenance_id", "SET NULL") in {
            (row[2], row[3], row[6]) for row in conn.execute("PRAGMA foreign_key_list(issues)")
        }
        indexed = {
            row[1]
            for table in ("maintenance_events", "issues")
            for row in conn.execute(f"PRAGMA index_list({table})")
        }
        assert {"ix_maintenance_events_window_id", "ix_issues_maintenance_id"} <= indexed
    command.downgrade(_config(db, KEY), "0018")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert not {"maintenance_windows", "maintenance_events"} & tables
        for table, column in (
            ("streams", "started_ms"),
            ("sources", "facts"),
            ("issues", "maintenance_id"),
            ("issues", "maintenance_alert"),
        ):
            assert column not in [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def test_migration_0020_adds_the_suggestions_table_and_downgrading_removes_it(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0019")
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(suggestions)")}
        assert columns["applied"][3] == 0 and columns["decided_ms"][3] == 0
        assert columns["proposal"][3] == 1 and columns["status"][3] == 1
        assert (columns["revision"][3], columns["revision"][4]) == (1, "'0'")
        keys = {
            (row[2], row[3], row[4], row[6])
            for row in conn.execute("PRAGMA foreign_key_list(suggestions)")
        }
        assert keys == {
            ("sources", "source_id", "id", "CASCADE"),
            ("streams", "stream_id", "id", "CASCADE"),
            ("issues", "issue_id", "id", "CASCADE"),
            ("ignore_rules", "rule_id", "id", "SET NULL"),
            ("grants", "grant_id", "id", "SET NULL"),
        }
        open_key = [
            row[2] for row in conn.execute("PRAGMA index_info(ux_suggestions_open_kind_key)")
        ]
        assert open_key == ["kind", "dedupe_key"]
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(suggestions)")}
        assert {
            "ix_suggestions_status_created_ms",
            "ux_suggestions_open_kind_key",
            "ix_suggestions_source_id",
            "ix_suggestions_stream_id",
            "ix_suggestions_issue_id",
            "ix_suggestions_rule_id",
        } <= indexes
    command.downgrade(_config(db, KEY), "0019")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert "suggestions" not in tables
    assert not {name for name in tables if name.startswith("ux_suggestions_")}


def test_existing_rules_are_counted_from_the_upgrade(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0020")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO ignore_rules (kind, value, created_ms) VALUES ('regex', 'job', 1)"
        )
    before = time.time_ns() // 1_000_000
    upgrade_to_head(db, KEY)
    after = time.time_ns() // 1_000_000
    with closing(sqlite3.connect(db)) as conn, conn:
        [(matches, last, counted)] = conn.execute(
            "SELECT matches, last_matched_ms, counted_from_ms FROM ignore_rules"
        ).fetchall()
        assert (matches, last) == (0, None)
        assert before <= counted <= after
        conn.execute("INSERT INTO ignore_rules (kind, value, created_ms) VALUES ('regex', 'x', 2)")
        assert conn.execute(
            "SELECT matches, counted_from_ms FROM ignore_rules WHERE value = 'x'"
        ).fetchall() == [(0, None)]
    command.downgrade(_config(db, KEY), "0020")
    with closing(sqlite3.connect(db)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ignore_rules)")}
        assert not {"matches", "last_matched_ms", "counted_from_ms"} & columns
        stream_columns = {row[1] for row in conn.execute("PRAGMA table_info(streams)")}
        assert "error_since_ms" not in stream_columns
        assert conn.execute("SELECT value FROM ignore_rules ORDER BY id").fetchall() == [
            ("job",),
            ("x",),
        ]


def test_existing_stream_pins_are_the_owners_and_downgrading_drops_suggested_pins(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0021")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (id, kind, name, config, enabled, created_ms, learning_until_ms) "
            "VALUES (1, 'docker_local', 'nas', '{}', 1, 1, 1)"
        )
        for name, pin in (("pinned", "digest"), ("plain", None)):
            conn.execute(
                "INSERT INTO streams (source_id, key, name, container_id, image, image_id, "
                "created_ms, log_driver, status, restart_count, restart_samples, first_seen_ms, "
                "last_listed_ms, pin) VALUES (1, ?, ?, 'c', 'i', 'd', 1, 'json-file', 'running', "
                "0, '[]', 1, 1, ?)",
                (name, name, pin),
            )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT name, pin, pin_origin FROM streams ORDER BY id").fetchall() == [
            ("pinned", "digest", "owner"),
            ("plain", None, None),
        ]
        conn.execute(
            "INSERT INTO streams (source_id, key, name, container_id, image, image_id, "
            "created_ms, log_driver, status, restart_count, restart_samples, first_seen_ms, "
            "last_listed_ms, pin, pin_origin) VALUES (1, 'suggested', 'suggested', 'c', 'i', 'd', "
            "1, 'json-file', 'running', 0, '[]', 1, 1, 'digest', 'suggestion')"
        )
    command.downgrade(_config(db, KEY), "0021")
    with closing(sqlite3.connect(db)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(streams)")}
        assert "pin_origin" not in columns
        # A suggested pin would otherwise become one the owner set, which outranks hard rules.
        assert conn.execute("SELECT name, pin FROM streams ORDER BY id").fetchall() == [
            ("pinned", "digest"),
            ("plain", None),
            ("suggested", None),
        ]


def test_migration_0023_adds_quiet_hours_and_downgrading_removes_them_keeping_the_issues(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0022")
    insert = (
        "INSERT INTO issues (source_id, kind, key, title, status, first_seen_ms, last_seen_ms,"
        " count, episode_started_ms, returns) VALUES (1, 'observation', ?, 'T', 'open', 1, 1, 1, 1,"
        " '[]')"
    )
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms, learning_until_ms)"
            " VALUES ('docker_local', 'alpha', '{}', 1, 1)"
        )
        conn.execute("INSERT INTO pending_streams (source_id, key, pin) VALUES (1, 'k', 'alert')")
        for key in ("a", "b", "c"):
            conn.execute(insert, (key,))
        conn.execute("DELETE FROM issues WHERE id = 3")
        conn.execute("INSERT INTO issue_hours (issue_id, hour_ms, count) VALUES (1, 0, 7)")
        conn.execute("INSERT INTO alert_queue (issue_id, queued_ms) VALUES (2, 5)")
        indexes = sorted(
            conn.execute(
                "SELECT name FROM sqlite_master WHERE tbl_name = 'issues' AND type = 'index'"
            )
        )
        issues = conn.execute("SELECT * FROM issues ORDER BY id").fetchall()
    upgrade_to(db, "0023")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(quiet_hours)")}
        assert list(columns) == [
            "id",
            "source_id",
            "stream_id",
            "weekdays",
            "start_minute",
            "minutes",
            "created_ms",
            "origin",
        ]
        assert [columns[name][3] for name in ("weekdays", "created_ms", "origin")] == [1, 1, 1]
        assert (columns["source_id"][3], columns["stream_id"][3]) == (0, 0)
        keys = {
            (row[2], row[3], row[6]) for row in conn.execute("PRAGMA foreign_key_list(quiet_hours)")
        }
        assert keys == {("sources", "source_id", "CASCADE"), ("streams", "stream_id", "CASCADE")}
        issue_keys = {
            (row[2], row[3], row[6]) for row in conn.execute("PRAGMA foreign_key_list(issues)")
        }
        assert ("quiet_hours", "quiet_hours_id", "SET NULL") in issue_keys
        assert conn.execute("SELECT * FROM issues ORDER BY id").fetchall() == [
            (*row, None, None) for row in issues
        ]
        assert conn.execute("SELECT quiet_hours, rules FROM pending_streams").fetchall() == [
            ("[]", "[]")
        ]
        assert [row[1] for row in conn.execute("PRAGMA table_info(stream_read_hours)")] == [
            "stream_id",
            "hour_ms",
        ]
        names = {row[1] for row in conn.execute("PRAGMA index_list(issues)")}
        assert "ix_issues_quiet_hours_id" in names
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO quiet_hours (weekdays, start_minute, minutes, created_ms, origin)"
                " VALUES (127, 0, 60, 1, 'owner')"
            )
        conn.execute(
            "INSERT INTO quiet_hours (source_id, weekdays, start_minute, minutes, created_ms,"
            " origin) VALUES (1, 127, 0, 60, 1, 'owner')"
        )
        conn.execute("UPDATE issues SET quiet_hours_id = 1, quiet_until_ms = 9 WHERE id = 1")
        conn.execute("DELETE FROM quiet_hours")
        assert conn.execute("SELECT quiet_hours_id, quiet_until_ms FROM issues").fetchall() == [
            (None, 9),
            (None, None),
        ]
    command.downgrade(_config(db, KEY), "0022")
    with closing(sqlite3.connect(db)) as conn, conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert not {"quiet_hours", "stream_read_hours"} & tables
        assert not {name for name in tables if "quiet_hours" in name}
        issue_columns = {row[1] for row in conn.execute("PRAGMA table_info(issues)")}
        assert not {"quiet_hours_id", "quiet_until_ms"} & issue_columns
        assert "maintenance_id" in issue_columns
        pending = {row[1] for row in conn.execute("PRAGMA table_info(pending_streams)")}
        assert "quiet_hours" not in pending
        assert conn.execute("SELECT key, pin FROM pending_streams").fetchall() == [("k", "alert")]
        assert conn.execute("SELECT * FROM issues ORDER BY id").fetchall() == issues
        assert conn.execute("SELECT issue_id, count FROM issue_hours").fetchall() == [(1, 7)]
        assert conn.execute("SELECT issue_id, queued_ms FROM alert_queue").fetchall() == [(2, 5)]
        assert (
            sorted(
                conn.execute(
                    "SELECT name FROM sqlite_master WHERE tbl_name = 'issues' AND type = 'index'"
                )
            )
            == indexes
        )
        # An id that was given out and deleted is not given out again.
        conn.execute(insert, ("d",))
        assert conn.execute("SELECT id FROM issues WHERE key = 'd'").fetchone() == (4,)
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_downgrading_0023_forgets_rhythm_suggestions_and_their_history_marker(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    suggestion = (
        "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence, status, "
        "applied, created_ms) VALUES (?, ?, 't', 'w', '{}', '{}', ?, ?, 1)"
    )
    hours = (
        "INSERT INTO quiet_hours (source_id, weekdays, start_minute, minutes, created_ms, origin)"
        " VALUES (1, 127, 90, 120, 1, ?)"
    )
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms, first_read_ms)"
            " VALUES ('docker_local', 'alpha', '{}', 1, 1)"
        )
        conn.execute(hours, ("suggestion",))
        for kind, key, status, applied in (
            ("quiet_hours", "stream:1", "accepted", '{"quiet_hours_id": 1}'),
            ("quiet_hours", "stream:2", "open", None),
            ("stale_rule", "rule:1", "open", None),
        ):
            conn.execute(suggestion, (kind, key, status, applied))
        conn.execute("INSERT INTO settings (key, value) VALUES ('learning.rhythms_since_ms', '1')")
    command.downgrade(_config(db, KEY), "0022")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT kind FROM suggestions").fetchall() == [("stale_rule",)]
        assert (
            conn.execute(
                "SELECT value FROM settings WHERE key = 'learning.rhythms_since_ms'"
            ).fetchall()
            == []
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(hours, ("owner",))
        assert conn.execute("SELECT id FROM quiet_hours").fetchall() == [(1,)]
        # No Undo is left that could remove the owner's hours by the id they now reuse.
        assert conn.execute("SELECT kind FROM suggestions").fetchall() == [("stale_rule",)]


def test_migration_0024_adds_facts_and_downgrading_removes_them(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0023")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms, learning_until_ms)"
            " VALUES ('docker_local', 'alpha', '{}', 1, 1)"
        )
        conn.execute("INSERT INTO pending_streams (source_id, key, pin) VALUES (1, 'k', 'alert')")
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(facts)")}
        assert list(columns) == [
            "id",
            "source_id",
            "stream_id",
            "text",
            "created_ms",
            "origin",
            "suggestion_id",
            "last_used_ms",
            "counted_from_ms",
            # Added by revision 0036.
            "uses",
        ]
        required = ("text", "created_ms", "origin", "counted_from_ms")
        assert [columns[name][3] for name in required] == [1, 1, 1, 1]
        assert [columns[name][3] for name in ("source_id", "stream_id", "last_used_ms")] == [
            0,
            0,
            0,
        ]
        keys = {(row[2], row[3], row[6]) for row in conn.execute("PRAGMA foreign_key_list(facts)")}
        assert keys == {
            ("sources", "source_id", "CASCADE"),
            ("streams", "stream_id", "CASCADE"),
            ("suggestions", "suggestion_id", "SET NULL"),
        }
        names = {row[1] for row in conn.execute("PRAGMA index_list(facts)")}
        assert {"ix_facts_source_id", "ix_facts_stream_id"} <= names
        assert conn.execute("SELECT facts, rules FROM pending_streams").fetchall() == [("[]", "[]")]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO facts (stream_id, text, created_ms, origin, counted_from_ms)"
                " VALUES (1, 'x', 1, 'owner', 1)"
            )
    command.downgrade(_config(db, KEY), "0023")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert not {name for name in tables if "facts" in name}
        pending = {row[1] for row in conn.execute("PRAGMA table_info(pending_streams)")}
        assert "facts" not in pending
        assert conn.execute("SELECT key, pin FROM pending_streams").fetchall() == [("k", "alert")]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_downgrading_0024_clears_what_undoing_an_accepted_fact_suggestion_would_remove(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    suggestion = (
        "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence, status, "
        "applied, created_ms) VALUES (?, ?, 't', 'w', '{}', '{}', ?, ?, 1)"
    )
    rows = (
        ("fact", "a", "accepted", '{"fact_id": 1}'),
        ("stale_fact", "b", "accepted", '{"deleted": []}'),
        ("fact", "c", "open", None),
        ("fact", "d", "dismissed", None),
        ("stale_rule", "e", "accepted", '{"rule_id": 1}'),
    )
    with closing(sqlite3.connect(db)) as conn, conn:
        for kind, key, status, applied in rows:
            conn.execute(suggestion, (kind, key, status, applied))
    command.downgrade(_config(db, KEY), "0023")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT dedupe_key, status, applied FROM suggestions ORDER BY id"
        ).fetchall() == [
            ("a", "accepted", None),
            ("b", "accepted", None),
            ("c", "open", None),
            ("d", "dismissed", None),
            ("e", "accepted", '{"rule_id": 1}'),
        ]


def test_downgrading_0021_keeps_a_lapsed_suggestion_as_dismissed(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        for key, status in (("rule:1", "lapsed"), ("rule:2", "open")):
            conn.execute(
                "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence, "
                "status, created_ms, decided_ms) VALUES ('stale_rule', ?, 't', 'w', '{}', '{}', "
                "?, 1, 2)",
                (key, status),
            )
    command.downgrade(_config(db, KEY), "0020")
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "SELECT dedupe_key, status, decided_ms FROM suggestions ORDER BY id"
        ).fetchall()
    assert rows == [("rule:1", "dismissed", 2), ("rule:2", "open", 2)]


def test_downgrading_0019_keeps_the_issues_their_children_their_indexes_and_their_ids(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0018")
    with closing(sqlite3.connect(db)) as conn:
        before = sorted(
            conn.execute(
                "SELECT name FROM sqlite_master WHERE tbl_name = 'issues' AND type = 'index'"
            )
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms, first_read_ms)"
            " VALUES ('docker_local', 'alpha', '{}', 1, 1)"
        )
        for key in ("a", "b"):
            conn.execute(
                "INSERT INTO issues (source_id, kind, key, title, status, first_seen_ms,"
                " last_seen_ms, count, episode_started_ms, returns)"
                " VALUES (1, 'observation', ?, 'T', 'open', 1, 1, 1, 1, '[]')",
                (key,),
            )
        conn.execute("DELETE FROM issues WHERE id = 2")
        conn.execute("INSERT INTO issue_hours (issue_id, hour_ms, count) VALUES (1, 0, 7)")
    command.downgrade(_config(db, KEY), "0018")
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT id, key FROM issues").fetchall() == [(1, "a")]
        assert conn.execute("SELECT issue_id, count FROM issue_hours").fetchall() == [(1, 7)]
        assert (
            sorted(
                conn.execute(
                    "SELECT name FROM sqlite_master WHERE tbl_name = 'issues' AND type = 'index'"
                )
            )
            == before
        )
        # An id that was given out and deleted is not given out again.
        conn.execute(
            "INSERT INTO issues (source_id, kind, key, title, status, first_seen_ms,"
            " last_seen_ms, count, episode_started_ms, returns)"
            " VALUES (1, 'observation', 'c', 'T', 'open', 1, 1, 1, 1, '[]')"
        )
        assert conn.execute("SELECT id FROM issues WHERE key = 'c'").fetchone() == (3,)


def test_upgrading_to_0019_keeps_every_issue_its_children_and_its_ids(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0018")
    insert = (
        "INSERT INTO issues (source_id, kind, key, title, status, first_seen_ms, last_seen_ms,"
        " count, episode_started_ms, returns) VALUES (1, 'observation', ?, 'T', 'open', 1, 1, 1, 1,"
        " '[]')"
    )
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms, learning_until_ms)"
            " VALUES ('docker_local', 'alpha', '{}', 1, 1)"
        )
        for key in ("a", "b", "c"):
            conn.execute(insert, (key,))
        conn.execute("DELETE FROM issues WHERE id = 3")
        conn.execute("INSERT INTO issue_hours (issue_id, hour_ms, count) VALUES (1, 0, 7)")
        conn.execute("INSERT INTO issue_hours (issue_id, hour_ms, count) VALUES (2, 0, 9)")
        conn.execute("INSERT INTO alert_queue (issue_id, queued_ms) VALUES (2, 5)")
        before = conn.execute("SELECT * FROM issues ORDER BY id").fetchall()
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        after = conn.execute(
            "SELECT id, source_id, stream_id, kind, key, title, level, hard_rule, status, flapping,"
            " baseline, first_seen_ms, last_seen_ms, count, baseline_per_hour,"
            " episode_started_ms, resolved_ms, escalated_ms, clear_runs, returns, muted_until_ms,"
            " pin, severity, verdict, triaged_ms, topic FROM issues ORDER BY id"
        ).fetchall()
        assert after == before and [row[0] for row in after] == [1, 2]
        assert conn.execute(
            "SELECT issue_id, count FROM issue_hours ORDER BY issue_id"
        ).fetchall() == [
            (1, 7),
            (2, 9),
        ]
        assert conn.execute("SELECT issue_id, queued_ms FROM alert_queue").fetchall() == [(2, 5)]
        assert conn.execute(
            "SELECT maintenance_id, maintenance_alert FROM issues ORDER BY id"
        ).fetchall() == [(None, 0), (None, 0)]
        # The id given out and deleted before the upgrade is not given out again.
        conn.execute(insert, ("d",))
        assert conn.execute("SELECT id FROM issues WHERE key = 'd'").fetchone() == (4,)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM issues WHERE id = 2")
        assert conn.execute("SELECT issue_id FROM issue_hours").fetchall() == [(1,)]
        assert conn.execute("SELECT count(*) FROM alert_queue").fetchone() == (0,)


def test_migration_0025_adds_outages_backfilled_from_what_is_stored(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0024")
    source = (
        "INSERT INTO sources (kind, name, config, created_ms, learning_until_ms, last_ok_ms,"
        " unreachable_since_ms) VALUES ('docker_agent', ?, '{}', 1, 1, ?, ?)"
    )
    issue = (
        "INSERT INTO issues (source_id, stream_id, kind, key, title, status, first_seen_ms,"
        " last_seen_ms, count, episode_started_ms, returns) VALUES (?, NULL, 'observation', ?,"
        " 't', ?, 1, 1, 1, 1, '[]')"
    )
    event = "INSERT INTO issue_events (issue_id, at_ms, type, detail) VALUES (?, ?, ?, '{}')"
    with closing(sqlite3.connect(db)) as conn, conn:
        # alpha was out twice and is back; beta is out now, since before its issue was raised;
        # gamma's issue is open though it was read again at 900.
        conn.execute(source, ("alpha", 5_000, None))
        conn.execute(source, ("beta", 100, 400))
        conn.execute(source, ("gamma", 900, None))
        # delta was out of reach when it was turned off, and is not read now.
        conn.execute(source, ("delta", 100, 300))
        conn.execute("UPDATE sources SET enabled = 0 WHERE name = 'delta'")
        conn.execute(issue, (1, "obs:unreachable", "resolved"))
        conn.execute(issue, (2, "obs:unreachable", "open"))
        conn.execute(issue, (3, "obs:unreachable", "open"))
        conn.execute(issue, (1, "obs:disk", "resolved"))
        conn.execute(issue, (4, "obs:unreachable", "open"))
        for issue_id, at_ms, type_ in (
            (1, 100, "created"),
            (1, 200, "alert_sent"),
            (1, 300, "resolved"),
            (1, 1_000, "returned"),
            (1, 1_500, "resolved"),
            (2, 600, "created"),
            (3, 700, "created"),
            (4, 50, "created"),
            (4, 60, "resolved"),
            (5, 350, "created"),
        ):
            conn.execute(event, (issue_id, at_ms, type_))
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(outages)")}
        assert list(columns) == ["id", "source_id", "start_ms", "end_ms"]
        assert [columns[name][3] for name in ("source_id", "start_ms", "end_ms")] == [1, 1, 0]
        keys = {
            (row[2], row[3], row[6]) for row in conn.execute("PRAGMA foreign_key_list(outages)")
        }
        assert keys == {("sources", "source_id", "CASCADE")}
        names = {row[1] for row in conn.execute("PRAGMA index_list(outages)")}
        assert {"ix_outages_source_id", "ux_outages_open"} <= names
        assert conn.execute(
            "SELECT source_id, start_ms, end_ms FROM outages ORDER BY source_id, start_ms"
        ).fetchall() == [(1, 100, 300), (1, 1_000, 1_500), (2, 400, None), (3, 700, 900)]
        # One period open at a time for each host.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO outages (source_id, start_ms) VALUES (2, 800)")
        conn.execute("DELETE FROM sources WHERE id = 1")
        assert conn.execute("SELECT count(*) FROM outages WHERE source_id = 1").fetchone() == (0,)
    command.downgrade(_config(db, KEY), "0024")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "outages" not in tables
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0026_adds_onsets_and_stories_and_downgrading_removes_them(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0025")
    insert = (
        "INSERT INTO issues (source_id, kind, key, title, status, first_seen_ms, last_seen_ms,"
        " count, episode_started_ms, escalated_ms, returns)"
        " VALUES (1, 'log', ?, 'T', 'open', 1, 900, 1, ?, ?, '[]')"
    )
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms, learning_until_ms)"
            " VALUES ('docker_local', 'alpha', '{}', 1, 1)"
        )
        # Began at 100; began at 200 and got worse at 300; got worse in an earlier episode.
        conn.execute(insert, ("a", 100, None))
        conn.execute(insert, ("b", 200, 300))
        conn.execute(insert, ("c", 500, 400))
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert conn.execute("SELECT id, onset_ms FROM issues ORDER BY id").fetchall() == [
            (1, 100),
            (2, 300),
            (3, 500),
        ]
        names = {row[1] for row in conn.execute("PRAGMA index_list(issues)")}
        assert "ix_issues_onset_ms" in names
        stories = {row[1]: row for row in conn.execute("PRAGMA table_info(stories)")}
        assert list(stories) == [
            "id",
            "began_ms",
            "title",
            "cause",
            "related",
            "written_ms",
            "written_members",
            "wordings",
            "tries",
            "resolved_ms",
            "created_ms",
        ]
        members = {row[1]: row for row in conn.execute("PRAGMA table_info(story_members)")}
        assert list(members) == ["story_id", "issue_id", "onset_ms", "joined_by", "named_source_id"]
        assert [members[n][5] for n in ("story_id", "issue_id", "onset_ms")] == [1, 2, 3]
        keys = {
            (row[2], row[3], row[6])
            for row in conn.execute("PRAGMA foreign_key_list(story_members)")
        }
        assert keys == {
            ("stories", "story_id", "CASCADE"),
            ("issues", "issue_id", "CASCADE"),
            ("sources", "named_source_id", "SET NULL"),
        }
        assert conn.execute(
            "SELECT value FROM settings WHERE key = 'stories:first_pass'"
        ).fetchall()
        conn.execute("INSERT INTO stories (began_ms, created_ms) VALUES (100, 900)")
        conn.execute(
            "INSERT INTO story_members (story_id, issue_id, onset_ms, joined_by, named_source_id)"
            " VALUES (1, 1, 100, 'names', 1)"
        )
        conn.execute("DELETE FROM sources WHERE id = 1")
        # The issues go with their source and their memberships with them; the story stays for
        # housekeeping.
        assert conn.execute("SELECT count(*) FROM story_members").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM stories").fetchone() == (1,)
    command.downgrade(_config(db, KEY), "0025")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert not {"stories", "story_members"} & tables
        columns = {row[1] for row in conn.execute("PRAGMA table_info(issues)")}
        assert "onset_ms" not in columns
        assert not conn.execute(
            "SELECT key FROM settings WHERE key = 'stories:first_pass'"
        ).fetchall()
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0027_adds_bursts_and_routines_and_downgrading_removes_them(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0026")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms, learning_until_ms)"
            " VALUES ('docker_local', 'alpha', '{}', 1, 1)"
        )
        conn.execute(
            "INSERT INTO streams (source_id, key, name, container_id, image, image_id,"
            " created_ms, log_driver, status, restart_count, restart_samples, first_seen_ms,"
            " last_listed_ms, last_event_ms) VALUES (1, 'k', 'backup', 'c', 'i', 'i', 1,"
            " 'json-file', 'running', 0, '[]', 1, 1, 500)"
        )
        conn.execute(
            "INSERT INTO patterns (stream_id, fingerprint, count, first_seen_ms, last_seen_ms)"
            " VALUES (1, 'ab', 3, 1, 500)"
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        # Left empty, so that the first line after the upgrade begins a burst.
        assert conn.execute("SELECT burst_start_ms, burst_lines FROM streams").fetchall() == [
            (None, None)
        ]
        assert conn.execute("SELECT burst_start_ms, burst_lines FROM patterns").fetchall() == [
            (None, None)
        ]
        pending = {row[1] for row in conn.execute("PRAGMA table_info(pending_streams)")}
        assert "routines" in pending
        bursts = [row[1] for row in conn.execute("PRAGMA table_info(bursts)")]
        assert bursts == ["id", "stream_id", "fingerprint", "start_ms", "end_ms", "lines"]
        names = {row[1] for row in conn.execute("PRAGMA index_list(bursts)")}
        assert {"ix_bursts_stream_id_fingerprint_start_ms", "ix_bursts_start_ms"} <= names
        routines = [row[1] for row in conn.execute("PRAGMA table_info(routines)")]
        assert routines == [
            "id",
            "source_id",
            "stream_id",
            "fingerprint",
            "members",
            "name",
            "period_minutes",
            "weekdays",
            "phase_minute",
            "tolerance_minutes",
            "frame",
            "learned_offset_minutes",
            "usual_minutes",
            "long_minutes",
            "on_miss",
            "origin",
            "suggestion_id",
            "created_ms",
            "judged_ms",
        ]
        runs = {row[1]: row for row in conn.execute("PRAGMA table_info(routine_runs)")}
        assert list(runs) == ["routine_id", "slot_ms", "start_ms", "end_ms", "state"]
        assert [runs[n][5] for n in ("routine_id", "slot_ms")] == [1, 2]
        conn.execute(
            "INSERT INTO bursts (stream_id, fingerprint, start_ms, end_ms, lines)"
            " VALUES (1, '', 100, 200, 4)"
        )
        routine = (
            "INSERT INTO routines (source_id, stream_id, fingerprint, members, name,"
            " period_minutes, weekdays, phase_minute, tolerance_minutes, usual_minutes,"
            " long_minutes, on_miss, origin, created_ms) VALUES (1, 1, '', '[]', 'Backup', 1440,"
            " 127, 1150, 10, 40, 55, 'digest', 'suggestion', 1)"
        )
        conn.execute(routine)
        # One routine for a stream and fingerprint.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(routine)
        conn.execute(
            "INSERT INTO routine_runs (routine_id, slot_ms, start_ms, end_ms, state)"
            " VALUES (1, 100, 100, 200, 'ok')"
        )
        conn.execute("DELETE FROM streams WHERE id = 1")
        for table in ("bursts", "routines", "routine_runs"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)  # noqa: S608
        conn.execute(
            "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence, status,"
            " created_ms) VALUES ('routine', 'stream:1', 't', 'w', '{}', '{}', 'accepted', 1),"
            " ('quiet_hours', 'stream:1', 't', 'w', '{}', '{}', 'open', 1)"
        )
    command.downgrade(_config(db, KEY), "0026")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert not {"bursts", "routines", "routine_runs"} & tables
        for table in ("streams", "patterns"):
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            assert not {"burst_start_ms", "burst_lines"} & columns
        # No Undo is left naming a routine that is gone.
        assert conn.execute("SELECT kind FROM suggestions").fetchall() == [("quiet_hours",)]
        pending = {row[1] for row in conn.execute("PRAGMA table_info(pending_streams)")}
        assert "routines" not in pending
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0028_adds_grants_their_tokens_and_the_audit_and_downgrading_removes_them(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0027")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence, status,"
            " created_ms) VALUES ('fact', 'stream:1', 't', 'w', '{}', '{}', 'open', 1)"
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        columns = [row[1] for row in conn.execute("PRAGMA table_info(grants)")]
        assert columns == [
            "id",
            "kind",
            "client_id",
            "name",
            "scopes",
            "privacy",
            "audience",
            "created_ms",
            "last_used_ms",
            "last_address",
            "expires_ms",
            "idle_expires_ms",
            "revoked_ms",
        ]
        tokens = {row[1]: row for row in conn.execute("PRAGMA table_info(grant_tokens)")}
        assert list(tokens) == ["hash", "grant_id", "type", "family", "expires_ms", "spent_ms"]
        assert tokens["hash"][5] == 1
        audit = [row[1] for row in conn.execute("PRAGMA table_info(mcp_audit)")]
        assert audit == [
            "id",
            "grant_id",
            "tool",
            "target",
            "result_bytes",
            "outcome",
            "error_code",
            "at_ms",
        ]
        # A suggestion made before the upgrade was made by no grant.
        assert conn.execute("SELECT grant_id FROM suggestions").fetchall() == [(None,)]
        conn.execute(
            "INSERT INTO grants (kind, name, scopes, privacy, audience, created_ms, expires_ms)"
            " VALUES ('token', 'Agent', '[\"read\"]', 'standard', 'lan', 1, 2)"
        )
        conn.execute(
            "INSERT INTO grant_tokens (hash, grant_id, type, expires_ms)"
            " VALUES ('h', 1, 'owner', 2)"
        )
        conn.execute(
            "INSERT INTO mcp_audit (grant_id, tool, target, result_bytes, outcome, at_ms)"
            " VALUES (1, 'get', 'issue:1', 10, 'ok', 1)"
        )
        conn.execute("UPDATE suggestions SET grant_id = 1")
        # A grant going takes its tokens and leaves what it did, without its name.
        conn.execute("DELETE FROM grants WHERE id = 1")
        assert conn.execute("SELECT count(*) FROM grant_tokens").fetchone() == (0,)
        assert conn.execute("SELECT grant_id FROM mcp_audit").fetchall() == [(None,)]
        assert conn.execute("SELECT grant_id FROM suggestions").fetchall() == [(None,)]
    command.downgrade(_config(db, KEY), "0027")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert not {"grants", "grant_tokens", "mcp_audit"} & tables
        kept = {row[1] for row in conn.execute("PRAGMA table_info(suggestions)")}
        assert "grant_id" not in kept
        assert conn.execute("SELECT kind FROM suggestions").fetchall() == [("fact",)]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0029_adds_proposal_submissions_and_downgrading_expires_open_proposals(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        columns = [row[1] for row in conn.execute("PRAGMA table_info(proposal_submissions)")]
        assert columns == ["id", "grant_id", "kind", "at_ms"]
        conn.execute(
            "INSERT INTO grants (kind, name, scopes, privacy, audience, created_ms, expires_ms)"
            " VALUES ('token', 'Agent', '[\"read\"]', 'standard', 'lan', 1, 2)"
        )
        conn.execute(
            "INSERT INTO proposal_submissions (grant_id, kind, at_ms) VALUES (1, 'mcp_fact', 5)"
        )
        for kind, status in (
            ("mcp_fact", "open"),
            ("mcp_settle", "undone"),
            ("mcp_snooze", "accepted"),
            ("fact", "open"),
        ):
            conn.execute(
                "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence,"
                " status, created_ms) VALUES (?, ?, 't', 'w', '{}', '{}', ?, 7)",
                (kind, kind, status),
            )
        # The count outlives the grant, without it.
        conn.execute("DELETE FROM grants WHERE id = 1")
        assert conn.execute("SELECT grant_id FROM proposal_submissions").fetchall() == [(None,)]
    command.downgrade(_config(db, KEY), "0028")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "proposal_submissions" not in tables
        # The version before knows no undone status and no applier for an assistant's kind.
        assert conn.execute(
            "SELECT kind, status, decided_ms FROM suggestions ORDER BY id"
        ).fetchall() == [
            ("mcp_fact", "expired", 7),
            ("mcp_settle", "expired", 7),
            ("mcp_snooze", "accepted", None),
            ("fact", "open", None),
        ]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0030_adds_oauth_clients_and_codes_and_downgrading_ends_their_grants(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        clients = [row[1] for row in conn.execute("PRAGMA table_info(oauth_clients)")]
        assert clients == [
            "client_id",
            "kind",
            "name",
            "redirect_uris",
            "created_ms",
            "last_used_ms",
        ]
        codes = [row[1] for row in conn.execute("PRAGMA table_info(oauth_codes)")]
        assert codes == [
            "hash",
            "client_id",
            "redirect_uri",
            "challenge",
            "resource",
            "listener",
            "scopes",
            "privacy",
            "grant_id",
            "created_ms",
            "expires_ms",
            "consumed_ms",
        ]
        conn.execute(
            "INSERT INTO oauth_clients (client_id, kind, name, redirect_uris, created_ms)"
            " VALUES ('connector-1', 'connector', 'Claude', '[\"https://x.example.test/cb\"]', 1)"
        )
        for kind, client_id in (("oauth", "connector-1"), ("token", None)):
            conn.execute(
                "INSERT INTO grants (kind, client_id, name, scopes, privacy, audience, created_ms,"
                " expires_ms) VALUES (?, ?, 'Agent', '[\"read\"]', 'standard', 'public', 1, 99)",
                (kind, client_id),
            )
        conn.execute(
            "INSERT INTO grant_tokens (hash, grant_id, type, expires_ms) VALUES"
            " ('h-oauth', 1, 'access', 99), ('h-owner', 2, 'owner', 99)"
        )
        conn.execute(
            "INSERT INTO oauth_codes (hash, client_id, redirect_uri, challenge, resource, listener,"
            " scopes, privacy, grant_id, created_ms, expires_ms) VALUES ('c', 'connector-1',"
            " 'https://x.example.test/cb', 'ch', 'https://p.example.test/mcp', 'public',"
            " '[\"read\"]', 'standard', 1, 1, 61)"
        )
        # A code outlives the grant it made, without it, so that its replay is still known.
        conn.execute("DELETE FROM grant_tokens WHERE grant_id = 1")
        conn.execute("DELETE FROM grants WHERE id = 1")
        assert conn.execute("SELECT grant_id FROM oauth_codes").fetchall() == [(None,)]
        conn.execute(
            "INSERT INTO grants (kind, client_id, name, scopes, privacy, audience, created_ms,"
            " expires_ms) VALUES ('oauth', 'connector-1', 'Agent', '[\"read\"]', 'standard',"
            " 'public', 1, 99)"
        )
        conn.execute(
            "INSERT INTO grant_tokens (hash, grant_id, type, expires_ms) VALUES ('h2', 3, 'access',"
            " 99)"
        )
        for grant_id, key in ((3, "through-client"), (2, "by-token")):
            conn.execute(
                "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence,"
                " status, created_ms, grant_id) VALUES ('mcp_fact', ?, 't', 'w', '{}', '{}',"
                " 'open', 7, ?)",
                (key, grant_id),
            )
    command.downgrade(_config(db, KEY), "0029")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert not {"oauth_clients", "oauth_codes"} & tables
        # The version before knows no client to let a program in through, so its grants end.
        assert conn.execute(
            "SELECT id, revoked_ms IS NOT NULL FROM grants ORDER BY id"
        ).fetchall() == [(2, 0), (3, 1)]
        assert conn.execute("SELECT hash FROM grant_tokens").fetchall() == [("h-owner",)]
        # As a revocation does, the ended grant's waiting proposals expire with it.
        assert conn.execute(
            "SELECT dedupe_key, status, revision, decided_ms IS NOT NULL FROM suggestions"
            " ORDER BY id"
        ).fetchall() == [("through-client", "expired", 1, 1), ("by-token", "open", 0, 0)]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0031_adds_the_funnel_counts_to_runs_and_downgrading_removes_them(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0030")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO runs (started_ms, finished_ms, events_read, candidates, patterns,"
            " known_or_ignored, new_issues, truncated_streams) VALUES (1, 2, 30, 12, 4, 3, 1, 0)"
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(runs)")}
        # Not null, with the 0 a run from before the upgrade reads as.
        assert [columns[name][2:5] for name in ("ignored_events", "known_events")] == [
            ("INTEGER", 1, "'0'"),
            ("INTEGER", 1, "'0'"),
        ]
        assert conn.execute(
            "SELECT candidates, ignored_events, known_events FROM runs"
        ).fetchall() == [(12, 0, 0)]
        conn.execute("UPDATE runs SET ignored_events = 7, known_events = 4")
    command.downgrade(_config(db, KEY), "0030")
    with closing(sqlite3.connect(db)) as conn:
        names = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
        assert not {"ignored_events", "known_events"} & names
        assert conn.execute("SELECT events_read, candidates FROM runs").fetchall() == [(30, 12)]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0032_ends_the_learning_period_and_marks_each_host_s_first_read(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0031")
    now_ms = int(time.time() * 1000)
    day = 86_400_000
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany(
            "INSERT INTO sources (id, kind, name, config, created_ms, learning_until_ms,"
            " last_ok_ms) VALUES (?, 'docker_agent', ?, '{}', ?, ?, ?)",
            [
                # Learned long ago: its first read is when learning ended, and it is owed nothing.
                (1, "learned", now_ms - 9 * day, now_ms - 6 * day, now_ms),
                # Still learning and read: what it found is its baseline, owed a first look.
                (2, "learning", now_ms - day, now_ms + 2 * day, now_ms),
                # Still learning and never read: its first read is still to come.
                (3, "unread", now_ms - 60_000, now_ms + 3 * day, None),
                # Waiting for pairing, whose learning was never begun: never read either.
                (4, "pending", now_ms - 9 * day, now_ms - 9 * day, None),
                # Paired, so its agent's hello reached it, but no pass has read it yet.
                (5, "paired", now_ms - 60_000, now_ms + 3 * day, now_ms),
            ],
        )
        conn.execute(
            "INSERT INTO streams (source_id, key, name, container_id, image, image_id,"
            " created_ms, log_driver, status, restart_count, restart_samples, first_seen_ms,"
            " last_listed_ms) VALUES (1, 'k', 'web', 'c', 'i', 'i', 1, 'json-file', 'running',"
            " 0, '[]', 1, 1)"
        )
        conn.execute(
            "INSERT INTO issues (source_id, kind, key, title, status, during_learning,"
            " first_seen_ms, last_seen_ms, count, episode_started_ms, returns)"
            " VALUES (2, 'log', 'k', 'T', 'new', 1, 1, 1, 1, 1, '[]')"
        )
        conn.execute("INSERT INTO settings (key, value) VALUES ('pipeline.learning_days', '5')")
    upgrade_to_head(db, KEY)
    after_ms = int(time.time() * 1000)
    with closing(sqlite3.connect(db)) as conn, conn:
        names = {row[1] for row in conn.execute("PRAGMA table_info(sources)")}
        assert "learning_until_ms" not in names
        rows = conn.execute(
            "SELECT id, first_read_ms, first_look_ms, first_reached_ms, first_checked_ms"
            " FROM sources ORDER BY id"
        ).fetchall()
        learned, learning, unread, pending, paired = rows
        assert learned[1] == now_ms - 6 * day and now_ms <= learned[2] <= after_ms
        assert learned[3:] == (now_ms, now_ms)
        assert now_ms <= learning[1] <= after_ms and learning[2] is None
        assert unread[1:] == (None, None, None, None)
        assert pending[1:] == (None, None, None, None)
        assert paired[1:] == (None, None, None, None)
        assert conn.execute("SELECT baseline FROM issues").fetchall() == [(1,)]
        issue_names = {row[1] for row in conn.execute("PRAGMA table_info(issues)")}
        assert "during_learning" not in issue_names
        assert conn.execute("SELECT key FROM settings WHERE key LIKE '%learning%'").fetchall() == []
    command.downgrade(_config(db, KEY), "0031")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT id, learning_until_ms FROM sources ORDER BY id").fetchall()[
            0
        ] == (1, now_ms - 6 * day)
        assert conn.execute("SELECT during_learning FROM issues").fetchall() == [(1,)]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0033_binds_a_paired_phone_to_its_grant_and_downgrading_removes_phones(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0032")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO channels (name, kind, alerts, digest, notices, enabled, created_ms)"
            " VALUES ('Phone', 'apprise', 1, 0, 0, 1, 1)"
        )
    upgrade_to(db, "0033")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(channels)")}
        assert columns["grant_id"][2:4] == ("INTEGER", 0)
        keys = conn.execute("PRAGMA foreign_key_list(channels)").fetchall()
        assert [(k[2], k[3], k[4], k[6]) for k in keys] == [("grants", "grant_id", "id", "CASCADE")]
        # A channel from before belongs to no grant.
        assert conn.execute("SELECT name, grant_id FROM channels").fetchall() == [("Phone", None)]
        conn.execute(
            "INSERT INTO channels (name, kind, alerts, digest, notices, enabled, created_ms)"
            " VALUES ('My iPhone', 'iphone', 1, 0, 1, 1, 2)"
        )
        phone = conn.execute("SELECT id FROM channels WHERE kind = 'iphone'").fetchone()[0]
        conn.execute(
            "INSERT INTO secrets (name, value, updated_ms) VALUES (?, 'sealed', 2)",
            (f"channel_url.{phone}",),
        )
    command.downgrade(_config(db, KEY), "0032")
    with closing(sqlite3.connect(db)) as conn:
        assert "grant_id" not in {row[1] for row in conn.execute("PRAGMA table_info(channels)")}
        # The version before cannot send to a phone, so the phones and their addresses go.
        assert conn.execute("SELECT name FROM channels").fetchall() == [("Phone",)]
        assert conn.execute("SELECT count(*) FROM secrets").fetchone() == (0,)
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0034_ends_owner_grants_and_removes_paired_phones(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0033")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO oauth_clients (client_id, kind, name, redirect_uris, created_ms)"
            " VALUES ('connector-1', 'connector', 'Claude', '[\"https://x.example.test/cb\"]', 1)"
        )
        for scopes in ('["read","owner"]', '["read","logs"]'):
            conn.execute(
                "INSERT INTO grants (kind, client_id, name, scopes, privacy, audience, created_ms,"
                " expires_ms) VALUES ('oauth', 'connector-1', 'App', ?, 'standard', 'lan', 1, 99)",
                (scopes,),
            )
        conn.execute(
            "INSERT INTO grant_tokens (hash, grant_id, type, expires_ms) VALUES"
            " ('h-app', 1, 'access', 99), ('h-other', 2, 'access', 99)"
        )
        for grant_id, key in ((1, "from-app"), (2, "from-other")):
            conn.execute(
                "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence,"
                " status, created_ms, grant_id) VALUES ('mcp_fact', ?, 't', 'w', '{}', '{}',"
                " 'open', 7, ?)",
                (key, grant_id),
            )
        for code, scopes in (("c-app", '["read","owner"]'), ("c-other", '["read"]')):
            conn.execute(
                "INSERT INTO oauth_codes (hash, client_id, redirect_uri, challenge, resource,"
                " listener, scopes, privacy, created_ms, expires_ms) VALUES (?, 'connector-1',"
                " 'https://x.example.test/cb', 'ch', 'https://p.example.test/mcp', 'lan', ?,"
                " 'standard', 1, 61)",
                (code, scopes),
            )
        conn.execute(
            "INSERT INTO channels (name, kind, alerts, digest, notices, enabled, created_ms,"
            " grant_id) VALUES ('Mail', 'apprise', 1, 0, 0, 1, 1, NULL),"
            " ('Phone', 'iphone', 1, 0, 1, 1, 2, 1)"
        )
        conn.execute(
            "INSERT INTO secrets (name, value, updated_ms) VALUES"
            " ('channel_url.1', 'sealed', 2), ('channel_url.2', 'sealed', 2)"
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        assert "grant_id" not in {row[1] for row in conn.execute("PRAGMA table_info(channels)")}
        # The hub sends to a phone no longer, so the phone and its address go.
        assert conn.execute("SELECT name FROM channels").fetchall() == [("Mail",)]
        assert conn.execute("SELECT name FROM secrets").fetchall() == [("channel_url.1",)]
        # No scope is left that the hub cannot read, and the grant that held it has ended.
        assert conn.execute(
            "SELECT id, scopes, revoked_ms IS NOT NULL FROM grants ORDER BY id"
        ).fetchall() == [(1, '["read"]', 1), (2, '["read","logs"]', 0)]
        assert conn.execute("SELECT hash FROM grant_tokens").fetchall() == [("h-other",)]
        assert conn.execute(
            "SELECT dedupe_key, status, revision FROM suggestions ORDER BY id"
        ).fetchall() == [("from-app", "expired", 1), ("from-other", "open", 0)]
        assert conn.execute("SELECT hash FROM oauth_codes").fetchall() == [("c-other",)]
    command.downgrade(_config(db, KEY), "0033")
    with closing(sqlite3.connect(db)) as conn:
        assert "grant_id" in {row[1] for row in conn.execute("PRAGMA table_info(channels)")}
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0035_adds_who_decided_and_the_trial_and_ends_trials_on_the_way_back(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0034")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO suggestions (kind, dedupe_key, title, why, proposal, evidence, status,"
            " created_ms, decided_ms) VALUES ('calibration', 'stream:1', 't', 'w', '{}', '{}',"
            " 'accepted', 7, 8)"
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        # A decision from before was the owner's, which an empty value is read as.
        assert conn.execute(
            "SELECT decided_by, trial_until_ms, trial_ended_ms, trial_end FROM suggestions"
        ).fetchall() == [(None, None, None, None)]
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms) VALUES ('docker_local', 'nas',"
            " '{}', 1)"
        )
        for name, origin in (("app", "trial"), ("db", "owner")):
            conn.execute(
                "INSERT INTO streams (source_id, key, name, container_id, image, image_id,"
                " created_ms, log_driver, status, restart_count, restart_samples, first_seen_ms,"
                " last_listed_ms, pin, pin_origin) VALUES (1, ?, ?, 'c', 'i', 'd', 1, 'json-file',"
                " 'running', 0, '[]', 1, 1, 'digest', ?)",
                (f"name:{name}", name, origin),
            )
        for stream_id, origin in ((1, "trial"), (2, "owner")):
            conn.execute(
                "INSERT INTO quiet_hours (stream_id, weekdays, start_minute, minutes, created_ms,"
                " origin) VALUES (?, 127, 60, 120, 1, ?)",
                (stream_id, origin),
            )
        conn.execute(
            "UPDATE suggestions SET decided_by = 'panoptes', trial_until_ms = 99 WHERE id = 1"
        )
    command.downgrade(_config(db, KEY), "0034")
    with closing(sqlite3.connect(db)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(suggestions)")}
        assert not columns & {"decided_by", "trial_until_ms", "trial_ended_ms", "trial_end"}
        # What was on trial stays, as a suggestion the owner accepted.
        assert conn.execute("SELECT name, pin_origin FROM streams ORDER BY id").fetchall() == [
            ("app", "suggestion"),
            ("db", "owner"),
        ]
        assert conn.execute("SELECT origin FROM quiet_hours ORDER BY id").fetchall() == [
            ("suggestion",),
            ("owner",),
        ]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0036_adds_the_counts_of_what_a_fact_and_quiet_hours_did(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0035")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO facts (text, created_ms, origin, counted_from_ms)"
            " VALUES ('Backups run nightly.', 1, 'owner', 1)"
        )
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms) VALUES ('docker_local', 'nas',"
            " '{}', 1)"
        )
        conn.execute(
            "INSERT INTO quiet_hours (source_id, weekdays, start_minute, minutes, created_ms,"
            " origin) VALUES (1, 127, 60, 120, 1, 'owner')"
        )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        # Nothing counted them before, so both read as none.
        assert conn.execute("SELECT uses FROM facts").fetchall() == [(0,)]
        assert conn.execute("SELECT held, stopped FROM quiet_hours").fetchall() == [(0, 0)]
    command.downgrade(_config(db, KEY), "0035")
    with closing(sqlite3.connect(db)) as conn:
        assert "uses" not in {row[1] for row in conn.execute("PRAGMA table_info(facts)")}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(quiet_hours)")}
        assert not columns & {"held", "stopped"}
        assert conn.execute("SELECT text FROM facts").fetchall() == [("Backups run nightly.",)]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0037_adds_the_spot_checks_and_downgrading_removes_them(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0036")
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(spot_checks)")]
        assert columns == [
            "id",
            "week",
            "issue_id",
            "created_ms",
            "told_ms",
            "answer",
            "answered_ms",
        ]
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(spot_checks)")}
        assert {"ix_spot_checks_week", "ix_spot_checks_issue_id"} <= indexes
    command.downgrade(_config(db, KEY), "0036")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "spot_checks" not in tables and "ix_spot_checks_week" not in tables
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0038_adds_conversations_with_one_subject_each(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0037")
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO sources (name, kind, config, enabled, created_ms)"
            " VALUES ('alpha', 'docker', '{}', 1, 1)"
        )
        insert = (
            "INSERT INTO conversations (source_id, topic_key, issue_id, member_ids, data,"
            " privacy, hidden, model, created_ms, updated_ms)"
            " VALUES (?, ?, NULL, '[]', '{}', 'standard', '{}', 'm', 1, 1)"
        )
        conn.execute(insert, (1, "disk full"))
        # A source without a topic, or neither subject, is not a subject.
        for values in ((1, None), (None, None)):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(insert, values)
        conn.execute(
            "INSERT INTO conversation_turns (conversation_id, role, text, at_ms)"
            " VALUES (1, 'owner', 'Why?', 1)"
        )
        conn.execute("DELETE FROM sources")
        assert conn.execute("SELECT count(*) FROM conversation_turns").fetchone() == (0,)
        conn.commit()
    command.downgrade(_config(db, KEY), "0037")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert not {"conversations", "conversation_turns"} & tables
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0043_counts_an_observation_s_episodes_and_opens_the_one_going_on(
    tmp_path: Path,
) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0042")
    insert = (
        "INSERT INTO issues (source_id, kind, key, title, status, first_seen_ms, last_seen_ms,"
        " count, episode_started_ms, returns) VALUES (1, ?, ?, 'T', ?, 1, 90, ?, 50, '[]')"
    )
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (kind, name, config, created_ms) VALUES ('docker', 'a', '{}', 1)"
        )
        # Seen on 1187 passes, back twice; resolved after one return; a kill each time; a log.
        conn.execute(insert, ("observation", "obs:device_offline:d1", "open", 1187))
        conn.execute(insert, ("observation", "obs:unhealthy", "resolved", 40))
        conn.execute(insert, ("observation", "obs:oom_killed", "open", 3))
        conn.execute(insert, ("log", "fp", "open", 500))
        for issue_id in (1, 1, 2):
            conn.execute(
                "INSERT INTO issue_events (issue_id, at_ms, type, detail)"
                " VALUES (?, 50, 'returned', '{}')",
                (issue_id,),
            )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count FROM issues ORDER BY id").fetchall() == [
            (3,),
            (2,),
            (3,),
            (500,),
        ]
        assert conn.execute(
            "SELECT issue_id, started_ms, last_seen_ms, open FROM observation_spells"
        ).fetchall() == [(1, 50, 90, 1)]
    command.downgrade(_config(db, KEY), "0042")
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "observation_spells" not in tables
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0044_indexes_the_times_the_timeline_reads(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0043")
    upgrade_to_head(db, KEY)

    def indexes() -> set[str]:
        with closing(sqlite3.connect(db)) as conn:
            return {
                row[1]
                for table in ("issue_events", "stream_changes")
                for row in conn.execute(f"PRAGMA index_list({table})")
            }

    assert {"ix_issue_events_at_ms", "ix_stream_changes_at_ms"} <= indexes()
    command.downgrade(_config(db, KEY), "0043")
    assert not {"ix_issue_events_at_ms", "ix_stream_changes_at_ms"} & indexes()
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0045_adds_watches_and_takes_them_away(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0044")
    upgrade_to_head(db, KEY)

    def tables() -> set[str]:
        with closing(sqlite3.connect(db)) as conn:
            return {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}

    assert {"watches", "ix_watches_lower_topic"} <= tables()
    command.downgrade(_config(db, KEY), "0044")
    assert not {"watches", "ix_watches_lower_topic"} & tables()
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0046_keeps_why_a_watch_queued_an_alert(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0045")
    upgrade_to_head(db, KEY)

    def columns() -> set[str]:
        with closing(sqlite3.connect(db)) as conn:
            return {row[1] for row in conn.execute("PRAGMA table_info(alert_queue)")}

    assert "why" in columns()
    command.downgrade(_config(db, KEY), "0045")
    assert "why" not in columns()
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0047_adds_fixes_and_takes_them_away(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0046")
    upgrade_to_head(db, KEY)

    def tables() -> set[str]:
        with closing(sqlite3.connect(db)) as conn:
            return {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}

    assert "fixes" in tables()
    command.downgrade(_config(db, KEY), "0046")
    assert "fixes" not in tables()
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0048_keeps_when_a_source_s_checks_were_read(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0047")
    upgrade_to_head(db, KEY)

    def columns() -> set[str]:
        with closing(sqlite3.connect(db)) as conn:
            return {row[1] for row in conn.execute("PRAGMA table_info(sources)")}

    assert "last_checked_ms" in columns()
    command.downgrade(_config(db, KEY), "0047")
    assert "last_checked_ms" not in columns()
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"


def test_migration_0049_adds_drops_and_takes_them_away_with_their_stories(tmp_path: Path) -> None:
    db = tmp_path / "panoptes.db"
    upgrade_to(db, "0048")
    upgrade_to_head(db, KEY)

    def tables() -> set[str]:
        with closing(sqlite3.connect(db)) as conn:
            return {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}

    assert {"network_drops", "network_drop_hosts"} <= tables()
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO stories (id, began_ms, created_ms) VALUES (1, 1, 1), (2, 2, 2)")
        conn.execute("INSERT INTO network_drops (since_ms, start_ms, story_id) VALUES (1, 1, 1)")
    command.downgrade(_config(db, KEY), "0048")
    assert not {"network_drops", "network_drop_hosts"} & tables()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT id FROM stories").fetchall() == [(2,)]
    upgrade_to_head(db, KEY)
    assert current_revision(db) == "0049"
