"""What the authorisation server does once a request has been read: issue a code for what the
owner allowed, exchange it for a grant, refresh and revoke, each over the store in one transaction.

The SDK's handlers are not used: they look a code or a refresh token up and exchange it in two
steps, compare redirects after parsing them, read the wall clock, cannot send `iss` with a
redirect (RFC 9207), and refuse a public client's revocation without a secret. These are written
over Panoptes's store instead, each check and its consumption in the one transaction, and every
revocation through `revoking()` so that the grants epoch turns with it.
"""

import logging
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.auth.grants import Audience, Privacy, Scope, new_code
from panoptes.oauth.clients import Client
from panoptes.oauth.consent import Asking
from panoptes.store.grants import (
    Issued,
    RefreshRefused,
    create_oauth_grant,
    grant_name,
    oauth_grant_of,
    refresh_grant,
    revoke,
    revoking,
)
from panoptes.store.oauth_clients import touch_client
from panoptes.store.oauth_codes import (
    Allowed,
    Replayed,
    link_code,
    redeem_code,
    store_code,
)

logger = logging.getLogger(__name__)

# The name a grant is listed under when its client's own would not pass the checks a token's
# name does; the Access page shows the client id beside it either way.
UNNAMED = "An assistant"


@dataclass(frozen=True)
class Refusal:
    """An OAuth error, as RFC 6749 names it, and the status it is answered with."""

    error: str
    description: str
    status: int = 400


INVALID_GRANT = Refusal("invalid_grant", "The code or token is not valid, or has been used.")
INVALID_SCOPE = Refusal("invalid_scope", "The scope asked for is more than the grant holds.")


async def issue_code(
    engine: AsyncEngine,
    asking: Asking,
    *,
    scopes: frozenset[Scope],
    privacy: Privacy,
    now_ms: int,
) -> str:
    """A code bound to what the owner allowed of the request, returned here and never again."""
    code = new_code()
    allowed = Allowed(
        client_id=asking.client_id,
        redirect_uri=asking.redirect_uri,
        challenge=asking.challenge,
        resource=asking.resource,
        scopes=scopes | {Scope.READ},
        privacy=privacy,
    )
    async with engine.begin() as conn:
        await store_code(conn, code, allowed, now_ms)
    return code


async def exchange_code(
    engine: AsyncEngine,
    data_dir: Path,
    *,
    client: Client,
    code: str,
    redirect_uri: str,
    verifier: str,
    resource: str,
    audience: Audience,
    now_ms: int,
) -> Issued | Refusal:
    async with revoking(engine, data_dir) as (conn, rotation):
        redeemed = await redeem_code(
            conn,
            code,
            client_id=client.client_id,
            redirect_uri=redirect_uri,
            verifier=verifier,
            resource=resource,
            now_ms=now_ms,
        )
        if isinstance(redeemed, Replayed):
            # OAuth 2.1: the tokens a replayed code was exchanged for are revoked, since either
            # the code was stolen or its client cannot tell what it already holds.
            if redeemed.grant_id is not None and await revoke(
                conn, redeemed.grant_id, now_ms, rotation=rotation
            ):
                logger.warning(
                    "An authorisation code was presented again, so grant %d, made with it, was "
                    "ended; its program signs in again.",
                    redeemed.grant_id,
                )
            return INVALID_GRANT
        if redeemed is None:
            return INVALID_GRANT
        issued = await create_oauth_grant(
            conn,
            client_id=client.client_id,
            name=grant_name(client.name) or UNNAMED,
            scopes=redeemed.allowed.scopes,
            privacy=redeemed.allowed.privacy,
            audience=audience,
            now_ms=now_ms,
        )
        await link_code(conn, redeemed.hash, issued.grant.id)
        await touch_client(conn, client.client_id, now_ms)
    return issued


async def refresh(
    engine: AsyncEngine,
    data_dir: Path,
    *,
    client: Client,
    token: str,
    scopes: frozenset[Scope] | None,
    audience: Audience,
    now_ms: int,
) -> Issued | Refusal:
    async with revoking(engine, data_dir) as (conn, rotation):
        refreshed = await refresh_grant(
            conn,
            token,
            client_id=client.client_id,
            audience=audience,
            scopes=scopes,
            now_ms=now_ms,
            rotation=rotation,
        )
        if isinstance(refreshed, Issued):
            await touch_client(conn, client.client_id, now_ms)
            return refreshed
    if refreshed is RefreshRefused.REUSED:
        logger.warning(
            "A refresh token already used was presented again, so the grant it belonged to was "
            "ended; its program signs in again."
        )
    return INVALID_SCOPE if refreshed is RefreshRefused.WIDER else INVALID_GRANT


async def revoke_token(
    engine: AsyncEngine, data_dir: Path, *, client: Client, token: str, now_ms: int
) -> None:
    """End the grant an access or refresh token of this client belongs to. RFC 7009 answers the
    same whether or not there was one, so nothing is returned."""
    async with revoking(engine, data_dir) as (conn, rotation):
        grant = await oauth_grant_of(conn, token)
        if grant is not None and grant.client_id == client.client_id:
            await revoke(conn, grant.id, now_ms, rotation=rotation)
