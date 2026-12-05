import ipaddress
from dataclasses import dataclass, replace
from typing import Any, Literal

from sqlalchemy import ColumnElement, delete, select, true, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.auth.grants import Audience, Privacy, Scope, new_owner_token
from panoptes.auth.sessions import TOUCH_EVERY_MS, token_hash
from panoptes.db.schema import grant_tokens, grants

GrantKind = Literal["token", "oauth"]
# A refresh token is only ever exchanged at the token endpoint, never presented to `/mcp`.
_BEARER_TYPES = ("owner", "access")


@dataclass(frozen=True)
class Grant:
    id: int
    kind: GrantKind
    client_id: str | None
    name: str
    scopes: frozenset[Scope]
    privacy: Privacy
    audience: Audience
    created_ms: int
    last_used_ms: int | None
    last_address: str | None
    expires_ms: int
    idle_expires_ms: int | None
    revoked_ms: int | None


_COLUMNS = (
    grants.c.id,
    grants.c.kind,
    grants.c.client_id,
    grants.c.name,
    grants.c.scopes,
    grants.c.privacy,
    grants.c.audience,
    grants.c.created_ms,
    grants.c.last_used_ms,
    grants.c.last_address,
    grants.c.expires_ms,
    grants.c.idle_expires_ms,
    grants.c.revoked_ms,
)


def _grant(row: Any) -> Grant:
    return Grant(
        id=row.id,
        kind=row.kind,
        client_id=row.client_id,
        name=row.name,
        # A word this version does not know (only a hand edit can store one) raises rather than
        # being dropped, so that every use of the grant fails instead of being judged by a set of
        # scopes the row does not hold.
        scopes=frozenset(Scope(word) for word in row.scopes),
        privacy=row.privacy,
        audience=row.audience,
        created_ms=row.created_ms,
        last_used_ms=row.last_used_ms,
        last_address=row.last_address,
        expires_ms=row.expires_ms,
        idle_expires_ms=row.idle_expires_ms,
        revoked_ms=row.revoked_ms,
    )


async def create_token_grant(
    conn: AsyncConnection,
    *,
    name: str,
    scopes: frozenset[Scope],
    privacy: Privacy,
    audience: Audience,
    expires_ms: int,
    now_ms: int,
) -> tuple[Grant, str]:
    """A grant for an owner-made token, and the token, which is returned here and never again."""
    token = new_owner_token()
    row = (
        await conn.execute(
            grants.insert()
            .values(
                kind="token",
                name=name,
                scopes=sorted(scopes | {Scope.READ}),
                privacy=privacy,
                audience=audience,
                created_ms=now_ms,
                expires_ms=expires_ms,
            )
            .returning(*_COLUMNS)
        )
    ).one()
    await conn.execute(
        grant_tokens.insert().values(
            hash=token_hash(token), grant_id=row.id, type="owner", expires_ms=expires_ms
        )
    )
    return _grant(row), token


async def grant_for_bearer(
    conn: AsyncConnection,
    token: str,
    audience: Audience,
    now_ms: int,
    *,
    address: str | None = None,
) -> Grant | None:
    """The live grant a bearer token belongs to, if it was made for this listener.

    The address the call came from is kept with its last use, and written only when that is; text
    that is not an address is kept as none.
    """
    row = (
        await conn.execute(
            select(*_COLUMNS)
            .join(grant_tokens, grant_tokens.c.grant_id == grants.c.id)
            .where(
                grant_tokens.c.hash == token_hash(token),
                grant_tokens.c.type.in_(_BEARER_TYPES),
                grant_tokens.c.spent_ms.is_(None),
                grant_tokens.c.expires_ms > now_ms,
                grants.c.audience == audience,
                grants.c.revoked_ms.is_(None),
                grants.c.expires_ms > now_ms,
                grants.c.idle_expires_ms.is_(None) | (grants.c.idle_expires_ms > now_ms),
            )
        )
    ).first()
    if row is None:
        return None
    found = _grant(row)
    # As with sessions, so that a busy program does not make every call a database write.
    if found.last_used_ms is not None and now_ms - found.last_used_ms < TOUCH_EVERY_MS:
        return found
    last_address = found.last_address if address is None else _address(address)
    await conn.execute(
        update(grants)
        .where(grants.c.id == found.id)
        .values(last_used_ms=now_ms, last_address=last_address)
    )
    return replace(found, last_used_ms=now_ms, last_address=last_address)


def _address(given: str) -> str | None:
    # The Access page shows it, so only an address is kept, never whatever a client or a proxy
    # wrote in its place.
    try:
        return str(ipaddress.ip_address(given))
    except ValueError:
        return None


async def list_grants(conn: AsyncConnection) -> list[Grant]:
    """Every grant, revoked and expired ones among them, in the order they were made."""
    rows = await conn.execute(select(*_COLUMNS).order_by(grants.c.created_ms, grants.c.id))
    return [_grant(row) for row in rows]


async def _end(conn: AsyncConnection, which: ColumnElement[bool], now_ms: int) -> list[int]:
    # Every revocation comes here, so that what must change with one changes in its transaction.
    ended = (
        (
            await conn.execute(
                update(grants)
                .where(which, grants.c.revoked_ms.is_(None))
                .values(revoked_ms=now_ms)
                .returning(grants.c.id)
            )
        )
        .scalars()
        .all()
    )
    if ended:
        await conn.execute(delete(grant_tokens).where(grant_tokens.c.grant_id.in_(ended)))
    return list(ended)


async def revoke(conn: AsyncConnection, grant_id: int, now_ms: int) -> bool:
    """End one grant and its tokens; False if it names no grant that was still live."""
    return bool(await _end(conn, grants.c.id == grant_id, now_ms))


async def revoke_all(conn: AsyncConnection, now_ms: int) -> int:
    """End every grant and its tokens, and say how many were still live."""
    return len(await _end(conn, true(), now_ms))
