"""`panoptes restore`: a copy of the database put back in place of the hub's, with the hub stopped,
and every grant, its tokens and its assistant's open proposals ended before the hub serves again."""

import asyncio
import errno
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import AsyncEngine
from test_hub_lock import held_elsewhere, is_held

from accounts import KEY, SECRET_KEY
from panoptes import process
from panoptes import restore as restoring
from panoptes.auth.grants import Scope
from panoptes.backup import backup_dir, nightly_name, write_backup
from panoptes.cli import main
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.db.engine import create_engine
from panoptes.db.migrate import _config
from panoptes.preflight import HUB_LOCK
from panoptes.restore import Restored, RestoreRefused, restore_copy
from panoptes.store.grants import (
    EPOCH_FILE,
    EPOCH_KEY,
    Rotation,
    check_epoch,
    create_token_grant,
)
from panoptes.store.pipeline import LEASE_KEY, take_lease

T = 1_800_000_000_000
DAY = 86_400_000
# Before the clock the command reads, so that the lease in the copy has run out by it.
PAST = 1_000_000_000_000
COPY = nightly_name(date(2027, 1, 14), "0028")


@pytest.fixture
def hub(settings: Settings) -> Settings:
    return settings


async def add_grant(engine: AsyncEngine, name: str) -> int:
    async with engine.begin() as conn:
        grant, _ = await create_token_grant(
            conn,
            name=name,
            scopes=frozenset({Scope.READ}),
            privacy="standard",
            audience="lan",
            expires_ms=T + 30 * DAY,
            now_ms=T,
        )
    return grant.id


async def add_suggestion(
    engine: AsyncEngine, key: str, *, status: str = "open", grant_id: int | None = None
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.suggestions).values(
                kind="test",
                dedupe_key=key,
                title=key,
                why="synthetic",
                proposal={},
                evidence={},
                status=status,
                created_ms=T,
                grant_id=grant_id,
            )
        )


async def add_setting(engine: AsyncEngine, key: str, value: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(schema.settings).values(key=key, value=value))


def rows(database: Path, query: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(database)) as conn:
        return conn.execute(query).fetchall()


def setting(database: Path, key: str) -> Any:
    with closing(sqlite3.connect(database)) as conn:
        found = conn.execute(
            "SELECT json_extract(value, '$') FROM settings WHERE key = ?", (key,)
        ).fetchone()
    return None if found is None else found[0]


@pytest.fixture
async def copied(engine: AsyncEngine, settings: Settings) -> Path:
    """A hub whose nightly copy holds two grants and their proposals, and that went on after it."""
    await check_epoch(engine, settings.data_dir, T)
    laptop = await add_grant(engine, "Laptop agent")
    desktop = await add_grant(engine, "Desktop agent")
    await add_suggestion(engine, "proposed", grant_id=laptop)
    await add_suggestion(engine, "accepted", status="accepted", grant_id=desktop)
    await add_suggestion(engine, "the hub's own")
    async with engine.begin() as conn:
        # A pass was running as the copy was made.
        await take_lease(conn, "a pass long gone", T, PAST, {"pid": 1})
    copy = write_backup(settings.database_path, COPY)
    await add_setting(engine, "test.after_the_copy", True)
    await add_grant(engine, "Made after the copy")
    await engine.dispose()
    return copy


async def test_restore_puts_the_copy_in_place_and_keeps_the_current_files_aside(
    copied: Path, hub: Settings
) -> None:
    database = hub.database_path
    before = names_in(hub.data_dir)
    restored = restore_copy(hub, str(copied), now_ms=T + DAY)
    assert restored == Restored(copy=copied, aside=restored.aside, grants_ended=2)
    assert setting(database, "test.after_the_copy") is None
    assert stat.S_IMODE(database.stat().st_mode) == 0o600
    assert restored.aside is not None and restored.aside.parent == hub.data_dir
    assert restored.aside.name.startswith("before-restore-")
    assert stat.S_IMODE(restored.aside.stat().st_mode) == 0o700
    # The database's companions go with it, however many reading it has left beside it.
    assert names_in(restored.aside) == {"panoptes.db"} and "panoptes.db" in before
    assert {p.name for p in restored.aside.iterdir()} <= set(restoring.DATABASE_FILES)
    assert setting(restored.aside / "panoptes.db", "test.after_the_copy") == 1
    # Nothing of the restore is left beside the database, and the copy is as it was.
    assert sorted(p.name for p in hub.data_dir.glob("panoptes.db*")) == ["panoptes.db"]
    assert rows(copied, "SELECT count(*) FROM grants") == [(2,)]


