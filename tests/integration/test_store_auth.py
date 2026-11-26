import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from accounts import BOX
from panoptes.auth.sessions import IDLE_MS, LIFETIME_MS
from panoptes.auth.throttle import Failures
from panoptes.db import schema
from panoptes.store.auth import (
    MAX_FAILURE_ROWS,
    MAX_SESSIONS,
    Account,
    StoredSession,
    claim_totp_step,
    clear_failures,
    create_account,
    create_session,
    delete_session,
    delete_sessions,
    get_account,
    get_failures,
    get_session,
    mark_setup_completed,
    recovery_codes_left,
    replace_password_hash,
    replace_recovery_codes,
    save_failures,
    set_password,
    set_second_factor,
    setup_completed,
    touch_session,
    use_recovery_code,
)

T = 1_700_000_000_000
DAY_MS = 86_400_000


async def _owner(
    c: AsyncConnection, *, name: str = "owner", hashed: str = "h", factor: str = "S", step: int = 1
) -> bool:
    return await create_account(
        c, BOX, username=name, password_hash=hashed, totp_secret=factor, totp_step=step, now_ms=T
    )


async def _count(engine: AsyncEngine, table: sa.Table) -> int:
    async with engine.begin() as c:
        return (await c.execute(sa.select(sa.func.count()).select_from(table))).scalar_one()


