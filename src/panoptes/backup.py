import contextlib
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

BACKUP_DIR = "backups"
KEEP = {"nightly": 7, "premigrate": 3}

type Kind = Literal["nightly", "premigrate"]

_PARTIAL = ".partial"
_NIGHTLY = re.compile(r"panoptes-nightly-(\d{4}-\d{2}-\d{2})-r([0-9A-Za-z]+)\.db")
_PREMIGRATE = re.compile(r"panoptes-premigrate-(\d{8}T\d{6}Z)-r([0-9A-Za-z]+)-to-r[0-9A-Za-z]+\.db")
_QUICK_CHECK = "PRAGMA quick_check"
UNREADABLE = "the database could not be read"

# By primary result code, since SQLite's own messages are for developers and the class alone says
# little to an owner reading why the hub would not start.
_SQLITE_REASONS = {
    sqlite3.SQLITE_FULL: "the disk is full",
    sqlite3.SQLITE_CANTOPEN: "the copy could not be created",
    sqlite3.SQLITE_IOERR: "an input or output error",
    sqlite3.SQLITE_READONLY: "the folder is read-only",
    sqlite3.SQLITE_PERM: "permission denied",
    sqlite3.SQLITE_NOTADB: UNREADABLE,
    sqlite3.SQLITE_CORRUPT: UNREADABLE,
    sqlite3.SQLITE_BUSY: "the database was busy",
}


@dataclass(frozen=True)
class Backup:
    path: Path
    kind: Kind
    revision: str
    made_ms: int


class BackupFailed(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def backup_dir(database_path: Path) -> Path:
    return database_path.parent / BACKUP_DIR


def nightly_name(day: date, revision: str) -> str:
    return f"panoptes-nightly-{day.isoformat()}-r{revision}.db"


def premigrate_name(at: datetime, old: str, new: str) -> str:
    stamp = at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"panoptes-premigrate-{stamp}-r{old}-to-r{new}.db"


def _reason(error: OSError | sqlite3.Error) -> str:
    if isinstance(error, OSError):
        # strerror is the system's phrase alone; str(error) would add the path.
        return (error.strerror or "a file system error").lower()
    code = getattr(error, "sqlite_errorcode", None)
    if isinstance(code, int) and (code & 0xFF) in _SQLITE_REASONS:
        return _SQLITE_REASONS[code & 0xFF]
    return error.__class__.__name__


def _check(copy: Path) -> None:
    connection = sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = connection.execute(_QUICK_CHECK).fetchone()
    finally:
        connection.close()
    if row != ("ok",):
        raise BackupFailed("the copy did not pass its check")


def write_backup(database_path: Path, name: str) -> Path:
    directory = backup_dir(database_path)
    final = directory / name
    partial = directory / f"{name}{_PARTIAL}"
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        # mkdir leaves an existing folder's mode as it was, and a copy holds all the database does.
        os.chmod(directory, 0o700)
        partial.unlink(missing_ok=True)
        # Read-only, so that the copy never writes to the database, and VACUUM INTO reads one
        # snapshot, so that a transaction another connection holds open is left out whole.
        source = sqlite3.connect(f"{database_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            source.execute("VACUUM INTO ?", (str(partial),))
        finally:
            source.close()
        _check(partial)
        os.chmod(partial, 0o600)
        os.replace(partial, final)
    except (OSError, sqlite3.Error) as error:
        _discard(partial)
        raise BackupFailed(_reason(error)) from None
    except BackupFailed:
        _discard(partial)
        raise
    return final


def _discard(partial: Path) -> None:
    with contextlib.suppress(OSError):
        partial.unlink(missing_ok=True)


def _parse(path: Path) -> tuple[Kind, str] | None:
    if match := _NIGHTLY.fullmatch(path.name):
        try:
            date.fromisoformat(match[1])
        except ValueError:
            return None
        return "nightly", match[2]
    if match := _PREMIGRATE.fullmatch(path.name):
        try:
            datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
        except ValueError:
            return None
        return "premigrate", match[2]
    return None


def _entries(database_path: Path) -> list[Path]:
    try:
        return list(backup_dir(database_path).iterdir())
    except OSError:
        return []


def list_backups(database_path: Path) -> list[Backup]:
    found: list[Backup] = []
    for path in _entries(database_path):
        parsed = _parse(path)
        if parsed is None or not path.is_file():
            continue
        try:
            made_ns = path.stat().st_mtime_ns
        except OSError:
            continue
        kind, revision = parsed
        found.append(Backup(path, kind, revision, made_ns // 1_000_000))
    return sorted(found, key=lambda backup: (backup.made_ms, backup.path.name), reverse=True)


def prune_backups(database_path: Path) -> int:
    entries = _entries(database_path)
    doomed = [path for path in entries if path.name.endswith(_PARTIAL)]
    for kind, keep in KEEP.items():
        # By name rather than by time, since each name carries when its copy was made and a
        # restored or copied file keeps neither its mtime nor its place.
        names = sorted(
            (
                path
                for path in entries
                if (parsed := _parse(path)) and parsed[0] == kind and path.is_file()
            ),
            key=lambda path: path.name,
            reverse=True,
        )
        doomed.extend(names[keep:])
    removed = 0
    for path in doomed:
        try:
            path.unlink()
        except OSError:
            continue
        removed += 1
    return removed
