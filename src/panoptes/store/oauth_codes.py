"""Authorisation codes: made when the owner allows a client, redeemed once by that client alone."""

import base64
import hashlib
import hmac
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.auth.grants import Audience, Privacy, Scope
from panoptes.auth.sessions import token_hash
from panoptes.db.schema import oauth_codes

CODE_LIFETIME_MS = 60_000
# A redeemed code is kept a day, so that one presented again in that time is known for a replay
# and the grant it made is ended; after that it is refused as any unknown code is.
KEEP_REDEEMED_MS = 86_400_000


@dataclass(frozen=True)
class Allowed:
    """What the owner allowed, which the code is bound to."""

    client_id: str
    redirect_uri: str
    # The PKCE challenge, S256 of the client's verifier.
    challenge: str
    resource: str
    # The listener it was allowed on, which its resource alone cannot tell where both listeners
    # are published under one address.
    listener: Audience
    scopes: frozenset[Scope]
    privacy: Privacy


@dataclass(frozen=True)
class Redeemed:
    hash: str
    allowed: Allowed


@dataclass(frozen=True)
class Replayed:
    """A code redeemed before, and the grant that redemption made, which is to be ended."""

    grant_id: int | None


async def store_code(conn: AsyncConnection, code: str, allowed: Allowed, now_ms: int) -> None:
    await conn.execute(
        oauth_codes.insert().values(
            hash=token_hash(code),
            client_id=allowed.client_id,
            redirect_uri=allowed.redirect_uri,
            challenge=allowed.challenge,
            resource=allowed.resource,
            listener=allowed.listener,
            scopes=sorted(allowed.scopes),
            privacy=allowed.privacy,
            created_ms=now_ms,
            expires_ms=now_ms + CODE_LIFETIME_MS,
        )
    )


def s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _allowed(row: Any) -> Allowed:
    return Allowed(
        client_id=row.client_id,
        redirect_uri=row.redirect_uri,
        challenge=row.challenge,
        resource=row.resource,
        listener=row.listener,
        scopes=frozenset(Scope(word) for word in row.scopes),
        privacy=row.privacy,
    )


async def redeem_code(
    conn: AsyncConnection,
    code: str,
    *,
    client_id: str,
    redirect_uri: str,
    verifier: str,
    resource: str,
    listener: Audience,
    now_ms: int,
) -> Redeemed | Replayed | None:
    """The code's allowance, marked redeemed, when every binding matches and it was never used.

    A code redeemed before is a replay when it comes with its client, redirect and verifier, even
    from its own client retrying an answer it lost; without them it is refused as any unknown code
    is, so that whoever only saw a used code cannot end the grant made with it. A code sent with
    the wrong client, redirect, resource, listener or verifier is refused and left as it was, so
    that a thief without the verifier cannot spend it before the client does.
    """
    found = token_hash(code)
    # A write that changes nothing, first, so that two exchanges of one code are serialised: the
    # second reads the first's redemption, and the grant it made, rather than an unused code.
    await conn.execute(
        update(oauth_codes).where(oauth_codes.c.hash == found).values(hash=oauth_codes.c.hash)
    )
    row = (await conn.execute(select(oauth_codes).where(oauth_codes.c.hash == found))).first()
    if row is None:
        return None
    allowed = _allowed(row)
    holder = (
        allowed.client_id == client_id
        and allowed.redirect_uri == redirect_uri
        and hmac.compare_digest(allowed.challenge, s256(verifier))
    )
    if row.consumed_ms is not None:
        return Replayed(row.grant_id) if holder else None
    bound = (
        holder
        and row.expires_ms > now_ms
        and allowed.resource == resource
        and allowed.listener == listener
    )
    if not bound:
        return None
    await conn.execute(
        update(oauth_codes).where(oauth_codes.c.hash == found).values(consumed_ms=now_ms)
    )
    return Redeemed(found, allowed)


async def link_code(conn: AsyncConnection, code_hash: str, grant_id: int) -> None:
    """Note the grant a redeemed code made, for a replay of it to end."""
    await conn.execute(
        update(oauth_codes).where(oauth_codes.c.hash == code_hash).values(grant_id=grant_id)
    )


def prunable(now_ms: int) -> ColumnElement[bool]:
    """The codes past any use: unused past their minute, and redeemed ones past the day kept."""
    c = oauth_codes.c
    return or_(
        (c.consumed_ms.is_(None) & (c.expires_ms <= now_ms)),
        c.created_ms < now_ms - KEEP_REDEEMED_MS,
    )
