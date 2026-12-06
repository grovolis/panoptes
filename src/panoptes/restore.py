"""Putting a copy of the database back in place of the hub's, with the hub stopped.

The copy is made ready beside the database first: copied, checked, and cleared of every grant for
programs, their tokens and the open proposals their assistants made, since a copy can hold grants
the owner has revoked since. Only then are the current files moved aside and the copy put in their
place, so that a refusal or a failure on the way leaves the hub's files as they were. Nothing here
migrates the copy, so that a copy made before an upgrade can be restored for the older version.
"""

import contextlib
import errno
import json
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from panoptes import process
from panoptes.backup import backup_dir
from panoptes.config import Settings
from panoptes.db.migrate import known_revisions, stored_revision
from panoptes.errors import StartupError
from panoptes.preflight import LockHeld, take_hub_lock
from panoptes.store.grants import EPOCH_KEY, Rotation, new_epoch
from panoptes.store.oauth_clients import REGISTRATION_KEY
from panoptes.store.pipeline import LEASE_KEY

# The database and the files SQLite keeps beside it, which belong with it.
DATABASE_FILES = ("panoptes.db", "panoptes.db-wal", "panoptes.db-shm", "panoptes.db-journal")
INCOMING = "panoptes.db.restoring"
RUNNING = (
    "The hub is running. Stop it first with docker compose stop panoptes, then run the restore "
    "with docker compose run --rm --no-deps --user 10001:10001 panoptes restore <copy>."
)
NO_LOCKS = (
    "The data directory cannot be locked ({reason}), so a running hub cannot be told from a "
    "stopped one. Stop the hub and restore the copy by hand, as docs/backups.md describes."
)
LEASE_HELD = (
    "A pass holds the run lease until {until}: one cut short, panoptes run-once, or a hub older "
    "than this version. Stop any that runs, or wait until then, and run the restore again."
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
    lock = _lock(settings.data_dir)
    try:
        return _restore(settings, given, now_ms)
    finally:
        os.close(lock)


def _lock(data_dir: Path) -> int:
    # The hub holds it for as long as it runs, from whichever container shares the volume.
    try:
        return take_hub_lock(data_dir)
    except LockHeld:
        raise RestoreRefused(RUNNING) from None
    except OSError as error:
        raise RestoreRefused(NO_LOCKS.format(reason=_reason(error))) from None


def _restore(settings: Settings, given: str, now_ms: int) -> Restored:
    database = settings.database_path
    copy = _find(database, given)
    _refuse_while_leased(database, now_ms)
    incoming = database.with_name(INCOMING)
    rotation = Rotation(settings.data_dir)
    moved = _Moved()
    try:
        # Whatever a restore cut short left behind, so that nothing of it is mistaken for the copy.
        _remove_incoming(incoming)
        _copy(copy, incoming)
        _check(incoming, given)
        ended = _clear(incoming, rotation, now_ms)
        _move_aside(database, now_ms, moved)
        try:
            os.replace(incoming, database)
        except OSError as error:
            raise RestoreRefused(
                f"The copy could not be put in place ({_reason(error)}); the database is as it was."
            ) from None
    except BaseException:
        moved.put_back()
        _remove_incoming(incoming)
        rotation.discard()
        raise
    rotation.settle()
    return Restored(copy=copy, aside=moved.folder, grants_ended=ended)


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


def _refuse_while_leased(database: Path, now_ms: int) -> None:
    # The lock says no hub of this version runs; a lease still held is a pass of something else.
    until = _lease_held(database, now_ms)
    if until is not None:
        stamp = datetime.fromtimestamp(until / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")
        raise RestoreRefused(LEASE_HELD.format(until=stamp))


def _lease_held(database: Path, now_ms: int) -> int | None:
    """When the run lease runs out, while a process that may still be running holds it."""
    if not database.is_file():
        return None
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
        return None
    if row is None:
        return None
    try:
        owner = json.loads(row[0])
    except ValueError, TypeError, RecursionError:
        return None
    if not isinstance(owner, dict):
        return None
    expires = owner.get("expires_ms")
    if not isinstance(expires, int) or expires <= now_ms:
        return None
    # A pass of a process that has ended on this machine, as a hub killed mid-pass leaves.
    if process.same_place(owner, process.identity()) and process.has_gone(owner):
        return None
    return expires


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
                "SELECT count(*) FROM grants WHERE revoked_ms IS NULL AND expires_ms > ? "
                "AND (idle_expires_ms IS NULL OR idle_expires_ms > ?)",
                (now_ms, now_ms),
            ).fetchone()[0]
            connection.execute(
                "DELETE FROM suggestions WHERE status = 'open' AND grant_id IS NOT NULL"
            )
            connection.execute("DELETE FROM grant_tokens")
            # Codes first, which refer to grants; connector and registered clients too, so that one
            # removed after the copy was made does not come back with it.
            for table in ("oauth_codes", "oauth_clients"):
                if table in tables:
                    connection.execute(f"DELETE FROM {table}")  # noqa: S608  (a fixed name)
            connection.execute("DELETE FROM grants")
        # Taken by a pass running as the copy was made, which is not running now; and
        # registration, off after a restore, so that a copy made while it was on does not open
        # it again unseen.
        connection.execute(
            "DELETE FROM settings WHERE key IN (?, ?)", (LEASE_KEY, REGISTRATION_KEY)
        )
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


@dataclass
class _Moved:
    """What a restore moved aside, so that a failure puts back exactly that and nothing else."""

    folder: Path | None = None
    files: list[Path] = field(default_factory=list)

    def put_back(self) -> None:
        if self.folder is None:
            return
        for path in self.files:
            with contextlib.suppress(OSError):
                os.replace(self.folder / path.name, path)
        with contextlib.suppress(OSError):
            self.folder.rmdir()


def _move_aside(database: Path, now_ms: int, moved: _Moved) -> None:
    present = [
        database.with_name(name) for name in DATABASE_FILES if database.with_name(name).exists()
    ]
    if not present:
        return
    stamp = datetime.fromtimestamp(now_ms / 1000, UTC).strftime("%Y%m%dT%H%M%SZ")
    try:
        moved.folder = _new_folder(database.with_name(f"before-restore-{stamp}"))
        for path in present:
            os.replace(path, moved.folder / path.name)
            moved.files.append(path)
    except OSError as error:
        raise RestoreRefused(
            f"The database could not be moved aside ({_reason(error)}); it is as it was."
        ) from None


def _new_folder(wanted: Path) -> Path:
    # A folder of its own each time, so that a second restore never touches the first's, even in
    # the same second.
    for n in range(1, 1000):
        folder = wanted if n == 1 else wanted.with_name(f"{wanted.name}-{n}")
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return folder
    raise FileExistsError(errno.EEXIST, "Too many folders of earlier restores")


def _remove_incoming(incoming: Path) -> None:
    for name in (incoming.name, *(f"{incoming.name}-{end}" for end in ("journal", "wal", "shm"))):
        with contextlib.suppress(OSError):
            incoming.with_name(name).unlink(missing_ok=True)


def _reason(error: OSError) -> str:
    # strerror is the system's phrase alone; str(error) would add the path.
    return (error.strerror or type(error).__name__).lower()