async def test_there_is_no_account_at_first(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert await get_account(c, BOX) is None


async def test_only_one_account_can_exist(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert await _owner(c)
        assert not await _owner(c, name="other", hashed="h2", factor="S2", step=2)
        assert await get_account(c, BOX) == Account(*("owner", "h", "S", 1))


async def test_the_password_changes_and_the_time_is_kept(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await _owner(c, hashed="old")
        await set_password(c, "new", T + 5)
        account = await get_account(c, BOX)
        row = (await c.execute(sa.select(schema.account))).one()
    assert account == Account(*("owner", "new", "S", 1))
    assert (row.created_ms, row.password_changed_ms) == (T, T + 5)


async def test_a_new_second_factor_starts_from_its_own_step(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await _owner(c, step=50)
        # Not a forward claim: the new secret has a clock of its own, and the code just used to
        # confirm it must not be accepted a second time.
        await set_second_factor(c, BOX, "S2", 7)
        account = await get_account(c, BOX)
        assert account is not None
        assert (account.totp_secret, account.totp_last_step) == ("S2", 7)
        assert not await claim_totp_step(c, 7)
        assert await claim_totp_step(c, 8)


async def test_totp_step_claimed_once_and_only_forwards(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await _owner(c)
        assert await claim_totp_step(c, 10)
        assert not await claim_totp_step(c, 10)
        assert not await claim_totp_step(c, 9)
        assert await claim_totp_step(c, 11)


async def test_a_step_is_claimed_when_none_has_been(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await _owner(c)
        await c.execute(sa.update(schema.account).values(totp_last_step=None))
        assert await claim_totp_step(c, 0)
        assert not await claim_totp_step(c, 0)


async def test_no_step_is_claimed_without_an_account(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert not await claim_totp_step(c, 10)


async def test_recovery_code_used_once(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await replace_recovery_codes(c, ["h1", "h2", "h3"], T)
        assert await recovery_codes_left(c) == 3
        assert await use_recovery_code(c, "h2", T + 1)
        assert not await use_recovery_code(c, "h2", T + 2)
        assert not await use_recovery_code(c, "unknown", T + 2)
        assert await recovery_codes_left(c) == 2
        used = (
            await c.execute(
                sa.select(schema.recovery_codes.c.used_ms).where(
                    schema.recovery_codes.c.code_hash == "h2"
                )
            )
        ).scalar_one()
    assert used == T + 1


async def test_replacing_recovery_codes_drops_the_old(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await replace_recovery_codes(c, ["h1", "h2"], T)
        assert await use_recovery_code(c, "h1", T)
        await replace_recovery_codes(c, ["h3", "h4", "h5"], T + 1)
        assert await recovery_codes_left(c) == 3
        # An old code, used or not, is no longer a code at all.
        assert not await use_recovery_code(c, "h2", T + 2)
        assert not await use_recovery_code(c, "h1", T + 2)
        assert await use_recovery_code(c, "h3", T + 2)


async def test_session_round_trip_and_touch(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await create_session(c, "a" * 64, "csrf", T)
        assert await get_session(c, "a" * 64, T + 10) == StoredSession(
            id="a" * 64, csrf="csrf", created_ms=T, last_seen_ms=T, via="password"
        )
        await touch_session(c, "a" * 64, T + 60_000)
        session = await get_session(c, "a" * 64, T + 60_001)
        assert session is not None and session.last_seen_ms == T + 60_000
        assert await get_session(c, "b" * 64, T) is None


async def test_a_session_keeps_how_it_was_opened(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await create_session(c, "a" * 64, "csrf", T, via="passkey")
        await create_session(c, "b" * 64, "csrf", T, via="proxy")
        await create_session(c, "c" * 64, "csrf", T)
        found = [await get_session(c, key * 64, T + 1) for key in "abc"]
    assert [s.via for s in found if s is not None] == ["passkey", "proxy", "password"]


async def test_session_idle_and_lifetime(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await create_session(c, "a" * 64, "csrf", T)
        assert await get_session(c, "a" * 64, T + IDLE_MS - 1) is not None
        assert await get_session(c, "a" * 64, T + IDLE_MS) is None
        # An idle session is deleted, not only hidden.
        assert await get_session(c, "a" * 64, T) is None


async def test_a_session_touched_every_day_still_ends_at_its_lifetime(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as c:
        await create_session(c, "a" * 64, "csrf", T)
        day = 0
        while (day + 1) * DAY_MS < LIFETIME_MS:
            day += 1
            assert await get_session(c, "a" * 64, T + day * DAY_MS) is not None
            await touch_session(c, "a" * 64, T + day * DAY_MS)
        assert await get_session(c, "a" * 64, T + LIFETIME_MS - 1) is not None
        await touch_session(c, "a" * 64, T + LIFETIME_MS - 1)
        assert await get_session(c, "a" * 64, T + LIFETIME_MS) is None
        assert await get_session(c, "a" * 64, T + LIFETIME_MS - 1) is None


async def test_delete_session(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await create_session(c, "a" * 64, "x", T)
        await create_session(c, "b" * 64, "y", T)
        await delete_session(c, "a" * 64)
        await delete_session(c, "missing")
        assert await get_session(c, "a" * 64, T) is None
        assert await get_session(c, "b" * 64, T) is not None


async def test_delete_sessions_keeps_one(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        for name in "abc":
            await create_session(c, name * 64, "x", T)
        assert await delete_sessions(c, keep="b" * 64) == 2
        assert await get_session(c, "b" * 64, T) is not None
        assert await delete_sessions(c) == 1
        assert await delete_sessions(c) == 0


async def test_creating_a_session_prunes_the_expired(engine: AsyncEngine) -> None:
    idle, old, fresh, late = (name.ljust(64, "0") for name in ("idle", "old", "fresh", "late"))
    async with engine.begin() as c:
        await create_session(c, idle, "x", T)
        await create_session(c, old, "x", T)
        await touch_session(c, old, T + 29 * DAY_MS)
        await create_session(c, fresh, "x", T + 29 * DAY_MS + DAY_MS // 2)
        ids = (await c.execute(sa.select(schema.sessions.c.id))).scalars().all()
        # One was idle for 29 days and goes; the other has been seen since and stays.
        assert sorted(ids) == sorted([old, fresh])
        await create_session(c, late, "x", T + LIFETIME_MS)
        ids = (await c.execute(sa.select(schema.sessions.c.id))).scalars().all()
    # The old one is past its lifetime however recently it was seen.
    assert sorted(ids) == sorted([fresh, late])


async def test_sessions_are_bounded(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        for number in range(MAX_SESSIONS + 1):
            await create_session(c, f"{number:064d}", "x", T + number)
        ids = set((await c.execute(sa.select(schema.sessions.c.id))).scalars().all())
    assert len(ids) == MAX_SESSIONS == 100
    assert f"{0:064d}" not in ids and f"{MAX_SESSIONS:064d}" in ids


async def test_failures_round_trip(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert await get_failures(c, "192.0.2.1") is None
        failures = Failures(count=6, last_failure_ms=T, locked_until_ms=T + 60_000)
        await save_failures(c, "192.0.2.1", failures, T)
        assert await get_failures(c, "192.0.2.1") == failures
        later = Failures(count=7, last_failure_ms=T + 1, locked_until_ms=T + 120_000)
        await save_failures(c, "192.0.2.1", later, T + 1)
        assert await get_failures(c, "192.0.2.1") == later
    assert await _count(engine, schema.sign_in_failures) == 1


async def test_old_failures_are_forgotten_when_new_ones_are_saved(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await save_failures(c, "192.0.2.1", Failures(1, T, 0), T)
        await save_failures(c, "192.0.2.2", Failures(1, T + 1, 0), T + 1)
        await save_failures(c, "192.0.2.3", Failures(1, T + DAY_MS, 0), T + DAY_MS)
        assert await get_failures(c, "192.0.2.1") is None
        assert await get_failures(c, "192.0.2.2") is not None
        await save_failures(c, "192.0.2.4", Failures(1, T + DAY_MS + 1, 0), T + DAY_MS + 1)
        assert await get_failures(c, "192.0.2.2") is None
        assert await get_failures(c, "192.0.2.3") is not None


async def test_failures_are_bounded(engine: AsyncEngine) -> None:
    rows = [
        {"address": f"a{number}", "count": 1, "last_failure_ms": T + number, "locked_until_ms": 0}
        for number in range(MAX_FAILURE_ROWS)
    ]
    async with engine.begin() as c:
        await c.execute(sa.insert(schema.sign_in_failures), rows)
        await save_failures(c, "newest", Failures(1, T + MAX_FAILURE_ROWS, 0), T + MAX_FAILURE_ROWS)
        assert await get_failures(c, "a0") is None
        assert await get_failures(c, "a1") is not None
        assert await get_failures(c, "newest") is not None
    assert await _count(engine, schema.sign_in_failures) == MAX_FAILURE_ROWS == 10_000


async def test_clear_failures_one_or_all(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        for address in ("a", "b", "c"):
            await save_failures(c, address, Failures(1, T, 0), T)
        await clear_failures(c, "b")
        assert await get_failures(c, "b") is None and await get_failures(c, "a") is not None
        await clear_failures(c)
    assert await _count(engine, schema.sign_in_failures) == 0


async def test_setup_completed_flag(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert not await setup_completed(c)
        await mark_setup_completed(c, T)
        assert await setup_completed(c)
        await mark_setup_completed(c, T + 1)
        value = (
            await c.execute(
                sa.select(schema.settings.c.value).where(
                    schema.settings.c.key == "setup.completed_ms"
                )
            )
        ).scalar_one()
    # The first time stays: it is when the owner finished, not when it was last said.
    assert value == T


async def test_a_rehash_keeps_the_time_the_password_was_changed(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await _owner(c, hashed="old")
        await set_password(c, "changed", T + 5)
        await replace_password_hash(c, "rehashed")
        account = await get_account(c, BOX)
        row = (await c.execute(sa.select(schema.account))).one()
    assert account == Account(*("owner", "rehashed", "S", 1))
    assert row.password_changed_ms == T + 5
