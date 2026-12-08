"""Settings, Access: the tokens the owner makes for programs on the LAN, what each has done, and
revoking them, by the owner or by a program ending its own; the connector clients the owner
makes for cloud assistants to sign in through; and whether clients may register themselves, with
those that did."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from panoptes.api.auth import Code, Confirmation, PasskeyAnswer, Password, confirm_owner, session_of
from panoptes.api.params import path_id
from panoptes.auth.grants import Scope
from panoptes.oauth.clients import CLAUDE_CALLBACKS, connector_callback
from panoptes.store.audit import READS, REVOKE, Entry, recent, record
from panoptes.store.grants import (
    MAX_NAME,
    Grant,
    create_token_grant,
    ended_grants,
    grant_exists,
    grant_name,
    live_grants,
    revoke,
    revoke_all,
    revoking,
)
from panoptes.store.model import get_model_settings
from panoptes.store.oauth_clients import (
    StoredClient,
    create_connector,
    list_connectors,
    list_registered,
    registration_open,
    remove_client,
    set_registration,
)

router = APIRouter()

EXPIRIES = (30, 90, 365)
ACTIVITY_SHOWN = 50
_DAY_MS = 86_400_000
OWNER_SCOPE_REFUSED = (
    "A token made here cannot hold the owner scope, which only the Panoptes app holds."
)
NAME_RULE = f"A token's name is 1 to {MAX_NAME} characters, and holds no token or password."
NO_SUCH_GRANT = "There is no such token."
CONNECTOR_NAME_RULE = (
    f"A connector's name is 1 to {MAX_NAME} characters, and holds no token or password."
)
CALLBACK_RULE = (
    "A callback is an https:// address with a host name and a path, and no query, as the client "
    "documents it."
)
NO_SUCH_CONNECTOR = "There is no such client."
# Where each kind of connector sends the browser back to; another client's is the owner's to enter.
FIXED_CALLBACKS = {"claude": CLAUDE_CALLBACKS}


class NewToken(BaseModel):
    # Bounded well above the rule, which grant_name words for the owner.
    name: Annotated[str, StringConstraints(max_length=256)]
    scopes: Annotated[list[Scope], Field(max_length=3)]
    privacy: Literal["standard", "strict"]
    expires_days: Literal[30, 90, 365]
    password: Password | None = None
    code: Code | None = None
    passkey: PasskeyAnswer | None = None

    def confirmation(self) -> Confirmation:
        return Confirmation(password=self.password, code=self.code, passkey=self.passkey)


class NewConnector(BaseModel):
    name: Annotated[str, StringConstraints(max_length=256)]
    callback: Literal["claude", "other"]
    redirect_uri: Annotated[str, StringConstraints(max_length=2048)] | None = None
    password: Password | None = None
    code: Code | None = None
    passkey: PasskeyAnswer | None = None

    def confirmation(self) -> Confirmation:
        return Confirmation(password=self.password, code=self.code, passkey=self.passkey)


class RegistrationSwitch(BaseModel):
    on: bool
    password: Password | None = None
    code: Code | None = None
    passkey: PasskeyAnswer | None = None

    def confirmation(self) -> Confirmation:
        return Confirmation(password=self.password, code=self.code, passkey=self.passkey)


def _shown_client(client: StoredClient) -> dict[str, Any]:
    # Public, with no secret: a connector's id is what the owner pastes, and a registered
    # client's name is its own, shown as text beside its id.
    return {
        "client_id": client.client_id,
        "name": client.name,
        "redirect_uris": list(client.redirect_uris),
        "created_ms": client.created_ms,
        "last_used_ms": client.last_used_ms,
    }


def _callbacks(body: NewConnector) -> tuple[str, ...] | None:
    if body.callback == "other":
        entered = None if body.redirect_uri is None else connector_callback(body.redirect_uri)
        return None if entered is None else (entered,)
    # Claude's callbacks are fixed; one sent with them is refused rather than dropped unseen.
    return None if body.redirect_uri is not None else FIXED_CALLBACKS[body.callback]


def _shown(grant: Grant) -> dict[str, Any]:
    # Never a token or its hash: the token was answered once, when it was made.
    return {
        "id": grant.id,
        "name": grant.name,
        "kind": grant.kind,
        # An OAuth grant's client, shown beside its name, which the client chose for itself.
        "client_id": grant.client_id,
        "scopes": sorted(grant.scopes),
        "privacy": grant.privacy,
        "audience": grant.audience,
        "created_ms": grant.created_ms,
        "last_used_ms": grant.last_used_ms,
        "last_address": grant.last_address,
        "expires_ms": grant.expires_ms,
    }


def _ended(grant: Grant) -> dict[str, Any]:
    # Revoked, or past either expiry, whichever came first.
    if grant.revoked_ms is not None:
        return _shown(grant) | {"ended": "revoked", "ended_ms": grant.revoked_ms}
    ends = [grant.expires_ms, *([grant.idle_expires_ms] if grant.idle_expires_ms else [])]
    return _shown(grant) | {"ended": "expired", "ended_ms": min(ends)}


@router.get("/api/access")
async def read_access(request: Request) -> JSONResponse:
    session_of(request)
    state = request.app.state
    async with state.engine.connect() as conn:
        now_ms: int = state.clock()
        found = await live_grants(conn, now_ms)
        ended = await ended_grants(conn, now_ms)
        clients = await list_connectors(conn)
        registered = await list_registered(conn)
        registration = await registration_open(conn)
        privacy = (await get_model_settings(conn)).privacy
    shown_ended = sorted((_ended(g) for g in ended), key=lambda g: (-g["ended_ms"], -g["id"]))
    return JSONResponse(
        {
            "grants": [_shown(g) for g in found],
            "ended": shown_ended,
            "clients": [_shown_client(c) for c in clients],
            # For the form to say where each kind of connector is sent back to.
            "callbacks": {kind: list(uris) for kind, uris in FIXED_CALLBACKS.items()},
            "registration": registration,
            "registered": [_shown_client(c) for c in registered],
            "privacy": privacy,
            "expiries": list(EXPIRIES),
        }
    )


@router.post("/api/access/tokens")
async def make_token(body: NewToken, request: Request) -> JSONResponse:
    session = session_of(request)
    if Scope.OWNER in body.scopes:
        # Only the owner's own app holds it, through OAuth, never a token pasted into a program.
        raise HTTPException(status_code=422, detail=OWNER_SCOPE_REFUSED)
    name = grant_name(body.name)
    # Before the owner is asked to prove anything, so that a code is not spent on a name to fix.
    if name is None:
        raise HTTPException(status_code=422, detail=NAME_RULE)
    _account, now_ms = await confirm_owner(request, session, body.confirmation())
    async with request.app.state.engine.begin() as conn:
        grant, token = await create_token_grant(
            conn,
            name=name,
            scopes=frozenset(body.scopes),
            privacy=body.privacy,
            # A token made here is for the hub's own port; a connector reaches the public one
            # through OAuth.
            audience="lan",
            expires_ms=now_ms + body.expires_days * _DAY_MS,
            now_ms=now_ms,
        )
    return JSONResponse({"grant": _shown(grant), "token": token})


@router.post("/api/access/clients")
async def make_connector(body: NewConnector, request: Request) -> JSONResponse:
    session = session_of(request)
    name = grant_name(body.name)
    callbacks = _callbacks(body)
    # Before the owner is asked to prove anything, as for a token.
    if name is None:
        raise HTTPException(status_code=422, detail=CONNECTOR_NAME_RULE)
    if callbacks is None:
        raise HTTPException(status_code=422, detail=CALLBACK_RULE)
    _account, now_ms = await confirm_owner(request, session, body.confirmation())
    async with request.app.state.engine.begin() as conn:
        client = await create_connector(conn, name=name, redirect_uris=callbacks, now_ms=now_ms)
    return JSONResponse({"client": _shown_client(client)})


@router.post("/api/access/registration")
async def switch_registration(body: RegistrationSwitch, request: Request) -> JSONResponse:
    """Let clients register themselves, or stop them. Turning it off ends nothing the owner
    allowed; it stops new registrations, and new sign-ins by any registered client."""
    session = session_of(request)
    await confirm_owner(request, session, body.confirmation())
    async with request.app.state.engine.begin() as conn:
        await set_registration(conn, on=body.on)
    return JSONResponse({"registration": body.on})


@router.delete("/api/access/clients/{client_id}", status_code=204)
async def remove_oauth_client(client_id: str, request: Request) -> Response:
    session_of(request)
    state = request.app.state
    # Its grants end with the epoch turned, as any revocation's do.
    async with revoking(state.engine, state.data_dir) as (conn, rotation):
        removed = await remove_client(conn, client_id, state.clock(), rotation=rotation)
    if not removed:
        raise HTTPException(status_code=404, detail=NO_SUCH_CONNECTOR)
    return Response(status_code=204)


@router.delete("/api/access/{grant_id}", status_code=204)
async def revoke_token(grant_id: str, request: Request) -> Response:
    session_of(request)
    found = path_id(grant_id, NO_SUCH_GRANT)
    state = request.app.state
    async with revoking(state.engine, state.data_dir) as (conn, rotation):
        ended = await revoke(conn, found, state.clock(), rotation=rotation)
    if not ended:
        raise HTTPException(status_code=404, detail=NO_SUCH_GRANT)
    return Response(status_code=204)


@router.post("/api/access/revoke-all")
async def revoke_every_token(body: Confirmation, request: Request) -> JSONResponse:
    session = session_of(request)
    _account, now_ms = await confirm_owner(request, session, body)
    state = request.app.state
    async with revoking(state.engine, state.data_dir) as (conn, rotation):
        ended = await revoke_all(conn, now_ms, rotation=rotation)
    return JSONResponse({"ended": ended})


@router.get("/api/access/{grant_id}/activity")
async def read_activity(grant_id: str, request: Request) -> JSONResponse:
    session_of(request)
    found = path_id(grant_id, NO_SUCH_GRANT)
    async with request.app.state.engine.connect() as conn:
        if not await grant_exists(conn, found):
            raise HTTPException(status_code=404, detail=NO_SUCH_GRANT)
        calls = await recent(conn, found, ACTIVITY_SHOWN)
    # The record holds names and ids only, never what a program sent or was sent.
    return JSONResponse(
        {
            "calls": [
                {
                    "tool": call.tool,
                    "target": call.target,
                    "outcome": call.outcome,
                    "error_code": call.error_code,
                    "result_bytes": call.result_bytes,
                    "at_ms": call.at_ms,
                }
                for call in calls
            ]
        }
    )


async def revoke_own_grant(request: Request) -> Response:
    """A program's way to end the grant whose token it holds, as `pan logout` does, so that
    signing out leaves no token in force. The grant gate has found the grant already, so this
    revokes that one and no other, as the owner's Revoke would."""
    grant: Grant = request.scope["state"]["grant"]
    state = request.app.state
    now_ms: int = state.clock()
    async with revoking(state.engine, state.data_dir) as (conn, rotation):
        # Recorded with the revocation it records, and only when this call ended the grant: one
        # that raced it to the end leaves no row claiming this call did.
        if await revoke(conn, grant.id, now_ms, rotation=rotation):
            await record(
                conn,
                Entry(
                    grant_id=grant.id,
                    tool=REVOKE,
                    target=None,
                    result_bytes=None,
                    outcome="ok",
                    error_code=None,
                    at_ms=now_ms,
                ),
                reads=READS,
            )
    return Response(status_code=204)
