"""What every request under /api/ passes before it reaches a route.

The guard is middleware rather than a dependency on each route, so that a route is protected by
being registered at all: one added without a thought for sign-in still needs a session.
"""

import hmac
import logging

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.status import WS_1008_POLICY_VIOLATION
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from panoptes.api.forwarded import PEER_KEY
from panoptes.auth.sessions import CSRF_COOKIE, SESSION_COOKIE, TOUCH_EVERY_MS, token_hash
from panoptes.store.auth import StoredSession, get_session, touch_session

PUBLIC: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/health"),
        ("GET", "/api/auth/state"),
        ("POST", "/api/auth/sign-in"),
        ("POST", "/api/auth/passkey/options"),
        ("POST", "/api/auth/passkey/sign-in"),
        ("POST", "/api/setup/account"),
        ("POST", "/api/setup/second-factor"),
    }
)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

CROSS_SITE = "Cross-site request refused. The hub's log says why."
OUT_OF_DATE = "This page is out of date. Reload it and try again."
SIGN_IN_FIRST = "Sign in first."
TOO_LARGE = "The request is too large."

# Far above any body the web app sends, so that nothing is hashed, parsed or stored for a body
# that no page would send. The settings route keeps a smaller limit of its own.
MAX_BODY_BYTES = 65_536

logger = logging.getLogger(__name__)


def client_address(request: Request) -> str:
    # `Forwarded` has already replaced the address with the forwarded one, if the connection came
    # from a trusted proxy.
    return request.client.host if request.client is not None else "unknown"


def peer_address(request: Request) -> str:
    """The address the connection itself came from, which is the proxy's when there is one."""
    peer = request.scope.get(PEER_KEY)
    return peer if isinstance(peer, str) else client_address(request)


def _secure(request: Request) -> bool:
    return request.url.scheme == "https"


def set_cookie(
    response: Response, request: Request, name: str, value: str, *, max_age: int | None
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=_secure(request),
        httponly=True,
        samesite="strict",
    )


def clear_cookie(response: Response, request: Request, name: str) -> None:
    response.delete_cookie(
        name, path="/", secure=_secure(request), httponly=True, samesite="strict"
    )


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode(), expected.encode())


SCHEME_DIFFERS = (
    "A request was refused because the page was loaded over {page} but the hub was reached over "
    "{hub}. Behind a reverse proxy that serves HTTPS, the proxy must be listed in "
    "PANOPTES_TRUSTED_PROXIES and send X-Forwarded-Proto and X-Forwarded-For."
)
HOST_DIFFERS = (
    "A request was refused because its origin names another host than the request's Host "
    "header. Behind a reverse proxy, it must pass on the original Host header and be listed in "
    "PANOPTES_TRUSTED_PROXIES."
)
FROM_ANOTHER_SITE = "A request was refused because the browser said it came from another site."


def _foreign_origin(request: Request) -> str | None:
    """Why the request's Origin is not the hub's own, as a log line, or None if it is."""
    origin = request.headers.get("origin")
    if origin is None:
        return None
    # The scheme is the one the browser used, after a trusted proxy's X-Forwarded-Proto. The whole
    # origin is compared: a page on another port or scheme of the same host is another site.
    scheme = request.url.scheme
    host = request.headers.get("host", "").lower()
    page_scheme, _, page_host = origin.lower().partition("://")
    if (page_scheme, page_host) == (scheme, host):
        return None
    # The usual cause is a reverse proxy the hub has not been told about, which the owner can fix;
    # only the schemes go in the line, never a host from the request.
    if page_host == host and page_scheme in {"http", "https"}:
        return SCHEME_DIFFERS.format(page=page_scheme, hub=scheme)
    return HOST_DIFFERS


def _token_matches(request: Request, session: StoredSession | None) -> bool:
    given = request.headers.get("x-csrf-token")
    expected = session.csrf if session is not None else request.cookies.get(CSRF_COOKIE)
    if given is None or not expected:
        return False
    return _same(given, expected)


async def _session(request: Request) -> StoredSession | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    state = request.app.state
    now_ms: int = state.clock()
    try:
        # A transaction that commits, since reading an expired session deletes it.
        async with state.engine.begin() as conn:
            session = await get_session(conn, token_hash(token), now_ms)
            if session is not None and now_ms - session.last_seen_ms >= TOUCH_EVERY_MS:
                await touch_session(conn, session.id, now_ms)
    except SQLAlchemyError as error:
        # Without a readable session nobody is signed in; the public routes still answer.
        logger.warning("The session could not be read (%s).", error.__class__.__name__)
        return None
    return session


def _no_store(send: Send) -> Send:
    # Answers under /api/ carry tokens and recovery codes, which no cache should keep.
    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = MutableHeaders(scope=message)
            headers.setdefault("cache-control", "no-store")
        await send(message)

    return wrapped


def _bounded(receive: Receive) -> Receive:
    # A body with no length, or a lying one, is counted as it arrives.
    received = 0

    async def wrapped() -> Message:
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > MAX_BODY_BYTES:
                # An HTTPException, since FastAPI answers any other error from reading a body
                # with 400.
                raise HTTPException(status_code=413, detail=TOO_LARGE)
        return message

    return wrapped


def _declared_too_large(request: Request) -> bool:
    declared = request.headers.get("content-length", "")
    # `isdigit` alone also takes digits that `int` cannot read, such as a superscript two.
    return declared.isascii() and declared.isdigit() and int(declared) > MAX_BODY_BYTES


class Guard:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        # Each explanation is logged once, so that a page retrying cannot flood the log.
        self._explained: set[str] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"} or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            # Nothing here checks a WebSocket's session or origin yet, so none is let through:
            # closed before it is accepted, the handshake is answered with 403.
            await WebSocketClose(code=WS_1008_POLICY_VIOLATION)(scope, receive, send)
            return
        send = _no_store(send)
        request = Request(scope)
        # Before the session is read, so that an oversized request costs nothing at all.
        if _declared_too_large(request):
            await _refuse(413, TOO_LARGE)(scope, receive, send)
            return
        session = await _session(request)
        scope.setdefault("state", {})["session"] = session

        method = request.method
        if method not in _SAFE_METHODS:
            foreign = _foreign_origin(request)
            if foreign is None and request.headers.get("sec-fetch-site") == "cross-site":
                # The refusal points the owner at the log, so every refusal has a line there.
                foreign = FROM_ANOTHER_SITE
            if foreign is not None:
                if foreign not in self._explained:
                    self._explained.add(foreign)
                    logger.warning(foreign)
                await _refuse(403, CROSS_SITE)(scope, receive, send)
                return
            if not _token_matches(request, session):
                await _refuse(403, OUT_OF_DATE)(scope, receive, send)
                return
        if session is None and (method, scope["path"]) not in PUBLIC:
            # Also for a path that matches no route, so that a signed-out client cannot tell
            # which routes exist.
            await _refuse(401, SIGN_IN_FIRST)(scope, receive, send)
            return
        await self.app(scope, _bounded(receive), send)


def _refuse(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})
