from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from sqlalchemy import Text, cast, delete, func, insert, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.auth.sessions import IDLE_MS, LIFETIME_MS
from panoptes.auth.throttle import FORGET_AFTER_MS, Failures
from panoptes.crypto import KEY_MISMATCH, SecretBox, SecretUnreadable
from panoptes.db.schema import account, recovery_codes, sessions, settings, sign_in_failures
from panoptes.errors import StartupError

MAX_SESSIONS = 100
MAX_FAILURE_ROWS = 10_000
SETUP_COMPLETED_KEY = "setup.completed_ms"
# The account is one row, and the table's own CHECK keeps it so.
_ACCOUNT_ID = 1
TOTP_PURPOSE = "account.totp_secret"

# How a session was opened, which decides what the owner is asked to prove again later.
Via = Literal["password", "passkey", "proxy"]
VIA_PASSWORD: Final = "password"  # noqa: S105  (how a session was opened, not a password)
VIA_PASSKEY: Final = "passkey"
VIA_PROXY: Final = "proxy"


@dataclass(frozen=True)
class Account:
    username: str
    password_hash: str
    totp_secret: str
    totp_last_step: int | None


@dataclass(frozen=True)
class StoredSession:
    id: str
    csrf: str
    created_ms: int
    last_seen_ms: int
    via: Via


async def get_username(conn: AsyncConnection) -> str | None:
    """The owner's user name, which opens without the key, as reset-2fa needs after a key change."""
    return (await conn.execute(select(account.c.username))).scalar()


async def get_account(conn: AsyncConnection, box: SecretBox) -> Account | None:
    row = (
        await conn.execute(
            select(
                account.c.username,
                account.c.password_hash,
                account.c.totp_secret,
                account.c.totp_last_step,
            )
        )
    ).first()
    if row is None:
        return None
    username, password_hash, sealed, last_step = row
    try:
        totp_secret = box.open(sealed, purpose=TOTP_PURPOSE)
    except SecretUnreadable:
        # The key was checked at start, so this is a database changed under a running hub.
        raise StartupError(KEY_MISMATCH) from None
    return Account(username, password_hash, totp_secret, last_step)


async def create_account(
    conn: AsyncConnection,
    box: SecretBox,
    *,
    username: str,
    password_hash: str,
    totp_secret: str,
    totp_step: int,
    now_ms: int,
) -> bool:
    result = await conn.execute(
        sqlite_insert(account)
        .values(
            id=_ACCOUNT_ID,
            username=username,
            password_hash=password_hash,
            totp_secret=box.seal(totp_secret, purpose=TOTP_PURPOSE),
            totp_last_step=totp_step,
            created_ms=now_ms,
            password_changed_ms=now_ms,
        )
        .on_conflict_do_nothing()
    )
    return result.rowcount == 1


async def set_password(conn: AsyncConnection, password_hash: str, now_ms: int) -> None:
    await conn.execute(
        update(account).values(password_hash=password_hash, password_changed_ms=now_ms)
    )


async def replace_password_hash(conn: AsyncConnection, password_hash: str) -> None:
    # The same password under new hashing parameters: not a change the owner made.
    await conn.execute(update(account).values(password_hash=password_hash))


async def set_second_factor(
    conn: AsyncConnection, box: SecretBox, totp_secret: str, totp_step: int
) -> None:
    # The step is set, not claimed forward: a new secret counts its own steps, and the code that
    # confirmed it must not be accepted again.
    sealed = box.seal(totp_secret, purpose=TOTP_PURPOSE)
    await conn.execute(update(account).values(totp_secret=sealed, totp_last_step=totp_step))


async def claim_totp_step(conn: AsyncConnection, step: int) -> bool:
    # One statement decides, so that two requests with the same code cannot both win.
    result = await conn.execute(
        update(account)
        .where(account.c.totp_last_step.is_(None) | (account.c.totp_last_step < step))
        .values(totp_last_step=step)
    )
    return result.rowcount == 1


async def replace_recovery_codes(conn: AsyncConnection, hashes: Sequence[str], now_ms: int) -> None:
    await conn.execute(delete(recovery_codes))
    if hashes:
        await conn.execute(
            insert(recovery_codes),
            [{"code_hash": code_hash, "created_ms": now_ms} for code_hash in hashes],
        )


async def use_recovery_code(conn: AsyncConnection, code_hash: str, now_ms: int) -> bool:
    result = await conn.execute(
        update(recovery_codes)
        .where(recovery_codes.c.code_hash == code_hash, recovery_codes.c.used_ms.is_(None))
        .values(used_ms=now_ms)
    )
    return result.rowcount == 1