async def test_restore_ends_every_grant_and_its_assistants_open_proposals(
    copied: Path, hub: Settings
) -> None:
    restore_copy(hub, str(copied), now_ms=T + DAY)
    database = hub.database_path
    assert rows(database, "SELECT count(*) FROM grants") == [(0,)]
    assert rows(database, "SELECT count(*) FROM grant_tokens") == [(0,)]
    kept = rows(database, "SELECT dedupe_key, status, grant_id FROM suggestions ORDER BY id")
    # The decided one stays, as history, without the grant that is gone.
    assert kept == [("accepted", "accepted", None), ("the hub's own", "open", None)]
    # The pass that held the lease when the copy was made is not running now.
    assert setting(database, LEASE_KEY) is None


async def test_restore_writes_a_fresh_epoch_that_the_hub_accepts(
    copied: Path, hub: Settings
) -> None:
    old = setting(copied, EPOCH_KEY)
    restore_copy(hub, str(copied), now_ms=T + DAY)
    epoch = setting(hub.database_path, EPOCH_KEY)
    assert epoch is not None and epoch != old
    assert (hub.data_dir / EPOCH_FILE).read_text().strip() == epoch
    assert list(hub.data_dir.glob(f"{EPOCH_FILE}.*")) == []
    engine = create_engine(hub.database_path)
    try:
        assert await check_epoch(engine, hub.data_dir, T + DAY) is None
    finally:
        await engine.dispose()


async def test_restore_finds_a_copy_by_its_name_among_the_backups(
    copied: Path, hub: Settings
) -> None:
    assert restore_copy(hub, COPY, now_ms=T + DAY).copy == backup_dir(hub.database_path) / COPY


async def test_restore_works_with_no_database_in_place(copied: Path, hub: Settings) -> None:
    for path in hub.data_dir.glob("panoptes.db*"):
        path.unlink()
    restored = restore_copy(hub, COPY, now_ms=T + DAY)
    assert restored.aside is None
    assert rows(hub.database_path, "SELECT count(*) FROM grants") == [(0,)]


async def test_restore_takes_a_copy_made_before_there_were_grants(
    copied: Path, hub: Settings
) -> None:
    # Rolling back to the version before grants restores a copy that has no table for them.
    command.downgrade(_config(copied, KEY), "0027")
    restored = restore_copy(hub, str(copied), now_ms=T + DAY)
    assert restored.grants_ended == 0
    assert rows(hub.database_path, "SELECT version_num FROM alembic_version") == [("0027",)]
    assert setting(hub.database_path, EPOCH_KEY) is not None


def names_in(folder: Path) -> set[str]:
    # Without the companions SQLite makes and removes as the database is read in WAL mode, and
    # the lock, which is left in place once taken.
    return {
        p.name
        for p in folder.iterdir()
        if not p.name.endswith(("-wal", "-shm")) and p.name != HUB_LOCK
    }


def unchanged(hub: Settings, names: set[str]) -> None:
    assert names_in(hub.data_dir) == names
    assert setting(hub.database_path, "test.after_the_copy") == 1


async def test_restore_refuses_while_a_pass_holds_the_run_lease(
    copied: Path, hub: Settings
) -> None:
    engine = create_engine(hub.database_path)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(schema.settings).where(schema.settings.c.key == LEASE_KEY))
            await take_lease(conn, "running", T + DAY, T + DAY + 60_000, process.identity())
    finally:
        await engine.dispose()
    names = names_in(hub.data_dir)
    with pytest.raises(RestoreRefused) as refused:
        restore_copy(hub, COPY, now_ms=T + DAY + 1)
    # No hub holds the lock, so the lease is a pass cut short, or one run without a hub.
    assert str(refused.value) == (
        "A pass holds the run lease until 2027-01-16 08:01 UTC: one cut short, panoptes run-once, "
        "or a hub older than this version. Stop any that runs, or wait until then, and run the "
        "restore again."
    )
    unchanged(hub, names)


