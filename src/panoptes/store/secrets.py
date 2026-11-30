"""Values kept sealed in the `secrets` table, each under its own name as its purpose."""

from urllib.parse import parse_qsl, unquote, urlsplit

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox, SecretUnreadable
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


# A part of an address is held only when it looks like a token: long, with letters and digits.
# An ordinary word in a channel's path (`/webhook/notifications`) would otherwise vanish from
# every log line of every source.
MIN_ADDRESS_PART = 16


def looks_secret(part: str) -> bool:
    return (
        len(part) >= MIN_ADDRESS_PART
        and any(ch.isdigit() for ch in part)
        and any(ch.isalpha() for ch in part)
    )


async def held_secrets(conn: AsyncConnection, box: SecretBox) -> list[str]:
    """Every secret the hub holds, opened, with the password and the token-like parts of those
    that are addresses, for the redactor to take out of a log line that prints one whole.

    A secret that will not open (a changed key) is left out: it is no longer one the hub could
    send anywhere, and the log text is redacted by its shape all the same."""
    found: list[str] = []
    for name, sealed in await conn.execute(select(secrets.c.name, secrets.c.value)):
        try:
            value = box.open(sealed, purpose=name)
        except SecretUnreadable:
            continue
        found.append(value)
        try:
            parts = urlsplit(value)
        except ValueError:
            continue
        if parts.scheme and parts.netloc:
            # An Apprise URL or a monitor's address carries its secret in its password, or in a
            # part of its path or query that looks like a token.
            if parts.password:
                found += [parts.password, unquote(parts.password)]
            pieces = [*parts.path.split("/"), *(v for _, v in parse_qsl(parts.query))]
            found += [piece for piece in pieces if looks_secret(piece)]
    return found
