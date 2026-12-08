"""The authorisation server's endpoints: authorisation, tokens, revocation and, while the owner
allows it, registration (RFC 6749, 7636, 7009, 7591, 8707 and 9207), for public clients with PKCE
and nothing else.

Each listener offers them only where its address is set, and names itself by that address as the
issuer and its `/mcp` as the one resource, so that a grant asked for on one listener works only
there. Nothing a client sends is repeated in a refusal, and no code, token or verifier is logged.
"""

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse

from panoptes.api.guard import LISTENER_KEY, NOT_FOUND, configured_origin
from panoptes.auth.grants import Audience, Scope, UnknownScope, parse_scopes
from panoptes.oauth.clients import (
    CLAUDE_CALLBACKS,
    Client,
    Refused,
    admit_client,
    owner_allowed,
    resolve_client,
)
from panoptes.oauth.consent import CONSENT_COOKIE, LIFETIME_MS, Asking, Consents, new_request_id
from panoptes.oauth.provider import Refusal, exchange_code, refresh, revoke_token
from panoptes.oauth.registration import BAD_REDIRECT, Registration, read_request, registration
from panoptes.store.grants import Issued
from panoptes.store.oauth_clients import register_client, registration_open

router = APIRouter()

# RFC 7636: a verifier of 43 to 128 unreserved characters, and S256 of one is 43 of base64url.
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
# Far beyond what a client sends: it is echoed back in the redirect, so it is bounded.
MAX_STATE = 512
MAX_SCOPE = 64

_NO_STORE = {"cache-control": "no-store", "pragma": "no-cache"}

UNKNOWN_CLIENT = (
    "The program that sent you here is not one this hub knows, or asked to send you somewhere "
    "it may not. Nothing was done; check the connector's client id in Settings, Access."
)
REGISTRATION_OFF = (
    "Registration is off, so a program that registered itself cannot be allowed anything new. "
    "Nothing was done; turn registration on in Settings, Access, if you are connecting it."
)
RAN_OUT = (
    "The program that sent you here registered itself more than a day ago and was never allowed "
    "anything, so its registration has run out. Nothing was done; it can register again."
)
# What the owner is told when a client is refused before anything is done for it.
REFUSED_PAGES = {
    Refused.UNKNOWN_CLIENT: UNKNOWN_CLIENT,
    Refused.BAD_REDIRECT: UNKNOWN_CLIENT,
    Refused.REGISTRATION_OFF: REGISTRATION_OFF,
    Refused.RAN_OUT: RAN_OUT,
}
NOT_A_FORM = "The request must be a form, with each parameter given once."
MISSING = "A parameter the request needs is missing or not valid."
INVALID_CLIENT = Refusal("invalid_client", "The client is not one this hub knows.", 401)
INVALID_REQUEST = Refusal("invalid_request", MISSING)
NOT_THIS_RESOURCE = Refusal("invalid_target", "The resource is not this listener's /mcp.")
UNSUPPORTED = Refusal("unsupported_grant_type", "Only authorization_code and refresh_token.")
FULL = Refusal(
    "access_denied",
    "This hub holds as many registered clients as it allows. Its owner can remove one in "
    "Settings, Access.",
    403,
)


def resource_of(origin: str) -> str:
    return f"{origin}/mcp"


def redirect_to(redirect_uri: str, params: Mapping[str, str | None]) -> str:
    """The client's callback with the response's parameters. A callback the hub accepts has no
    query of its own, so these are its whole query."""
    return f"{redirect_uri}?{urlencode({k: v for k, v in params.items() if v is not None})}"


# RFC 6749: scope words joined by single spaces, the only shape a client sends.
_SCOPE = re.compile(r"[a-z]+(?: [a-z]+)*")


def _scopes(text: str) -> frozenset[Scope] | None:
    """The scopes asked for, `read` among them, or None for a list this hub refuses."""
    if text == "":
        return frozenset({Scope.READ})
    if len(text) > MAX_SCOPE or not _SCOPE.fullmatch(text):
        return None
    try:
        return parse_scopes(text)
    except UnknownScope:
        return None


def _not_offered() -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": NOT_FOUND})