async def test_restore_refuses_while_a_hub_holds_the_lock(copied: Path, hub: Settings) -> None:
    names = names_in(hub.data_dir)
    holder = held_elsewhere(hub.data_dir)
    try:
        with pytest.raises(RestoreRefused) as refused:
            restore_copy(hub, COPY, now_ms=T + DAY)
    finally:
        holder.kill()
        holder.wait()
    assert str(refused.value) == restoring.RUNNING
    unchanged(hub, names)


async def test_restore_holds_the_lock_while_it_works_and_lets_it_go(
    copied: Path, hub: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    real_settle = Rotation.settle

    def settle(self: Rotation) -> None:
        seen.append(is_held(hub.data_dir))
        real_settle(self)

    monkeypatch.setattr(Rotation, "settle", settle)
    restore_copy(hub, COPY, now_ms=T + DAY)
    assert seen == [True]
    assert not is_held(hub.data_dir)
    # The lock is the volume's, not the database's, so it is never moved aside.
    assert (hub.data_dir / HUB_LOCK).exists()
    assert not list(hub.data_dir.glob(f"before-restore-*/{HUB_LOCK}"))
    with pytest.raises(RestoreRefused):
        restore_copy(hub, "no-such-copy.db", now_ms=T + DAY)
    assert not is_held(hub.data_dir)


async def test_restore_refuses_on_a_file_system_without_locks(
    copied: Path, hub: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_locks(fd: int, operation: int) -> None:
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    monkeypatch.setattr("panoptes.preflight.fcntl.flock", no_locks)
    names = names_in(hub.data_dir)
    with pytest.raises(RestoreRefused) as refused:
        restore_copy(hub, COPY, now_ms=T + DAY)
    assert str(refused.value) == restoring.NO_LOCKS.format(reason="operation not supported")
    assert "docs/backups.md" in str(refused.value)
    unchanged(hub, names)


def gone_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


@pytest.mark.parametrize("which", ["expired", "its holder has ended"])
async def test_restore_goes_ahead_past_a_lease_no_hub_holds(
    copied: Path, hub: Settings, which: str
) -> None:
    engine = create_engine(hub.database_path)
    owner = process.identity()
    if which == "expired":
        expires = T + DAY - 1
    else:
        owner = {**owner, "pid": gone_pid(), "started": None}
        expires = T + DAY + 60_000
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(schema.settings).where(schema.settings.c.key == LEASE_KEY))
            await take_lease(conn, "gone", T, expires, owner)
    finally:
        await engine.dispose()
    assert restore_copy(hub, COPY, now_ms=T + DAY).grants_ended == 2


async def test_restore_reads_past_a_database_that_cannot_be_read(
    copied: Path, hub: Settings
) -> None:
    # A damaged database is a reason to restore, and holds no lease anyone could read.
    for path in hub.data_dir.glob("panoptes.db*"):
        path.unlink()
    hub.database_path.write_bytes(b"not a database at all, but long enough to be read" * 100)
    restored = restore_copy(hub, COPY, now_ms=T + DAY)
    assert restored.aside is not None
    assert (restored.aside / "panoptes.db").read_bytes().startswith(b"not a database")


def _newer(copy: Path, data_dir: Path) -> str:
    with closing(sqlite3.connect(copy)) as conn, conn:
        conn.execute("UPDATE alembic_version SET version_num = '9999'")
    return str(copy)


def _text(copy: Path, data_dir: Path) -> str:
    path = data_dir / "notes.txt"
    path.write_text("a note, not a database\n" * 200)
    return str(path)


def _bare_sqlite(copy: Path, data_dir: Path) -> str:
    path = data_dir / "other.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE things (id INTEGER)")
    return str(path)


