"""The epoch kept in the database and beside it: every revocation that ends a grant turns it, and a
hub that finds the two apart when it starts ends every grant before it serves."""

import logging
import os
import shutil
import stat
from datetime import date
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Owner
from panoptes.auth.grants import Scope
from panoptes.backup import nightly_name, write_backup
from panoptes.config import Settings
from panoptes.db.engine import create_engine
from panoptes.db.schema import settings as settings_table
from panoptes.recovery import reset_password
from panoptes.restore import restore_copy
from panoptes.store import grants as store
from panoptes.store.grants import (
    EPOCH_FILE,
    EPOCH_KEY,
    Grant,
    check_epoch,
    create_token_grant,
    grant_for_bearer,
    list_grants,
    read_epoch,
    revoke,
    revoke_all,
    revoking,
)

T = 1_700_000_000_000
DAY = 86_400_000


async def make(
    engine: AsyncEngine, name: str = "Laptop agent", *, expires_ms: int = T + 30 * DAY
) -> Grant:
    async with engine.begin() as conn:
        grant, _ = await create_token_grant(
            conn,
            name=name,
            scopes=frozenset({Scope.READ}),
            privacy="standard",
            audience="lan",
            expires_ms=expires_ms,
            now_ms=T,
        )
    return grant


def on_disk(data_dir: Path) -> str | None:
    path = data_dir / EPOCH_FILE
    return path.read_text().strip() if path.exists() else None


