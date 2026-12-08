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

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.auth.grants import Audience, Privacy, Scope, new_code
from panoptes.oauth.clients import Client, owner_allowed
from panoptes.oauth.consent import Asking
from panoptes.store.audit import (
    CODE,
    OAUTH_REFRESH,
    OAUTH_TOKEN,
    READS,
    REPLAYED,
    REUSED,
    REVOKE,
    Entry,
    record,
)
from panoptes.store.grants import (
    Issued,
    RefreshRefused,
    Reused,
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
    if Scope.OWNER in scopes:
        # Refused at /oauth/authorize already; here too, since a code is where a grant begins.
        if not owner_allowed(asking.client_id):
            raise ValueError("Only the owner's own app may hold the owner scope.")
        # The owner's own app shows the owner's own hub; Strict would only hide their words.
        privacy = "standard"
    code = new_code()
    allowed = Allowed(
        client_id=asking.client_id,
        redirect_uri=asking.redirect_uri,
        challenge=asking.challenge,
        resource=asking.resource,
        listener=asking.audience,
        scopes=scopes | {Scope.READ},
        privacy=privacy,
    )
    async with engine.begin() as conn:
        await store_code(conn, code, allowed, now_ms)
    return code


async def _record(
    conn: AsyncConnection,
    grant_id: int,
    tool: str,
    now_ms: int,
    *,
    target: str | None = None,
    refused: str | None = None,
) -> None:
    # In the transaction of the step it records, so that a row says only what was committed.
    await record(
        conn,
        Entry(
            grant_id=grant_id,
            tool=tool,
            target=target,
            result_bytes=None,
            outcome="ok" if refused is None else "refused",
            error_code=refused,
            at_ms=now_ms,
        ),
        reads=READS,
    )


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
            listener=audience,
            now_ms=now_ms,
        )
        if isinstance(redeemed, Replayed):
            # OAuth 2.1: the tokens a replayed code was exchanged for are revoked, since either
            # the code was stolen with its verifier or its client cannot tell what it already
            # holds.
            grant_id = redeemed.grant_id
            if grant_id is not None and await revoke(conn, grant_id, now_ms, rotation=rotation):
                await _record(conn, grant_id, OAUTH_TOKEN, now_ms, target=CODE, refused=REPLAYED)
                logger.warning(
                    "An authorisation code was presented again, so grant %d, made with it, was "
                    "ended; its program signs in again.",
                    grant_id,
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
        await _record(conn, issued.grant.id, OAUTH_TOKEN, now_ms, target=CODE)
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
            await _record(conn, refreshed.grant.id, OAUTH_REFRESH, now_ms)
            return refreshed
        if isinstance(refreshed, Reused):
            await _record(conn, refreshed.grant_id, OAUTH_REFRESH, now_ms, refused=REUSED)
    if isinstance(refreshed, Reused):
        logger.warning(
            "A refresh token already used was presented again, so grant %d, which it belonged "
            "to, was ended; its program signs in again.",
            refreshed.grant_id,
        )
        return INVALID_GRANT
    return INVALID_SCOPE if refreshed is RefreshRefused.WIDER else INVALID_GRANT


async def revoke_token(
    engine: AsyncEngine, data_dir: Path, *, client: Client, token: str, now_ms: int
) -> None:
    """End the grant an access or refresh token of this client belongs to. RFC 7009 answers the
    same whether or not there was one, so nothing is returned."""
    async with revoking(engine, data_dir) as (conn, rotation):
        grant = await oauth_grant_of(conn, token)
        if (
            grant is not None
            and grant.client_id == client.client_id
            and await revoke(conn, grant.id, now_ms, rotation=rotation)
        ):
            await _record(conn, grant.id, REVOKE, now_ms)