def _pairs(text: str) -> dict[str, str] | None:
    """The parameters, or None when one is given twice or the text cannot be read."""
    try:
        pairs = parse_qsl(text, keep_blank_values=True, errors="strict")
    except UnicodeDecodeError, ValueError:
        return None
    found = dict(pairs)
    return found if len(found) == len(pairs) else None


def _first(text: str, name: str) -> str | None:
    # Only to find the client before anything else; a second copy is refused right after.
    try:
        values = [value for key, value in parse_qsl(text, errors="strict") if key == name]
    except UnicodeDecodeError, ValueError:
        return None
    return values[0] if len(values) == 1 else None


@router.get("/oauth/authorize", include_in_schema=False)
async def authorize(request: Request) -> Response:
    origin = configured_origin(request)
    if origin is None:
        return _not_offered()
    state = request.app.state
    query = bytes(request.scope.get("query_string", b"")).decode("latin-1")
    client_id, redirect_uri = _first(query, "client_id"), _first(query, "redirect_uri")
    # Before anything else, so that nothing is done for, or sent to, a client the hub does not
    # know or a callback it may not use: told to the owner instead.
    async with state.engine.connect() as conn:
        admitted = await admit_client(conn, client_id, redirect_uri, now_ms=state.clock())
    if isinstance(admitted, Refused) or redirect_uri is None:
        # A page for the owner, whose browser shows it as it stands.
        page = REFUSED_PAGES[admitted] if isinstance(admitted, Refused) else UNKNOWN_CLIENT
        return PlainTextResponse(page, status_code=400, headers=_NO_STORE)
    params = _pairs(query)
    # Sent back whatever else is wrong, so that the client can tell the answer is to its own
    # request: unless it is itself given twice, or longer than any client sends.
    given_state = _first(query, "state")
    if given_state is not None and len(given_state) > MAX_STATE:
        given_state = None
        params = None

    def back(error: str) -> Response:
        url = redirect_to(redirect_uri, {"error": error, "state": given_state, "iss": origin})
        return RedirectResponse(url, status_code=302, headers=_NO_STORE)

    if params is None:
        return back("invalid_request")
    if params.get("response_type") != "code":
        return back("unsupported_response_type")
    challenge = params.get("code_challenge", "")
    if params.get("code_challenge_method") != "S256" or not _CHALLENGE.fullmatch(challenge):
        return back("invalid_request")
    resource = params.get("resource", resource_of(origin))
    if resource != resource_of(origin):
        return back("invalid_target")
    scopes = _scopes(params.get("scope", ""))
    if scopes is None or (Scope.OWNER in scopes and not owner_allowed(admitted.client_id)):
        return back("invalid_scope")
    listener: Audience = request.scope[LISTENER_KEY]
    consents: Consents = state.consents
    handle = consents.open(
        Asking(
            id=new_request_id(),
            client_id=admitted.client_id,
            redirect_uri=redirect_uri,
            challenge=challenge,
            resource=resource,
            audience=listener,
            issuer=origin,
            scopes=scopes,
            state=given_state,
            opened_ms=state.clock(),
        )
    )
    # To the consent page with nothing in its address: the handle is in the cookie alone, which
    # the browser sends only to this host, and only from its own pages.
    response = RedirectResponse("/connect", status_code=302, headers=_NO_STORE)
    response.set_cookie(
        CONSENT_COOKIE,
        handle,
        max_age=LIFETIME_MS // 1000,
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )
    return response


def _refused(refusal: Refusal) -> JSONResponse:
    return JSONResponse(
        status_code=refusal.status,
        content={"error": refusal.error, "error_description": refusal.description},
        headers=_NO_STORE,
    )


def _issued(issued: Issued) -> JSONResponse:
    return JSONResponse(
        {
            "access_token": issued.access_token,
            "token_type": "Bearer",
            "expires_in": issued.expires_in_s,
            "refresh_token": issued.refresh_token,
            "scope": " ".join(sorted(issued.grant.scopes)),
        },
        headers=_NO_STORE,
    )


async def _form(request: Request) -> dict[str, str] | None:
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind != "application/x-www-form-urlencoded":
        return None
    try:
        text = (await request.body()).decode("ascii")
    except UnicodeDecodeError:
        return None
    return _pairs(text)


