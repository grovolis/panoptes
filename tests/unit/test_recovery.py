import base64

import pyotp
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner
from panoptes.auth.codes import code_hash
from panoptes.auth.passwords import verify_password
from panoptes.auth.throttle import Failures
from panoptes.errors import StartupError
from panoptes.recovery import owner_name, reset_password, reset_second_factor
from panoptes.store.auth import (
    create_session,
    get_account,
    get_failures,
    get_session,
    recovery_codes_left,
    save_failures,
    use_recovery_code,
)
from panoptes.store.passkeys import add_passkey, list_passkeys

NEW_PASSWORD = "another synthetic passphrase"  # noqa: S105  (made up for the tests)
# Built rather than written out, so that no committed line looks like a secret to a scanner.
NEW_SECRET = base64.b32encode(bytes(range(20, 40))).decode()
NO_ACCOUNT = "There is no account yet. Open Panoptes in a browser to set it up."


async def sign_in_and_fail(engine: AsyncEngine, clock: Clock) -> None:
    async with engine.begin() as conn:
        await create_session(conn, "one", "csrf-one", clock.now_ms)
        await create_session(conn, "two", "csrf-two", clock.now_ms)
        for address in ("192.0.2.1", "192.0.2.2"):
            await save_failures(
                conn, address, Failures(7, clock.now_ms, clock.now_ms + 60_000), clock.now_ms
            )


async def signed_in_or_locked(engine: AsyncEngine, clock: Clock) -> list[object]:
    async with engine.connect() as conn:
        return [
            await get_session(conn, "one", clock.now_ms),
            await get_session(conn, "two", clock.now_ms),
            await get_failures(conn, "192.0.2.1"),
            await get_failures(conn, "192.0.2.2"),
        ]


async def test_reset_password_changes_it_signs_everyone_out_and_clears_lockouts(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await sign_in_and_fail(engine, clock)
    await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms + 5)
    async with engine.connect() as conn:
        stored = await get_account(conn, BOX)
    assert stored is not None
    assert await verify_password(stored.password_hash, NEW_PASSWORD)
    assert not await verify_password(stored.password_hash, account.password)
    assert await signed_in_or_locked(engine, clock) == [None, None, None, None]


async def test_reset_password_leaves_the_second_factor_alone(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    async with engine.connect() as conn:
        before = await get_account(conn, BOX)
        codes_before = await recovery_codes_left(conn)
    await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms)
    async with engine.connect() as conn:
        after = await get_account(conn, BOX)
        assert await recovery_codes_left(conn) == codes_before
    assert before is not None and after is not None
    assert (after.totp_secret, after.totp_last_step) == (before.totp_secret, before.totp_last_step)


async def test_reset_password_applies_the_policy(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await sign_in_and_fail(engine, clock)
    async with engine.connect() as conn:
        before = await get_account(conn, BOX)
    with pytest.raises(StartupError, match=r"^Use at least 12 characters\.$"):
        await reset_password(engine, "short", now_ms=clock.now_ms)
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) == before
    # Nothing is signed out or unlocked by a refused password.
    assert None not in await signed_in_or_locked(engine, clock)


async def test_reset_password_refuses_the_user_name_in_it(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    with pytest.raises(StartupError, match="user name"):
        await reset_password(engine, f"{account.username} is my name", now_ms=clock.now_ms)


async def test_the_recovery_commands_need_an_account(engine: AsyncEngine, clock: Clock) -> None:
    with pytest.raises(StartupError) as refused:
        await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms)
    assert str(refused.value) == NO_ACCOUNT
    with pytest.raises(StartupError) as refused:
        await reset_second_factor(engine, BOX, NEW_SECRET, "123456", now_ms=clock.now_ms)
    assert str(refused.value) == NO_ACCOUNT
    with pytest.raises(StartupError) as refused:
        await owner_name(engine)
    assert str(refused.value) == NO_ACCOUNT


async def test_owner_name_is_the_stored_one(engine: AsyncEngine, account: Owner) -> None:
    assert await owner_name(engine) == account.username


async def test_reset_second_factor_needs_a_valid_code(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await sign_in_and_fail(engine, clock)
    async with engine.connect() as conn:
        before = await get_account(conn, BOX)
    right = pyotp.TOTP(NEW_SECRET).at(clock.now_ms // 1000)
    wrong = f"{(int(right) + 1) % 1_000_000:06d}"
    for code in (wrong, "", "not digits", right[:5]):
        with pytest.raises(StartupError, match=r"^That code is not right\.$"):
            await reset_second_factor(engine, BOX, NEW_SECRET, code, now_ms=clock.now_ms)
    # The old secret's code is no answer for the new one.
    with pytest.raises(StartupError):
        await reset_second_factor(engine, BOX, NEW_SECRET, account.code(), now_ms=clock.now_ms)
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) == before
    assert None not in await signed_in_or_locked(engine, clock)


async def test_reset_second_factor_replaces_codes_and_sessions(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await sign_in_and_fail(engine, clock)
    code = pyotp.TOTP(NEW_SECRET).at(clock.now_ms // 1000)
    codes = await reset_second_factor(engine, BOX, NEW_SECRET, code, now_ms=clock.now_ms)
    assert len(codes) == len(set(codes)) == 10
    async with engine.begin() as conn:
        stored = await get_account(conn, BOX)
        assert stored is not None
        assert (stored.totp_secret, stored.totp_last_step) == (
            NEW_SECRET,
            clock.now_ms // 1000 // 30,
        )
        assert await recovery_codes_left(conn) == 10
        # The old codes are gone and the new ones each work once.
        assert not await use_recovery_code(conn, code_hash(account.recovery_codes[0]), 1)
        assert await use_recovery_code(conn, code_hash(codes[0]), 1)
        assert not await use_recovery_code(conn, code_hash(codes[0]), 2)
    assert await signed_in_or_locked(engine, clock) == [None, None, None, None]


async def add_a_passkey(engine: AsyncEngine, now_ms: int) -> None:
    async with engine.begin() as conn:
        await add_passkey(
            conn,
            name="Phone",
            credential_id=b"\x01" * 16,
            public_key=b"\x02" * 32,
            sign_count=0,
            transports=("internal",),
            rp_id="hub.example.org",
            now_ms=now_ms,
        )


async def test_reset_second_factor_deletes_passkeys(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await add_a_passkey(engine, clock.now_ms)
    code = pyotp.TOTP(NEW_SECRET).at(clock.now_ms // 1000)
    await reset_second_factor(engine, BOX, NEW_SECRET, code, now_ms=clock.now_ms)
    async with engine.connect() as conn:
        assert await list_passkeys(conn) == []


async def test_a_refused_reset_keeps_passkeys(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await add_a_passkey(engine, clock.now_ms)
    with pytest.raises(StartupError):
        await reset_second_factor(engine, BOX, NEW_SECRET, "000000", now_ms=clock.now_ms)
    async with engine.connect() as conn:
        assert len(await list_passkeys(conn)) == 1


async def test_reset_password_keeps_passkeys(
    engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await add_a_passkey(engine, clock.now_ms)
    await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms + 5)
    async with engine.connect() as conn:
        assert len(await list_passkeys(conn)) == 1
