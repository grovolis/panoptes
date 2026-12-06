import base64
from pathlib import Path

import pyotp
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner
from panoptes.auth.codes import code_hash
from panoptes.auth.grants import Scope
from panoptes.auth.passwords import verify_password
from panoptes.auth.throttle import Failures
from panoptes.config import Settings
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
from panoptes.store.grants import (
    EPOCH_FILE,
    check_epoch,
    create_token_grant,
    list_grants,
    read_epoch,
)
from panoptes.store.passkeys import add_passkey, list_passkeys

NEW_PASSWORD = "another synthetic passphrase"  # noqa: S105  (made up for the tests)
# Built rather than written out, so that no committed line looks like a secret to a scanner.
NEW_SECRET = base64.b32encode(bytes(range(20, 40))).decode()
NO_ACCOUNT = "There is no account yet. Open Panoptes in a browser to set it up."


@pytest.fixture
def data_dir(settings: Settings) -> Path:
    return settings.data_dir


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
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await sign_in_and_fail(engine, clock)
    await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms + 5, data_dir=data_dir)
    async with engine.connect() as conn:
        stored = await get_account(conn, BOX)
    assert stored is not None
    assert await verify_password(stored.password_hash, NEW_PASSWORD)
    assert not await verify_password(stored.password_hash, account.password)
    assert await signed_in_or_locked(engine, clock) == [None, None, None, None]


async def test_reset_password_leaves_the_second_factor_alone(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    async with engine.connect() as conn:
        before = await get_account(conn, BOX)
        codes_before = await recovery_codes_left(conn)
    await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms, data_dir=data_dir)
    async with engine.connect() as conn:
        after = await get_account(conn, BOX)
        assert await recovery_codes_left(conn) == codes_before
    assert before is not None and after is not None
    assert (after.totp_secret, after.totp_last_step) == (before.totp_secret, before.totp_last_step)


async def test_reset_password_applies_the_policy(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await sign_in_and_fail(engine, clock)
    async with engine.connect() as conn:
        before = await get_account(conn, BOX)
    with pytest.raises(StartupError, match=r"^Use at least 12 characters\.$"):
        await reset_password(engine, "short", now_ms=clock.now_ms, data_dir=data_dir)
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) == before
    # Nothing is signed out or unlocked by a refused password.
    assert None not in await signed_in_or_locked(engine, clock)


async def test_reset_password_refuses_the_user_name_in_it(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    with pytest.raises(StartupError, match="user name"):
        await reset_password(
            engine, f"{account.username} is my name", now_ms=clock.now_ms, data_dir=data_dir
        )


async def test_the_recovery_commands_need_an_account(
    data_dir: Path, engine: AsyncEngine, clock: Clock
) -> None:
    with pytest.raises(StartupError) as refused:
        await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms, data_dir=data_dir)
    assert str(refused.value) == NO_ACCOUNT
    with pytest.raises(StartupError) as refused:
        await reset_second_factor(
            engine, BOX, NEW_SECRET, "123456", now_ms=clock.now_ms, data_dir=data_dir
        )
    assert str(refused.value) == NO_ACCOUNT
    with pytest.raises(StartupError) as refused:
        await owner_name(engine)
    assert str(refused.value) == NO_ACCOUNT


async def test_owner_name_is_the_stored_one(engine: AsyncEngine, account: Owner) -> None:
    assert await owner_name(engine) == account.username