async def peek_recovery_code(conn: AsyncConnection, code_hash: str) -> bool:
    """Whether an unused recovery code has this hash, read without spending it."""
    found = await conn.execute(
        select(recovery_codes.c.code_hash).where(
            recovery_codes.c.code_hash == code_hash, recovery_codes.c.used_ms.is_(None)
        )
    )
    return found.first() is not None


async def recovery_codes_left(conn: AsyncConnection) -> int:
    return (
        await conn.execute(
            select(func.count())
            .select_from(recovery_codes)
            .where(recovery_codes.c.used_ms.is_(None))
        )
    ).scalar_one()


async def create_session(
    conn: AsyncConnection, session_id: str, csrf: str, now_ms: int, via: Via = VIA_PASSWORD
) -> None:
    await conn.execute(
        delete(sessions).where(
            (sessions.c.last_seen_ms <= now_ms - IDLE_MS)
            | (sessions.c.created_ms <= now_ms - LIFETIME_MS)
        )
    )
    await conn.execute(
        insert(sessions).values(
            id=session_id, csrf=csrf, created_ms=now_ms, last_seen_ms=now_ms, via=via
        )
    )
    # The least recently seen go first, so that a person in use is never the one signed out.
    keep = (
        select(sessions.c.id)
        .order_by(sessions.c.last_seen_ms.desc(), sessions.c.created_ms.desc(), sessions.c.id)
        .limit(MAX_SESSIONS)
    )
    await conn.execute(delete(sessions).where(sessions.c.id.not_in(keep)))


async def get_session(conn: AsyncConnection, session_id: str, now_ms: int) -> StoredSession | None:
    row = (
        await conn.execute(
            select(
                sessions.c.id,
                sessions.c.csrf,
                sessions.c.created_ms,
                sessions.c.last_seen_ms,
                sessions.c.via,
            ).where(sessions.c.id == session_id)
        )
    ).first()
    if row is None:
        return None
    found = StoredSession(*row)
    if now_ms - found.last_seen_ms >= IDLE_MS or now_ms - found.created_ms >= LIFETIME_MS:
        await delete_session(conn, session_id)
        return None
    return found


async def touch_session(conn: AsyncConnection, session_id: str, now_ms: int) -> None:
    await conn.execute(
        update(sessions).where(sessions.c.id == session_id).values(last_seen_ms=now_ms)
    )


async def delete_session(conn: AsyncConnection, session_id: str) -> None:
    await conn.execute(delete(sessions).where(sessions.c.id == session_id))


async def delete_sessions(conn: AsyncConnection, *, keep: str | None = None) -> int:
    statement = delete(sessions)
    if keep is not None:
        statement = statement.where(sessions.c.id != keep)
    return (await conn.execute(statement)).rowcount


async def get_failures(conn: AsyncConnection, address: str) -> Failures | None:
    row = (
        await conn.execute(
            select(
                sign_in_failures.c.count,
                sign_in_failures.c.last_failure_ms,
                sign_in_failures.c.locked_until_ms,
            ).where(sign_in_failures.c.address == address)
        )
    ).first()
    return None if row is None else Failures(*row)


async def save_failures(
    conn: AsyncConnection, address: str, failures: Failures, now_ms: int
) -> None:
    values = {
        "count": failures.count,
        "last_failure_ms": failures.last_failure_ms,
        "locked_until_ms": failures.locked_until_ms,
    }
    statement = sqlite_insert(sign_in_failures).values(address=address, **values)
    await conn.execute(
        statement.on_conflict_do_update(index_elements=[sign_in_failures.c.address], set_=values)
    )
    await conn.execute(
        delete(sign_in_failures).where(
            sign_in_failures.c.last_failure_ms <= now_ms - FORGET_AFTER_MS
        )
    )
    keep = (
        select(sign_in_failures.c.address)
        .order_by(sign_in_failures.c.last_failure_ms.desc(), sign_in_failures.c.address)
        .limit(MAX_FAILURE_ROWS)
    )
    await conn.execute(delete(sign_in_failures).where(sign_in_failures.c.address.not_in(keep)))


async def clear_failures(conn: AsyncConnection, address: str | None = None) -> None:
    statement = delete(sign_in_failures)
    if address is not None:
        statement = statement.where(sign_in_failures.c.address == address)
    await conn.execute(statement)


async def setup_completed(conn: AsyncConnection) -> bool:
    # Only whether the row exists is read, so that a value that is not a number cannot break it.
    row = await conn.execute(
        select(cast(settings.c.value, Text)).where(settings.c.key == SETUP_COMPLETED_KEY)
    )
    return row.first() is not None


async def mark_setup_completed(conn: AsyncConnection, now_ms: int) -> None:
    # The first time stays: it is when the owner finished, not when it was last said.
    await conn.execute(
        sqlite_insert(settings)
        .values(key=SETUP_COMPLETED_KEY, value=now_ms)
        .on_conflict_do_nothing()
    )
