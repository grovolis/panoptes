"""Values kept sealed in the `secrets` table, each under its own name as its purpose."""

import re
from dataclasses import dataclass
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


# A part of an address is held only when it looks like a token, so that an ordinary word in a
# channel's path (`/webhook/notifications`) does not vanish from every log line of every source.
MIN_ADDRESS_PART = 16
LONG_ADDRESS_PART = 24
_TOKEN_CHARACTERS = re.compile(r"[A-Za-z0-9_-]+")


def looks_secret(part: str) -> bool:
    """At least 16 characters with two of lower case, upper case and digits, or 24 of a token's
    characters; a lower-case word under 24, with its dashes and underscores, is a word."""
    if len(part) < MIN_ADDRESS_PART:
        return False
    kinds = sum(
        (
            any(ch.islower() for ch in part),
            any(ch.isupper() for ch in part),
            any(ch.isdigit() for ch in part),
        )
    )
    if kinds >= 2:
        return True
    return len(part) >= LONG_ADDRESS_PART and _TOKEN_CHARACTERS.fullmatch(part) is not None


@dataclass(frozen=True)
class HeldSecrets:
    """The secrets the hub holds, whole, and the token-like parts of those that are addresses,
    which are matched only as whole tokens."""

    whole: list[str]
    parts: list[str]


async def held_secrets(conn: AsyncConnection, box: SecretBox) -> HeldSecrets:
    """Every secret the hub holds, opened, with the password and the token-like parts of the
    path and query of those that are addresses, for the redactor to take out of a log line that
    prints one.

    A secret that will not open (a changed key) is left out: it is no longer one the hub could
    send anywhere, and the log text is redacted by its shape all the same."""
    whole: list[str] = []
    parts_found: list[str] = []
    for name, sealed in await conn.execute(select(secrets.c.name, secrets.c.value)):
        try:
            value = box.open(sealed, purpose=name)
        except SecretUnreadable:
            continue
        whole.append(value)
        try:
            parts = urlsplit(value)
        except ValueError:
            continue
        if parts.scheme and parts.netloc:
            # An Apprise URL or a monitor's address carries its secret in its password, or in a
            # part of its path or query that looks like a token.
            if parts.password:
                whole += [parts.password, unquote(parts.password)]
            pieces = [*parts.path.split("/"), *(v for _, v in parse_qsl(parts.query))]
            parts_found += [piece for piece in pieces if looks_secret(piece)]
    return HeldSecrets(whole, parts_found)
