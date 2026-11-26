import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import passkeys
from panoptes.pipeline.redact import Redactor

MAX_PASSKEYS = 10
MAX_NAME = 60


class TooManyPasskeys(Exception):
    """The account already holds as many passkeys as it may."""


@dataclass(frozen=True)
class StoredPasskey:
    id: int
    name: str
    credential_id: bytes
    public_key: bytes
    sign_count: int
    transports: tuple[str, ...]
    rp_id: str
    created_ms: int
    last_used_ms: int | None


_COLUMNS = (
    passkeys.c.id,
    passkeys.c.name,
    passkeys.c.credential_id,
    passkeys.c.public_key,
    passkeys.c.sign_count,
    passkeys.c.transports,
    passkeys.c.rp_id,
    passkeys.c.created_ms,
    passkeys.c.last_used_ms,
)


def _stored(row: Any) -> StoredPasskey:
    return StoredPasskey(
        id=row.id,
        name=row.name,
        credential_id=row.credential_id,
        public_key=row.public_key,
        sign_count=row.sign_count,
        transports=tuple(row.transports),
        rp_id=row.rp_id,
        created_ms=row.created_ms,
        last_used_ms=row.last_used_ms,
    )


def passkey_name(value: str) -> str | None:
    """The name as it is stored, or None for one that is refused."""
    # Collapsed first, so that the length is that of the name as it is stored. Only spaces are
    # collapsed: a tab or a newline is not printable and is refused.
    name = re.sub(" {2,}", " ", value.strip())
    if not (0 < len(name) <= MAX_NAME and name.isprintable()):
        return None
    # Stored unsealed and shown on the account page, as a source's network is, so a token or an
    # address pasted into it is refused.
    if Redactor().redact(name) != name:
        return None
    return name


async def list_passkeys(conn: AsyncConnection) -> list[StoredPasskey]:
    rows = await conn.execute(select(*_COLUMNS).order_by(passkeys.c.created_ms, passkeys.c.id))
    return [_stored(row) for row in rows]


async def find_passkey(conn: AsyncConnection, credential_id: bytes) -> StoredPasskey | None:
    row = (
        await conn.execute(select(*_COLUMNS).where(passkeys.c.credential_id == credential_id))
    ).first()
    return None if row is None else _stored(row)


async def count_passkeys(conn: AsyncConnection, rp_id: str | None = None) -> int:
    statement = select(func.count()).select_from(passkeys)
    if rp_id is not None:
        statement = statement.where(passkeys.c.rp_id == rp_id)
    return (await conn.execute(statement)).scalar_one()


async def add_passkey(
    conn: AsyncConnection,
    *,
    name: str,
    credential_id: bytes,
    public_key: bytes,
    sign_count: int,
    transports: tuple[str, ...],
    rp_id: str,
    now_ms: int,
) -> int:
    if await count_passkeys(conn) >= MAX_PASSKEYS:
        raise TooManyPasskeys
    result = await conn.execute(
        insert(passkeys)
        .values(
            name=name,
            credential_id=credential_id,
            public_key=public_key,
            sign_count=sign_count,
            transports=list(transports),
            rp_id=rp_id,
            created_ms=now_ms,
        )
        .returning(passkeys.c.id)
    )
    return int(result.scalar_one())


async def record_use(conn: AsyncConnection, passkey_id: int, sign_count: int, now_ms: int) -> None:
    await conn.execute(
        update(passkeys)
        .where(passkeys.c.id == passkey_id)
        .values(sign_count=sign_count, last_used_ms=now_ms)
    )


async def rename_passkey(conn: AsyncConnection, passkey_id: int, name: str) -> bool:
    result = await conn.execute(
        update(passkeys).where(passkeys.c.id == passkey_id).values(name=name)
    )
    return result.rowcount == 1


async def remove_passkey(conn: AsyncConnection, passkey_id: int) -> bool:
    result = await conn.execute(delete(passkeys).where(passkeys.c.id == passkey_id))
    return result.rowcount == 1


async def delete_passkeys(conn: AsyncConnection) -> int:
    return (await conn.execute(delete(passkeys))).rowcount