async def stored(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        return await read_epoch(conn)


async def pair(engine: AsyncEngine, data_dir: Path) -> tuple[str | None, str | None]:
    return await stored(engine), on_disk(data_dir)


async def live(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        return [g.name for g in await list_grants(conn) if g.revoked_ms is None]


def staged(data_dir: Path) -> list[Path]:
    return sorted(data_dir.glob(f"{EPOCH_FILE}.*"))


async def test_a_new_hub_writes_a_fresh_pair_and_says_nothing(
    engine: AsyncEngine, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="panoptes"):
        assert await check_epoch(engine, settings.data_dir, T) == 0
    in_database, beside = await pair(engine, settings.data_dir)
    assert in_database is not None and in_database == beside
    assert len(in_database) == 32
    assert [r for r in caplog.records if r.name.startswith("panoptes")] == []
    assert staged(settings.data_dir) == []
    # Readable by the hub's user alone, like everything else in the data directory.
    assert stat.S_IMODE((settings.data_dir / EPOCH_FILE).stat().st_mode) == 0o600


async def test_a_matching_pair_is_left_as_it_is(engine: AsyncEngine, settings: Settings) -> None:
    await check_epoch(engine, settings.data_dir, T)
    before = await pair(engine, settings.data_dir)
    await make(engine)
    assert await check_epoch(engine, settings.data_dir, T + 1) is None
    assert await pair(engine, settings.data_dir) == before
    assert await live(engine) == ["Laptop agent"]


async def _drop_file(engine: AsyncEngine, data_dir: Path) -> None:
    (data_dir / EPOCH_FILE).unlink()


async def _drop_row(engine: AsyncEngine, data_dir: Path) -> None:
    async with engine.begin() as conn:
        await conn.execute(delete(settings_table).where(settings_table.c.key == EPOCH_KEY))


async def _other_file(engine: AsyncEngine, data_dir: Path) -> None:
    # As when a copy of the database is put back by hand beside the file a later hub wrote.
    (data_dir / EPOCH_FILE).write_text("0" * 32 + "\n")


async def _empty_file(engine: AsyncEngine, data_dir: Path) -> None:
    (data_dir / EPOCH_FILE).write_text("")


@pytest.mark.parametrize("apart", [_drop_file, _drop_row, _other_file, _empty_file])
async def test_a_pair_found_apart_ends_every_grant_and_is_written_afresh(
    engine: AsyncEngine, settings: Settings, caplog: pytest.LogCaptureFixture, apart: object
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    old = await stored(engine)
    await make(engine)
    await make(engine, "Desktop agent")
    assert callable(apart)
    await apart(engine, settings.data_dir)
    with caplog.at_level(logging.DEBUG, logger="panoptes"):
        assert await check_epoch(engine, settings.data_dir, T + 1) == 2
    assert await live(engine) == []
    in_database, beside = await pair(engine, settings.data_dir)
    assert in_database is not None and in_database == beside and in_database != old
    # Told by the hub's start, which knows what the count means; the store says nothing.
    assert [r for r in caplog.records if r.name.startswith("panoptes")] == []
    assert await check_epoch(engine, settings.data_dir, T + 2) is None


async def test_ending_one_grant_turns_the_epoch(engine: AsyncEngine, settings: Settings) -> None:
    await check_epoch(engine, settings.data_dir, T)
    before = await pair(engine, settings.data_dir)
    laptop = await make(engine)
    await make(engine, "Desktop agent")
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await revoke(conn, laptop.id, T + 1, rotation=rotation) is True
    after = await pair(engine, settings.data_dir)
    assert after[0] == after[1] and after != before
    assert staged(settings.data_dir) == []
    # The two still agree, so the next start ends nothing more.
    assert await check_epoch(engine, settings.data_dir, T + 2) is None
    assert await live(engine) == ["Desktop agent"]


async def test_ending_every_grant_turns_the_epoch(engine: AsyncEngine, settings: Settings) -> None:
    await check_epoch(engine, settings.data_dir, T)
    before = await pair(engine, settings.data_dir)
    await make(engine)
    await make(engine, "Desktop agent")
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await revoke_all(conn, T + 1, rotation=rotation) == 2
        # Once a transaction, however many grants it ends.
        assert await revoke_all(conn, T + 1, rotation=rotation) == 0
    after = await pair(engine, settings.data_dir)
    assert after[0] == after[1] and after != before
    assert staged(settings.data_dir) == []


async def test_a_revocation_that_ends_nothing_leaves_the_epoch(
    engine: AsyncEngine, settings: Settings
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    gone = await make(engine)
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        await revoke(conn, gone.id, T + 1, rotation=rotation)
    before = await pair(engine, settings.data_dir)
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await revoke(conn, gone.id, T + 2, rotation=rotation) is False
        assert await revoke(conn, 9999, T + 2, rotation=rotation) is False
        assert await revoke_all(conn, T + 2, rotation=rotation) == 0
    assert await pair(engine, settings.data_dir) == before


async def test_a_revocation_rolled_back_leaves_the_epoch_and_no_file_behind(
    engine: AsyncEngine, settings: Settings
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    before = await pair(engine, settings.data_dir)
    await make(engine)
    with pytest.raises(RuntimeError):
        async with revoking(engine, settings.data_dir) as (conn, rotation):
            await revoke_all(conn, T + 1, rotation=rotation)
            raise RuntimeError
    assert await pair(engine, settings.data_dir) == before
    assert await live(engine) == ["Laptop agent"]
    assert staged(settings.data_dir) == []


async def test_a_rename_cut_off_after_the_commit_fails_closed_at_the_next_start(
    engine: AsyncEngine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    laptop = await make(engine)
    # The process ends between the commit and the rename: the new epoch is in the database and in
    # a file of its own, and the old one is still under the file's name.
    with monkeypatch.context() as patched:
        patched.setattr(store.Rotation, "settle", lambda self: None)
        async with revoking(engine, settings.data_dir) as (conn, rotation):
            await revoke(conn, laptop.id, T + 1, rotation=rotation)
    assert len(staged(settings.data_dir)) == 1
    in_database, beside = await pair(engine, settings.data_dir)
    assert in_database != beside
    await make(engine, "Made since")
    assert await check_epoch(engine, settings.data_dir, T + 2) == 1
    assert await live(engine) == []
    in_database, beside = await pair(engine, settings.data_dir)
    assert in_database == beside
    assert staged(settings.data_dir) == []


async def test_a_file_that_cannot_be_written_never_stops_a_revocation(
    engine: AsyncEngine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    await make(engine)

    def full(*args: object, **kwargs: object) -> object:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr("panoptes.store.grants.tempfile.mkstemp", full)
        async with revoking(engine, settings.data_dir) as (conn, rotation):
            assert await revoke_all(conn, T + 1, rotation=rotation) == 1
    assert await live(engine) == []
    # The file still holds the old epoch, so the next start ends every grant made meanwhile.
    in_database, beside = await pair(engine, settings.data_dir)
    assert in_database != beside
    assert "no space left on device" in caplog.text


async def test_a_rename_that_fails_is_told_and_fails_closed(
    engine: AsyncEngine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    await make(engine)

    def refused(*args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as patched:
        patched.setattr("panoptes.store.grants.os.replace", refused)
        async with revoking(engine, settings.data_dir) as (conn, rotation):
            await revoke_all(conn, T + 1, rotation=rotation)
    assert staged(settings.data_dir) == []
    in_database, beside = await pair(engine, settings.data_dir)
    assert in_database != beside
    assert "permission denied" in caplog.text


async def test_the_hub_checks_the_epoch_before_it_serves(
    app: FastAPI, engine: AsyncEngine, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    # Still in force by the app's own clock, since only those are counted as ended.
    await make(engine, expires_ms=app.state.clock() + 30 * DAY)
    (settings.data_dir / EPOCH_FILE).unlink()
    with caplog.at_level(logging.WARNING, logger="panoptes"):
        async with app.router.lifespan_context(app):
            assert await live(engine) == []
    told = [r.getMessage() for r in caplog.records if "grant" in r.getMessage()]
    assert told == [
        "The database does not match grants.epoch beside it, as after a copy of it is put back "
        "by hand, so its 1 grant for programs was ended."
    ]


async def test_a_new_hub_starts_quietly_with_a_fresh_pair(
    app: FastAPI, engine: AsyncEngine, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="panoptes"):
        async with app.router.lifespan_context(app):
            in_database, beside = await pair(engine, settings.data_dir)
    assert in_database is not None and in_database == beside
    assert not [r for r in caplog.records if "grant" in r.getMessage()]


async def test_the_epoch_row_is_text_in_the_settings_table(
    engine: AsyncEngine, settings: Settings
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    async with engine.connect() as conn:
        value = (
            await conn.execute(
                select(settings_table.c.value).where(settings_table.c.key == EPOCH_KEY)
            )
        ).scalar_one()
    assert value == on_disk(settings.data_dir)


async def token_grant(engine: AsyncEngine) -> str:
    async with engine.begin() as conn:
        _, token = await create_token_grant(
            conn,
            name="Laptop agent",
            scopes=frozenset({Scope.READ}),
            privacy="standard",
            audience="lan",
            expires_ms=T + 30 * DAY,
            now_ms=T,
        )
    return token


async def presented(database: Path, token: str, now_ms: int) -> Grant | None:
    engine = create_engine(database)
    try:
        async with engine.begin() as conn:
            return await grant_for_bearer(conn, token, "lan", now_ms)
    finally:
        await engine.dispose()


async def test_a_token_revoked_after_a_copy_is_refused_once_the_copy_is_put_back_by_hand(
    engine: AsyncEngine, settings: Settings
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    token = await token_grant(engine)
    copy = write_backup(settings.database_path, "by-hand.db")
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        await revoke_all(conn, T + 1, rotation=rotation)
    await engine.dispose()
    for path in settings.data_dir.glob("panoptes.db*"):
        path.unlink()
    shutil.copyfile(copy, settings.database_path)
    # The copy alone would let it in again; the hub's start is what refuses it.
    assert await presented(settings.database_path, token, T + 2) is not None
    restarted = create_engine(settings.database_path)
    try:
        assert await check_epoch(restarted, settings.data_dir, T + 3) == 1
    finally:
        await restarted.dispose()
    assert await presented(settings.database_path, token, T + 4) is None


async def test_a_token_is_refused_after_reset_password(
    engine: AsyncEngine, settings: Settings, account: Owner
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    token = await token_grant(engine)
    await reset_password(
        engine, "another synthetic passphrase", now_ms=T + 1, data_dir=settings.data_dir
    )
    assert await presented(settings.database_path, token, T + 2) is None


async def test_a_token_is_refused_after_a_copy_is_restored(
    engine: AsyncEngine, settings: Settings
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    token = await token_grant(engine)
    write_backup(settings.database_path, nightly_name(date(2023, 11, 14), "0028"))
    await engine.dispose()
    restore_copy(settings, nightly_name(date(2023, 11, 14), "0028"), now_ms=T + 1)
    assert await presented(settings.database_path, token, T + 2) is None


async def test_an_epoch_file_written_only_in_part_is_not_left_behind(
    engine: AsyncEngine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await check_epoch(engine, settings.data_dir, T)
    await make(engine)

    def full(handle: int, *args: object, **kwargs: object) -> object:
        os.close(handle)
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr("panoptes.store.grants.os.fdopen", full)
        async with revoking(engine, settings.data_dir) as (conn, rotation):
            await revoke_all(conn, T + 1, rotation=rotation)
    assert staged(settings.data_dir) == []
    assert "no space left on device" in caplog.text
