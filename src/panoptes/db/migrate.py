import contextlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import URL
from sqlalchemy.exc import SQLAlchemyError

import panoptes
from panoptes.backup import (
    UNREADABLE,
    BackupFailed,
    backup_dir,
    list_backups,
    premigrate_name,
    prune_backups,
    write_backup,
)
from panoptes.errors import StartupError

_MIGRATIONS = Path(__file__).parent / "migrations"


def _bare_config() -> Config:
    config = Config()
    # The value passes through ConfigParser, where a percent sign starts an interpolation.
    config.set_main_option("script_location", str(_MIGRATIONS).replace("%", "%%"))
    return config


def _config(database_path: Path, secret_key: bytes) -> Config:
    config = _bare_config()
    config.attributes["url"] = URL.create("sqlite", database=str(database_path))
    # For the migrations that seal or open a secret.
    config.attributes["secret_key"] = secret_key
    return config


def head_revision() -> str:
    # The migrations are one line, so there is exactly one head.
    return str(ScriptDirectory.from_config(_bare_config()).get_current_head())


def _open_read_only(database_path: Path) -> sqlite3.Connection:
    # Read-only, so that refusing a database leaves it exactly as it was found.
    return sqlite3.connect(f"{database_path.resolve().as_uri()}?mode=ro", uri=True)


def _read_revision(database_path: Path) -> str | None:
    connection = _open_read_only(database_path)
    try:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'"
        ).fetchone()
        if table is None:
            return None
        row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    finally:
        connection.close()
    return None if row is None else str(row[0])


def _roll_back_journal(database_path: Path) -> None:
    # Any read on a read-write connection rolls a hot journal back, which is what SQLite would
    # do on the hub's own first open; the database is left as it was before the killed write.
    connection = sqlite3.connect(database_path)
    try:
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
    finally:
        connection.close()


def stored_revision(database_path: Path) -> str | None:
    if not database_path.exists():
        return None
    # Only a database with no revision table is fresh. Any other error, a lock or a failed read
    # among them, is raised, since taking an old database as fresh would skip the copy made
    # before an upgrade.
    try:
        return _read_revision(database_path)
    except sqlite3.OperationalError as error:
        # A write killed in rollback-journal mode, as a restored copy runs in, leaves a journal
        # that a read-only connection may not roll back; refused, it would be refused forever.
        if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_READONLY_ROLLBACK:
            raise
    _roll_back_journal(database_path)
    return _read_revision(database_path)


def known_revisions() -> set[str]:
    return {
        script.revision for script in ScriptDirectory.from_config(_bare_config()).walk_revisions()
    }


def newer_database(database_path: Path, stored: str, head: str) -> str:
    return (
        f"Database at {database_path} is at schema revision {stored}, which is newer "
        f"than this Panoptes ({panoptes.__version__}, newest revision {head}) knows. "
        "Run the newer image again, or restore the copy made before the upgrade "
        "(see docs/backups.md)."
    )


def upgrade_to_head(database_path: Path, secret_key: bytes) -> None:
    config = _config(database_path, secret_key)
    try:
        stored = stored_revision(database_path)
        scripts = ScriptDirectory.from_config(config)
        head = str(scripts.get_current_head())
        known = {script.revision for script in scripts.walk_revisions()}
        if stored is not None and stored not in known:
            raise StartupError(newer_database(database_path, stored, head))
        copy = None
        if stored is not None and stored != head:
            copy = _copy_before_upgrade(database_path, stored, head)
        try:
            command.upgrade(config, "head")
        except BaseException:
            if copy is not None:
                _drop_repeated_copy(database_path, copy, stored, head)
            raise
        if copy is not None:
            # Only now: a start that fails must never take an older copy with it.
            prune_backups(database_path)
    except (sqlite3.DatabaseError, SQLAlchemyError) as error:
        raise StartupError(
            f"Database at {database_path} could not be migrated ({error.__class__.__name__}). "
            "Check that it is a Panoptes database and is not locked by another process."
        ) from error


def _copy_before_upgrade(database_path: Path, stored: str, head: str) -> Path:
    # Taken here rather than by the callers, so that nothing can migrate without it.
    try:
        copy = write_backup(database_path, premigrate_name(datetime.now(UTC), stored, head))
    except BackupFailed as error:
        # Room or permissions cannot help a database the copy could not read.
        advice = (
            "Check the database file and restore a copy if it is damaged (see docs/backups.md), "
            "then start it again."
            if error.reason == UNREADABLE
            else "Free some space or fix that folder's permissions, then start it again."
        )
        raise StartupError(
            f"Panoptes did not upgrade the database at {database_path}, because the copy it "
            f"makes first could not be written to {backup_dir(database_path)} ({error.reason}). "
            f"{advice}"
        ) from None
    return copy


def _drop_repeated_copy(database_path: Path, copy: Path, stored: str | None, head: str) -> None:
    # A failed upgrade changes nothing, so a copy taken before an earlier attempt at the same
    # upgrade holds the same database; keeping one per attempt would fill the disk under a
    # restart loop.
    if stored is None:
        return
    suffix = f"-r{stored}-to-r{head}.db"
    if any(
        path != copy and path.name.endswith(suffix)
        for path in (backup.path for backup in list_backups(database_path))
    ):
        with contextlib.suppress(OSError):
            copy.unlink()
