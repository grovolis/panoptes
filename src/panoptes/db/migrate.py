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


def stored_revision(database_path: Path) -> str | None:
    if not database_path.exists():
        return None
    connection = _open_read_only(database_path)
    # Only a database with no revision table is fresh. Any other error, a lock or a failed read
    # among them, is raised, since taking an old database as fresh would skip the copy made
    # before an upgrade.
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
        if stored is not None and stored != head:
            _copy_before_upgrade(database_path, stored, head)
        command.upgrade(config, "head")
    except (sqlite3.DatabaseError, SQLAlchemyError) as error:
        raise StartupError(
            f"Database at {database_path} could not be migrated ({error.__class__.__name__}). "
            "Check that it is a Panoptes database and is not locked by another process."
        ) from error


def _copy_before_upgrade(database_path: Path, stored: str, head: str) -> None:
    # Taken here rather than by the callers, so that nothing can migrate without it.
    try:
        write_backup(database_path, premigrate_name(datetime.now(UTC), stored, head))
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
    prune_backups(database_path)