def _missing(copy: Path, data_dir: Path) -> str:
    return "panoptes-nightly-1999-01-01-r0001.db"


def _itself(copy: Path, data_dir: Path) -> str:
    return str(data_dir / "panoptes.db")


def _a_folder(copy: Path, data_dir: Path) -> str:
    return str(data_dir / "backups")


@pytest.mark.parametrize(
    ("given", "says"),
    [
        (_newer, "was made by a newer Panoptes"),
        (_text, "is not a Panoptes database"),
        (_bare_sqlite, "is not a Panoptes database"),
        (_missing, "There is no copy at"),
        (_itself, "is the database itself"),
        (_a_folder, "There is no copy at"),
    ],
)
async def test_restore_refuses_what_is_not_a_copy_it_can_restore(
    copied: Path, hub: Settings, given: Any, says: str
) -> None:
    path = given(copied, hub.data_dir)
    names = names_in(hub.data_dir)
    with pytest.raises(RestoreRefused) as refused:
        restore_copy(hub, path, now_ms=T + DAY)
    assert says in str(refused.value)
    unchanged(hub, names)


async def test_restore_puts_the_files_back_when_the_last_step_fails(
    copied: Path, hub: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = names_in(hub.data_dir)
    real = os.replace

    def failing(source: Any, target: Any) -> None:
        if Path(source).name == restoring.INCOMING:
            raise OSError(28, "No space left on device")
        real(source, target)

    monkeypatch.setattr("panoptes.restore.os.replace", failing)
    with pytest.raises(RestoreRefused) as refused:
        restore_copy(hub, COPY, now_ms=T + DAY)
    assert "no space left on device" in str(refused.value)
    unchanged(hub, names)


async def test_the_restore_command(
    copied: Path, hub: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(hub.data_dir))
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    monkeypatch.setenv("PANOPTES_SECRET_KEY", SECRET_KEY)
    assert await asyncio.to_thread(main, ["restore", COPY]) == 0
    out, err = capsys.readouterr()
    aside = next(hub.data_dir.glob("before-restore-*"))
    assert err == ""
    assert out == (
        f"Restored {copied}.\n"
        f"The database it replaced is in {aside}; delete that folder once the hub works.\n"
        "The 2 grants for programs it held are ended; make new tokens in Settings, Access.\n"
        "Start the hub with the secret key the copy was made under.\n"
    )
    assert await asyncio.to_thread(main, ["restore", "no-such-copy.db"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    looked = hub.data_dir / "backups" / "no-such-copy.db"
    assert err == f"panoptes: error: There is no copy at no-such-copy.db or {looked}.\n"


async def test_the_restore_command_is_in_the_usage(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "restore" in capsys.readouterr().out


async def test_two_restores_in_the_same_second_keep_both_databases_aside(
    copied: Path, hub: Settings
) -> None:
    first = restore_copy(hub, COPY, now_ms=T + DAY)
    engine = create_engine(hub.database_path)
    try:
        await add_setting(engine, "test.between_the_restores", True)
    finally:
        await engine.dispose()
    second = restore_copy(hub, COPY, now_ms=T + DAY + 400)
    assert first.aside is not None and second.aside is not None
    assert second.aside.name == f"{first.aside.name}-2"
    assert setting(first.aside / "panoptes.db", "test.after_the_copy") == 1
    assert setting(second.aside / "panoptes.db", "test.between_the_restores") == 1
    assert setting(hub.database_path, "test.between_the_restores") is None


async def test_restore_counts_only_the_grants_still_live(
    engine: AsyncEngine, settings: Settings, hub: Settings
) -> None:
    await add_grant(engine, "Live")
    async with engine.begin() as conn:
        await create_token_grant(
            conn,
            name="Expired",
            scopes=frozenset({Scope.READ}),
            privacy="standard",
            audience="lan",
            expires_ms=T + 1,
            now_ms=T,
        )
    write_backup(settings.database_path, COPY)
    await engine.dispose()
    assert restore_copy(hub, COPY, now_ms=T + DAY).grants_ended == 1


async def test_restore_clears_what_an_earlier_restore_left_half_done(
    copied: Path, hub: Settings
) -> None:
    for name in ("panoptes.db.restoring", "panoptes.db.restoring-journal"):
        (hub.data_dir / name).write_bytes(b"left by a restore that was cut short")
    restore_copy(hub, COPY, now_ms=T + DAY)
    assert sorted(p.name for p in hub.data_dir.glob("panoptes.db*")) == ["panoptes.db"]


def _copy_fails(monkeypatch: pytest.MonkeyPatch) -> str:
    def full(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("panoptes.restore.shutil.copyfile", full)
    return "could not be copied (no space left on device)"


def _clear_fails(monkeypatch: pytest.MonkeyPatch) -> str:
    real = sqlite3.connect

    class Refusing:
        def __init__(self, connection: sqlite3.Connection) -> None:
            self._connection = connection

        def execute(self, sql: str, *args: Any) -> Any:
            if sql.startswith("DELETE FROM grants"):
                raise sqlite3.OperationalError("disk I/O error")
            return self._connection.execute(sql, *args)

        def close(self) -> None:
            self._connection.close()

    def connect(*args: Any, **kwargs: Any) -> Any:
        connection = real(*args, **kwargs)
        return Refusing(connection) if kwargs.get("isolation_level", "") is None else connection

    monkeypatch.setattr("panoptes.restore.sqlite3.connect", connect)
    return "could not be made ready (OperationalError)"


def _move_fails(monkeypatch: pytest.MonkeyPatch) -> str:
    real = os.replace

    def failing(source: Any, target: Any) -> None:
        # The database goes first and the write-ahead log after it, which fails.
        if Path(source).name == "panoptes.db-wal":
            raise OSError(errno.EACCES, "Permission denied")
        real(source, target)

    monkeypatch.setattr("panoptes.restore.os.replace", failing)
    return "could not be moved aside (permission denied)"


@pytest.mark.parametrize("fails", [_copy_fails, _clear_fails, _move_fails])
async def test_a_restore_that_fails_on_the_way_leaves_everything_as_it_was(
    copied: Path, hub: Settings, monkeypatch: pytest.MonkeyPatch, fails: Any
) -> None:
    (hub.data_dir / "panoptes.db-wal").write_bytes(b"")
    names = names_in(hub.data_dir) | {"panoptes.db-wal"}
    epoch = (hub.data_dir / EPOCH_FILE).read_text()
    says = fails(monkeypatch)
    with pytest.raises(RestoreRefused) as refused:
        restore_copy(hub, COPY, now_ms=T + DAY)
    monkeypatch.undo()
    assert says in str(refused.value)
    # The log is kept here, unlike names_in, so that one moved aside must have come back.
    kept = {p.name for p in hub.data_dir.iterdir() if p.name != HUB_LOCK}
    assert kept - {"panoptes.db-shm"} == names
    assert setting(hub.database_path, "test.after_the_copy") == 1
    # No epoch was staged and left behind, and the one in place is the old one.
    assert (hub.data_dir / EPOCH_FILE).read_text() == epoch
    assert list(hub.data_dir.glob(f"{EPOCH_FILE}.*")) == []


async def test_an_epoch_that_cannot_be_put_in_place_fails_closed_after_a_restore(
    copied: Path, hub: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.replace

    def failing(source: Any, target: Any) -> None:
        if Path(target).name == EPOCH_FILE:
            raise OSError(errno.EACCES, "Permission denied")
        real(source, target)

    monkeypatch.setattr("panoptes.store.grants.os.replace", failing)
    restore_copy(hub, COPY, now_ms=T + DAY)
    monkeypatch.undo()
    assert list(hub.data_dir.glob(f"{EPOCH_FILE}.*")) == []
    # The copy holds no grant, and a start that finds the pair apart writes it afresh.
    engine = create_engine(hub.database_path)
    try:
        assert await check_epoch(engine, hub.data_dir, T + DAY) == 0
        assert await check_epoch(engine, hub.data_dir, T + DAY) is None
    finally:
        await engine.dispose()
