"""What every request under /api/ passes before it reaches a route.

The guard is middleware rather than a dependency on each route, so that a route is protected by
being registered at all: one added without a thought for sign-in still needs a session.
"""

import hmac
import logging

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from panoptes.auth.sessions import CSRF_COOKIE, SESSION_COOKIE, TOUCH_EVERY_MS, token_hash
from panoptes.store.auth import StoredSession, get_session, touch_session

PUBLIC: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/health"),
        ("GET", "/api/auth/state"),
        ("POST", "/api/auth/sign-in"),
        ("POST", "/api/setup/account"),
        ("POST", "/api/setup/second-factor"),
    }
)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

CROSS_SITE = "Cross-site request refused."
OUT_OF_DATE = "This page is out of date. Reload it and try again."
SIGN_IN_FIRST = "Sign in first."

logger = logging.getLogger(__name__)


def client_address(request: Request) -> str:
    # Uvicorn has already replaced the address with the forwarded one, if the connection came
    # from a trusted proxy.
    return request.client.host if request.client is not None else "unknown"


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


def _cross_site(request: Request) -> bool:
    if request.headers.get("sec-fetch-site") == "cross-site":
        return True
    origin = request.headers.get("origin")
    if origin is None:
        return False
    # The scheme is the one the browser used, after a trusted proxy's X-Forwarded-Proto.
    own = f"{request.url.scheme}://{request.headers.get('host', '')}"
    return origin.lower() != own.lower()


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


class Guard:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        send = _no_store(send)
        request = Request(scope)
        session = await _session(request)
        scope.setdefault("state", {})["session"] = session

        method = request.method
        if method not in _SAFE_METHODS:
            if _cross_site(request):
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
        await self.app(scope, receive, send)


def _refuse(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})
