"""The documents an OAuth client reads before it can ask for a grant: the resource's (RFC 9728)
and the authorisation server's (RFC 8414).

Each listener publishes its own, built from the address set for it, never from a request's
`Host`, so that a grant asked for on one listener names that listener alone. Where no address is
set the documents are not found, and OAuth is not offered there. Both say nothing about the hub
beyond where to sign in, and the server's names its registration endpoint only while the owner
lets clients register themselves.
"""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from panoptes.api.guard import NOT_FOUND, RESOURCE_DOCUMENT, SERVER_DOCUMENT, configured_origin
from panoptes.auth.grants import Scope
from panoptes.store.oauth_clients import registration_open

router = APIRouter()

SCOPES = [scope.value for scope in Scope]


def resource_document(origin: str) -> dict[str, Any]:
    return {
        "resource": f"{origin}/mcp",
        "authorization_servers": [origin],
        "scopes_supported": SCOPES,
        "bearer_methods_supported": ["header"],
        "resource_name": "Panoptes",
    }


def server_document(origin: str, *, registration: bool = False) -> dict[str, Any]:
    # A registration endpoint only while the owner allows it; otherwise clients are known by the
    # hub's allowlist alone.
    found = {
        "issuer": origin,
        "authorization_endpoint": f"{origin}/oauth/authorize",
        "token_endpoint": f"{origin}/oauth/token",
        "revocation_endpoint": f"{origin}/oauth/revoke",
        "scopes_supported": SCOPES,
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        # Public clients alone, with PKCE in place of a secret.
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        # Known by the URL of their document, which the hub recognises without fetching it.
        "client_id_metadata_document_supported": True,
        # Every answer sent back to a client names the hub (RFC 9207), so that a client talking
        # to several servers can tell whose it is; Codex presents its shared document only then.
        "authorization_response_iss_parameter_supported": True,
    }
    if registration:
        found["registration_endpoint"] = f"{origin}/oauth/register"
    return found


def _answer(document: dict[str, Any] | None) -> JSONResponse:
    if document is None:
        return JSONResponse(status_code=404, content={"detail": NOT_FOUND})
    # Not kept by any cache: a client fetches them once when it connects, and a copy kept past a
    # change of address, or of the registration switch, would mislead it.
    return JSONResponse(document, headers={"cache-control": "no-store"})


@router.get(f"{RESOURCE_DOCUMENT}/mcp", include_in_schema=False)
@router.get(RESOURCE_DOCUMENT, include_in_schema=False)
async def protected_resource(request: Request) -> JSONResponse:
    origin = configured_origin(request)
    return _answer(None if origin is None else resource_document(origin))


@router.get(SERVER_DOCUMENT, include_in_schema=False)
async def authorization_server(request: Request) -> JSONResponse:
    origin = configured_origin(request)
    if origin is None:
        return _answer(None)
    try:
        async with request.app.state.engine.connect() as conn:
            registration = await registration_open(conn)
    except SQLAlchemyError:
        # Said as off when the switch cannot be read, so that nobody is pointed at an endpoint
        # the hub may not offer.
        registration = False
    return _answer(server_document(origin, registration=registration))
