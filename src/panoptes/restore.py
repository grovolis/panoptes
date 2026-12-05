"""Putting a copy of the database back in place of the hub's, with the hub stopped.

The copy is made ready beside the database first: copied, checked, and cleared of every grant for
programs, their tokens and the open proposals their assistants made, since a copy can hold grants
the owner has revoked since. Only then are the current files moved aside and the copy put in their
place, so that a refusal or a failure on the way leaves the hub's files as they were. Nothing here
migrates the copy, so that a copy made before an upgrade can be restored for the older version.
"""

import contextlib
import json
import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from panoptes import process
from panoptes.backup import backup_dir
from panoptes.config import Settings
from panoptes.db.migrate import known_revisions, stored_revision
from panoptes.errors import StartupError
from panoptes.preflight import port_in_use
from panoptes.store.grants import EPOCH_KEY, Rotation, new_epoch
from panoptes.store.pipeline import LEASE_KEY

# The database and the files SQLite keeps beside it, which belong with it.
DATABASE_FILES = ("panoptes.db", "panoptes.db-wal", "panoptes.db-shm", "panoptes.db-journal")
INCOMING = "panoptes.db.restoring"
RUNNING = (
    "The hub is running. Stop it first with docker compose stop panoptes, then run the restore "
    "with docker compose run --rm --no-deps panoptes restore <copy>."
)


class RestoreRefused(StartupError):
    """The copy was not restored, and the hub's files are as they were."""


@dataclass(frozen=True)
class Restored:
    copy: Path
    # Where the files it replaced were moved, if there were any.
    aside: Path | None
    # The grants still live in the copy, which it no longer holds.
    grants_ended: int


def restore_copy(settings: Settings, given: str, *, now_ms: int) -> Restored:
    database = settings.database_path
    copy = _find(database, given)
    _refuse_while_running(settings, now_ms)
    incoming = database.with_name(INCOMING)
    rotation = Rotation(settings.data_dir)
    try:
        _copy(copy, incoming)
        _check(incoming, given)
        ended = _clear(incoming, rotation, now_ms)
        aside = _move_aside(database, now_ms)
    except BaseException:
        _remove_incoming(incoming)
        rotation.discard()
        raise
    try:
        os.replace(incoming, database)
    except OSError as error:
        _put_back(database, aside)
        _remove_incoming(incoming)
        rotation.discard()
        raise RestoreRefused(
            f"The copy could not be put in place ({_reason(error)}); the database is as it was."
        ) from None
    rotation.settle()
    return Restored(copy=copy, aside=aside, grants_ended=ended)


def _find(database: Path, given: str) -> Path:
    path = Path(given)
    candidates = [path]
    # A bare name is looked for among the hub's own copies too, as `ls /data/backups` lists them.
    if path.name == given:
        candidates.append(backup_dir(database) / given)
    for candidate in candidates:
        if candidate.is_file():
            if candidate.resolve() == database.resolve():
                raise RestoreRefused(f"{given} is the database itself, not a copy of it.")
            return candidate
    raise RestoreRefused(f"There is no copy at {' or '.join(str(c) for c in candidates)}.")


def _refuse_while_running(settings: Settings, now_ms: int) -> None:
    # Run with `docker compose exec`, the command shares the running hub's port.
    try:
        if port_in_use(settings.host, settings.port):
            raise RestoreRefused(RUNNING)
    except OSError:
        pass
    # Run beside it in another container, it sees the run lease a pass holds.
    if _lease_held(settings.database_path, now_ms):
        raise RestoreRefused(RUNNING)


def _lease_held(database: Path, now_ms: int) -> bool:
    if not database.is_file():
        return False
    try:
        connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
        try:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = ?", (LEASE_KEY,)
            ).fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        # A damaged database is a reason to restore, and no hub can be running a pass on it.
        return False
    if row is None:
        return False
    try:
        owner = json.loads(row[0])
    except ValueError, TypeError, RecursionError:
        return False
    if not isinstance(owner, dict):
        return False
    expires = owner.get("expires_ms")
    if not isinstance(expires, int) or expires <= now_ms:
        return False
    # A pass of a process that has ended on this machine, as a hub killed mid-pass leaves.
    return not (process.same_place(owner, process.identity()) and process.has_gone(owner))