async def _client(request: Request, form: Mapping[str, str]) -> Client | None:
    client_id = form.get("client_id")
    if client_id is None:
        return None
    async with request.app.state.engine.connect() as conn:
        return await resolve_client(conn, client_id)


@router.post("/oauth/token", include_in_schema=False)
async def token(request: Request) -> Response:
    origin = configured_origin(request)
    if origin is None:
        return _not_offered()
    form = await _form(request)
    if form is None:
        return _refused(Refusal("invalid_request", NOT_A_FORM))
    # Looked up again on every exchange, so that a connector removed meanwhile is not served.
    client = await _client(request, form)
    if client is None:
        return _refused(INVALID_CLIENT)
    resource = form.get("resource", resource_of(origin))
    if resource != resource_of(origin):
        return _refused(NOT_THIS_RESOURCE)
    state = request.app.state
    listener: Audience = request.scope[LISTENER_KEY]
    common: dict[str, Any] = {"audience": listener, "now_ms": state.clock()}
    answer: Issued | Refusal
    match form.get("grant_type"):
        case "authorization_code":
            code, redirect_uri = form.get("code"), form.get("redirect_uri")
            verifier = form.get("code_verifier", "")
            if not code or not redirect_uri or not _VERIFIER.fullmatch(verifier):
                return _refused(INVALID_REQUEST)
            answer = await exchange_code(
                state.engine,
                state.data_dir,
                client=client,
                code=code,
                redirect_uri=redirect_uri,
                verifier=verifier,
                resource=resource,
                **common,
            )
        case "refresh_token":
            refresh_token = form.get("refresh_token")
            if not refresh_token:
                return _refused(INVALID_REQUEST)
            scopes = _scopes(form["scope"]) if "scope" in form else None
            if "scope" in form and scopes is None:
                return _refused(Refusal("invalid_scope", "The scope asked for is not known."))
            answer = await refresh(
                state.engine,
                state.data_dir,
                client=client,
                token=refresh_token,
                scopes=scopes,
                **common,
            )
        case None:
            return _refused(INVALID_REQUEST)
        case _:
            return _refused(UNSUPPORTED)
    return _refused(answer) if isinstance(answer, Refusal) else _issued(answer)


@router.post("/oauth/revoke", include_in_schema=False)
async def revoke(request: Request) -> Response:
    if configured_origin(request) is None:
        return _not_offered()
    form = await _form(request)
    if form is None or not form.get("token"):
        return _refused(Refusal("invalid_request", NOT_A_FORM if form is None else MISSING))
    client = await _client(request, form)
    if client is None:
        return _refused(INVALID_CLIENT)
    state = request.app.state
    await revoke_token(
        state.engine, state.data_dir, client=client, token=form["token"], now_ms=state.clock()
    )
    # The same answer whether or not the token was this client's, or anything at all (RFC 7009).
    return Response(status_code=200, headers=_NO_STORE)


@router.post("/oauth/register", include_in_schema=False)
async def register(request: Request) -> Response:
    origin = configured_origin(request)
    state = request.app.state
    async with state.engine.connect() as conn:
        on = await registration_open(conn)
    # Not found while off, as on a hub that never offered it.
    if origin is None or not on:
        return _not_offered()
    found = read_request(request.headers.get("content-type", ""), await request.body())
    asked = registration(found) if isinstance(found, dict) else found
    if not isinstance(asked, Registration):
        return _refused(asked)
    now_ms: int = state.clock()
    async with state.engine.begin() as conn:
        client = await register_client(
            conn,
            name=asked.name,
            redirect_uris=asked.redirect_uris,
            now_ms=now_ms,
            reserved=frozenset(CLAUDE_CALLBACKS),
        )
    match client:
        case "off":
            # Turned off since the check above.
            return _not_offered()
        case "full":
            return _refused(FULL)
        case "taken":
            return _refused(BAD_REDIRECT)
    # As RFC 7591 answers, with what was registered in place of what was asked, and no secret:
    # the client is public, and inert until the owner allows it on the consent page.
    return JSONResponse(
        {
            "client_id": client.client_id,
            "client_id_issued_at": now_ms // 1000,
            "client_name": client.name,
            "redirect_uris": list(client.redirect_uris),
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
        status_code=201,
        headers=_NO_STORE,
    )
