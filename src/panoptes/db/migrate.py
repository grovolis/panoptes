import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import URL
from sqlalchemy.exc import SQLAlchemyError

from panoptes.errors import StartupError

_MIGRATIONS = Path(__file__).parent / "migrations"


def _config(database_path: Path, secret_key: bytes) -> Config:
    config = Config()
    # The value passes through ConfigParser, where a percent sign starts an interpolation.
    config.set_main_option("script_location", str(_MIGRATIONS).replace("%", "%%"))
    config.attributes["url"] = URL.create("sqlite", database=str(database_path))
    # For the migrations that seal or open a secret.
    config.attributes["secret_key"] = secret_key
    return config


def _stored_revision(database_path: Path) -> str | None:
    if not database_path.exists():
        return None
    # Read-only, so that refusing a database leaves it exactly as it was found.
    connection = sqlite3.connect(f"{database_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        connection.close()
    return None if row is None else str(row[0])


def upgrade_to_head(database_path: Path, secret_key: bytes) -> None:
    config = _config(database_path, secret_key)
    try:
        stored = _stored_revision(database_path)
        known = {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}
        if stored is not None and stored not in known:
            raise StartupError(
                f"Database at {database_path} was created by a newer Panoptes "
                f"(schema revision {stored}). Upgrade Panoptes or restore a backup."
            )
        command.upgrade(config, "head")
    except (sqlite3.DatabaseError, SQLAlchemyError) as error:
        raise StartupError(
            f"Database at {database_path} could not be migrated ({error.__class__.__name__}). "
            "Check that it is a Panoptes database and is not locked by another process."
        ) from error
