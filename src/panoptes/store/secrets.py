"""Values kept sealed in the `secrets` table, each under its own name as its purpose."""

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox
from panoptes.db.schema import secrets


async def put_secret(
    conn: AsyncConnection, box: SecretBox, name: str, value: str, now_ms: int
) -> None:
    sealed = box.seal(value, purpose=name)
    statement = sqlite_insert(secrets).values(name=name, value=sealed, updated_ms=now_ms)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[secrets.c.name], set_={"value": sealed, "updated_ms": now_ms}
        )
    )


async def get_secret(conn: AsyncConnection, box: SecretBox, name: str) -> str | None:
    sealed = (await conn.execute(select(secrets.c.value).where(secrets.c.name == name))).scalar()
    return None if sealed is None else box.open(sealed, purpose=name)


async def has_secret(conn: AsyncConnection, name: str) -> bool:
    found = await conn.execute(select(secrets.c.name).where(secrets.c.name == name))
    return found.first() is not None


async def delete_secret(conn: AsyncConnection, name: str) -> None:
    await conn.execute(delete(secrets).where(secrets.c.name == name))


async def delete_secrets_like(conn: AsyncConnection, prefix: str) -> int:
    # Compared as text rather than with LIKE, where `_` and `%` in a prefix would be wildcards and
    # case would not count.
    statement = delete(secrets).where(func.substr(secrets.c.name, 1, len(prefix)) == prefix)
    return (await conn.execute(statement)).rowcount


async def delete_all_secrets(conn: AsyncConnection) -> int:
    return (await conn.execute(delete(secrets))).rowcount