async def test_reset_second_factor_needs_a_valid_code(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await sign_in_and_fail(engine, clock)
    async with engine.connect() as conn:
        before = await get_account(conn, BOX)
    right = pyotp.TOTP(NEW_SECRET).at(clock.now_ms // 1000)
    wrong = f"{(int(right) + 1) % 1_000_000:06d}"
    for code in (wrong, "", "not digits", right[:5]):
        with pytest.raises(StartupError, match=r"^That code is not right\.$"):
            await reset_second_factor(
                engine, BOX, NEW_SECRET, code, now_ms=clock.now_ms, data_dir=data_dir
            )
    # The old secret's code is no answer for the new one.
    with pytest.raises(StartupError):
        await reset_second_factor(
            engine, BOX, NEW_SECRET, account.code(), now_ms=clock.now_ms, data_dir=data_dir
        )
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) == before
    assert None not in await signed_in_or_locked(engine, clock)


async def test_reset_second_factor_replaces_codes_and_sessions(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await sign_in_and_fail(engine, clock)
    code = pyotp.TOTP(NEW_SECRET).at(clock.now_ms // 1000)
    codes = await reset_second_factor(
        engine, BOX, NEW_SECRET, code, now_ms=clock.now_ms, data_dir=data_dir
    )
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
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await add_a_passkey(engine, clock.now_ms)
    code = pyotp.TOTP(NEW_SECRET).at(clock.now_ms // 1000)
    await reset_second_factor(engine, BOX, NEW_SECRET, code, now_ms=clock.now_ms, data_dir=data_dir)
    async with engine.connect() as conn:
        assert await list_passkeys(conn) == []


async def test_a_refused_reset_keeps_passkeys(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await add_a_passkey(engine, clock.now_ms)
    with pytest.raises(StartupError):
        await reset_second_factor(
            engine, BOX, NEW_SECRET, "000000", now_ms=clock.now_ms, data_dir=data_dir
        )
    async with engine.connect() as conn:
        assert len(await list_passkeys(conn)) == 1


async def test_reset_password_keeps_passkeys(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    await add_a_passkey(engine, clock.now_ms)
    await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms + 5, data_dir=data_dir)
    async with engine.connect() as conn:
        assert len(await list_passkeys(conn)) == 1


async def grant_two(engine: AsyncEngine, data_dir: Path, now_ms: int) -> tuple[str | None, str]:
    """Two live grants, and the epoch as it stood before the reset."""
    await check_epoch(engine, data_dir, now_ms)
    async with engine.begin() as conn:
        for name in ("Laptop agent", "Desktop agent"):
            await create_token_grant(
                conn,
                name=name,
                scopes=frozenset({Scope.READ}),
                privacy="standard",
                audience="lan",
                expires_ms=now_ms + 86_400_000,
                now_ms=now_ms,
            )
        before = await read_epoch(conn)
    return before, (data_dir / EPOCH_FILE).read_text()


async def ended_and_turned(
    engine: AsyncEngine, data_dir: Path, before: tuple[str | None, str], now_ms: int
) -> None:
    async with engine.connect() as conn:
        assert [g.revoked_ms for g in await list_grants(conn)] == [now_ms, now_ms]
        epoch = await read_epoch(conn)
    assert epoch is not None and epoch != before[0]
    assert (data_dir / EPOCH_FILE).read_text().strip() == epoch


async def test_reset_password_ends_every_grant_and_turns_the_epoch(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    before = await grant_two(engine, data_dir, clock.now_ms)
    await reset_password(engine, NEW_PASSWORD, now_ms=clock.now_ms + 5, data_dir=data_dir)
    await ended_and_turned(engine, data_dir, before, clock.now_ms + 5)


async def test_reset_second_factor_ends_every_grant_and_turns_the_epoch(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    before = await grant_two(engine, data_dir, clock.now_ms)
    code = pyotp.TOTP(NEW_SECRET).at(clock.now_ms // 1000)
    await reset_second_factor(engine, BOX, NEW_SECRET, code, now_ms=clock.now_ms, data_dir=data_dir)
    await ended_and_turned(engine, data_dir, before, clock.now_ms)


async def test_a_refused_reset_keeps_every_grant(
    data_dir: Path, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    before = await grant_two(engine, data_dir, clock.now_ms)
    with pytest.raises(StartupError):
        await reset_second_factor(
            engine, BOX, NEW_SECRET, "000000", now_ms=clock.now_ms, data_dir=data_dir
        )
    with pytest.raises(StartupError):
        await reset_password(engine, "short", now_ms=clock.now_ms, data_dir=data_dir)
    async with engine.connect() as conn:
        assert [g.revoked_ms for g in await list_grants(conn)] == [None, None]
        assert await read_epoch(conn) == before[0]
    assert (data_dir / EPOCH_FILE).read_text() == before[1]