def _copy(copy: Path, incoming: Path) -> None:
    try:
        shutil.copyfile(copy, incoming)
        os.chmod(incoming, 0o600)
    except OSError as error:
        raise RestoreRefused(f"{copy} could not be copied ({_reason(error)}).") from None


def _check(incoming: Path, given: str) -> None:
    not_ours = RestoreRefused(f"{given} is not a Panoptes database, or it is damaged.")
    try:
        revision = stored_revision(incoming)
        connection = sqlite3.connect(incoming)
        try:
            checked = connection.execute("PRAGMA quick_check").fetchone()
        finally:
            connection.close()
    except sqlite3.DatabaseError:
        raise not_ours from None
    if revision is None or checked != ("ok",):
        raise not_ours
    if revision not in known_revisions():
        raise RestoreRefused(
            f"{given} was made by a newer Panoptes (schema revision {revision}); restore it with "
            "that version's image."
        )


def _clear(incoming: Path, rotation: Rotation, now_ms: int) -> int:
    connection = sqlite3.connect(incoming, isolation_level=None)
    try:
        # So that what refers to a grant keeps its row without it, as the schema says.
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
        ended = 0
        # A copy made before grants has none to clear.
        if "grants" in tables:
            ended = connection.execute(
                "SELECT count(*) FROM grants WHERE revoked_ms IS NULL"
            ).fetchone()[0]
            connection.execute(
                "DELETE FROM suggestions WHERE status = 'open' AND grant_id IS NOT NULL"
            )
            connection.execute("DELETE FROM grant_tokens")
            connection.execute("DELETE FROM grants")
        # Taken by a pass running as the copy was made, which is not running now.
        connection.execute("DELETE FROM settings WHERE key = ?", (LEASE_KEY,))
        epoch = new_epoch()
        connection.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (EPOCH_KEY, json.dumps(epoch)),
        )
        rotation.stage(epoch)
        connection.execute("COMMIT")
        # One file to put in place, whatever mode the copy was in; the hub sets its own.
        connection.execute("PRAGMA journal_mode = DELETE")
    except sqlite3.DatabaseError as error:
        raise RestoreRefused(
            f"The copy could not be made ready ({error.__class__.__name__}); the database is as "
            "it was."
        ) from None
    finally:
        connection.close()
    return int(ended)


def _move_aside(database: Path, now_ms: int) -> Path | None:
    present = [
        database.with_name(name) for name in DATABASE_FILES if database.with_name(name).exists()
    ]
    if not present:
        return None
    stamp = datetime.fromtimestamp(now_ms / 1000, UTC).strftime("%Y%m%dT%H%M%SZ")
    aside = database.with_name(f"before-restore-{stamp}")
    try:
        # A folder of its own each time, so that a second restore never overwrites the first's.
        aside.mkdir(mode=0o700)
        for path in present:
            os.replace(path, aside / path.name)
    except OSError as error:
        _put_back(database, aside if aside.is_dir() else None)
        raise RestoreRefused(
            f"The database could not be moved aside ({_reason(error)}); it is as it was."
        ) from None
    return aside


def _put_back(database: Path, aside: Path | None) -> None:
    if aside is None:
        return
    for name in DATABASE_FILES:
        with contextlib.suppress(OSError):
            if (aside / name).exists():
                os.replace(aside / name, database.with_name(name))
    with contextlib.suppress(OSError):
        aside.rmdir()


def _remove_incoming(incoming: Path) -> None:
    for name in (incoming.name, f"{incoming.name}-journal"):
        with contextlib.suppress(OSError):
            incoming.with_name(name).unlink(missing_ok=True)


def _reason(error: OSError) -> str:
    # strerror is the system's phrase alone; str(error) would add the path.
    return (error.strerror or type(error).__name__).lower()
