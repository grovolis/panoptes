"""What every request passes before it reaches a route.

The guard is middleware rather than a dependency on each route, so that a route is protected by
being registered at all: one added without a thought for sign-in still needs a session. Every path
finds its gate in `ROUTES`, or none, which refuses it: the web app's session under /api/, a
program's bearer token at /mcp, nothing at all (`open`) for the discovery documents, OAuth's own
checks behind a throttle (`oauth`) for the authorisation server's endpoints, and the web app's own
files everywhere else.

The same guard stands in front of both listeners. The public one, which a reverse proxy publishes
for connectors, serves only the rows that name it: the documents and `/mcp` a connector needs, and
the sign-in and consent pages its owner passes on the way.
"""

import hmac
import logging
import re
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.status import WS_1008_POLICY_VIOLATION
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from panoptes.api.forwarded import PEER_KEY, PROXIED_KEY
from panoptes.auth.grants import Audience, carries_token
from panoptes.auth.proxy import ProxySettings
from panoptes.auth.sessions import (
    CSRF_COOKIE,
    LIFETIME_MS,
    SESSION_COOKIE,
    TOUCH_EVERY_MS,
    new_token,
    token_hash,
)
from panoptes.auth.throttle import lockout_key
from panoptes.store.auth import (
    VIA_PROXY,
    StoredSession,
    clear_failures,
    create_session,
    delete_session,
    get_session,
    get_username,
    touch_session,
)

Match = Literal["exact", "prefix"]
Gate = Literal["session", "grant", "open", "oauth", "web"]


@dataclass(frozen=True)
class RouteRow:
    match: Match
    path: str
    # None for any method, which the routes behind the row then decide.
    methods: frozenset[str] | None
    gate: Gate
    listeners: frozenset[Audience]


_LISTENERS: frozenset[Audience] = frozenset({"lan", "public"})
_LAN: frozenset[Audience] = frozenset({"lan"})
_GET = frozenset({"GET"})
_POST = frozenset({"POST"})

# The documents OAuth clients read first (RFC 9728 and RFC 8414), on whichever listener has its
# address configured; see `oauth/metadata.py`.
RESOURCE_DOCUMENT = "/.well-known/oauth-protected-resource"
SERVER_DOCUMENT = "/.well-known/oauth-authorization-server"

# What the sign-in and consent pages load from the built web app: its scripts and styles, its
# fonts, and the icons, manifest and theme script `index.html` names.
WEB_FILES = (
    "/favicon.ico",
    "/favicon.svg",
    "/favicon-attention.ico",
    "/favicon-attention.svg",
    "/apple-touch-icon.png",
    "/icon-192.png",
    "/icon-512.png",
    "/icon-maskable-512.png",
    "/site.webmanifest",
    "/theme.js",
)

# Exact rows first, then prefixes in order. A row on both listeners behaves on the hub's port
# exactly as the prefix below it would; it is listed so that the public listener serves it too.
ROUTES: tuple[RouteRow, ...] = (
    # POST alone: the server is stateless, so there is no session to end with DELETE, and a GET
    # would open a stream that nothing writes to.
    RouteRow("exact", "/mcp", frozenset({"POST"}), "grant", _LISTENERS),
    # A program ending its own grant with the token it holds; see `api/access.py`.
    RouteRow("exact", "/mcp/revoke", frozenset({"POST"}), "grant", _LISTENERS),
    # The resource's document at the path RFC 9728 derives from `/mcp`, and at the root, where
    # clients that do not derive it look.
    RouteRow("exact", f"{RESOURCE_DOCUMENT}/mcp", _GET, "open", _LISTENERS),
    RouteRow("exact", RESOURCE_DOCUMENT, _GET, "open", _LISTENERS),
    RouteRow("exact", SERVER_DOCUMENT, _GET, "open", _LISTENERS),
    # The authorisation server, on whichever listener has its address set (`api/oauth.py`).
    RouteRow("exact", "/oauth/authorize", _GET, "oauth", _LISTENERS),
    RouteRow("exact", "/oauth/token", _POST, "oauth", _LISTENERS),
    RouteRow("exact", "/oauth/revoke", _POST, "oauth", _LISTENERS),
    # Not found unless the owner lets clients register themselves.
    RouteRow("exact", "/oauth/register", _POST, "oauth", _LISTENERS),
    # Signing in, as the consent page needs on the public listener, and the consent itself. Any
    # method, as under /api/, so that the hub's port answers exactly as before.
    RouteRow("exact", "/api/auth/state", None, "session", _LISTENERS),
    RouteRow("exact", "/api/auth/sign-in", None, "session", _LISTENERS),
    RouteRow("exact", "/api/auth/passkey/options", None, "session", _LISTENERS),
    RouteRow("exact", "/api/auth/passkey/sign-in", None, "session", _LISTENERS),
    RouteRow("exact", "/api/auth/sign-out", None, "session", _LISTENERS),
    RouteRow("exact", "/api/oauth/consent", None, "session", _LISTENERS),
    RouteRow("exact", "/connect", None, "web", _LISTENERS),
    *(RouteRow("exact", path, None, "web", _LISTENERS) for path in WEB_FILES),
    RouteRow("prefix", "/assets/", None, "web", _LISTENERS),
    RouteRow("prefix", "/fonts/", None, "web", _LISTENERS),
    RouteRow("prefix", "/api/", None, "session", _LAN),
    RouteRow("prefix", "/", None, "web", _LAN),
)

# First path segments, in any case, that only an exact row may serve: a near miss such as
# `/mcp/`, `/MCP` or a path under `/oauth/` with no row of its own is refused, never redirected
# or handed to the web app's fallback page.
RESERVED_ROOTS = frozenset({"mcp", "oauth", ".well-known"})

# Which listener accepted the request, stamped into the scope for everything after the guard.
LISTENER_KEY = "panoptes.listener"


def reserved(path: str) -> bool:
    # The first segment that is not empty, so that `//mcp` is judged as `/mcp` is.
    first = next((segment for segment in path.split("/") if segment), "")
    return first.lower() in RESERVED_ROOTS


def served_on(path: str, listener: Audience) -> bool:
    row = route_for(path)
    return row is not None and listener in row.listeners


# Uvicorn decodes a path, so `%0A` arrives as a newline; Starlette's routes match one before a
# final newline (`$`), so `/mcp\n` would reach the MCP server while no exact row matched it.
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def route_for(path: str) -> RouteRow | None:
    """The row whose gate a path passes, or None when it is not served at all."""
    if _CONTROL.search(path):
        return None
    for row in ROUTES:
        if row.match == "exact" and path == row.path:
            return row
    if reserved(path):
        return None
    for row in ROUTES:
        if row.match == "prefix" and path.startswith(row.path):
            return row
    return None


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
NOT_FOUND = "Not Found"
USE_SESSION = "The web app's interface takes a browser's session, not a Panoptes token."
PROXY_IGNORED = (
    "A request carried {header} without the proxy's secret, or from an address that is not a "
    "trusted proxy, so it was treated as any other."
)
PROXY_REFUSED = (
    "Nobody is signed in by a proxy here. Leave {header} off requests to the public listener."
)
PROXY_MISMATCH = (
    "Your proxy signed you in as a user Panoptes does not have. The name in {header} must match "
    "the Panoptes account's user name exactly."
)

# Set, to True, when the proxy vouched for a name that is not the account's, so that the sign-in
# page can say why it is shown.
MISMATCH_KEY = "panoptes.proxy_mismatch"
# Anyone who reaches the hub can send the user header, so its warning must not flood the log.
IGNORED_EVERY_MS = 60_000

# Far above any body the web app sends, so that nothing is hashed, parsed or stored for a body
# that no page would send. The settings route keeps a smaller limit of its own.
MAX_BODY_BYTES = 65_536
# A restore carries a whole configuration file, of at most `rebuild.document.MAX_FILE_BYTES`
# (not imported, since that module imports the routes), with room for its JSON around it.
MAX_FILE_BYTES = 1_048_576
RESTORE_BODY_BYTES = MAX_FILE_BYTES + MAX_BODY_BYTES
RESTORE_PATHS = frozenset({("POST", "/api/setup/restore/check"), ("POST", "/api/setup/restore")})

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
NOT_CONFIGURED_ORIGIN = (
    "A request was refused because its origin is not the address set for the listener it came "
    "to, PANOPTES_LAN_URL for the hub's port or PANOPTES_PUBLIC_URL for the public one."
)


def configured_origin(request: Request) -> str | None:
    """The address set for the listener that took the request, which its Origin must be, or
    None when none is set and the request's own scheme and Host stand in for it."""
    origins: dict[Audience, str | None] = request.app.state.origins
    return origins.get(request.scope[LISTENER_KEY])


def foreign_origin(request: Request, expected: str | None = None) -> str | None:
    """Why the request's Origin is not the hub's own, as a log line, or None if it is.

    With `expected`, an address set in the settings, the Origin must be exactly that: behind a
    proxy the request's own scheme and Host say only what the proxy chose to pass on."""
    origin = request.headers.get("origin")
    if origin is None:
        return None
    if expected is not None:
        return None if _same(origin.lower(), expected) else NOT_CONFIGURED_ORIGIN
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


def no_store(send: Send) -> Send:
    # Answers under /api/ carry tokens and recovery codes, which no cache should keep.
    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = MutableHeaders(scope=message)
            headers.setdefault("cache-control", "no-store")
        await send(message)

    return wrapped


def _body_limit(request: Request) -> int:
    restoring = (request.method, request.scope["path"]) in RESTORE_PATHS
    return RESTORE_BODY_BYTES if restoring else MAX_BODY_BYTES


def _bounded(receive: Receive, limit: int) -> Receive:
    # A body with no length, or a lying one, is counted as it arrives.
    received = 0

    async def wrapped() -> Message:
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > limit:
                # An HTTPException, since FastAPI answers any other error from reading a body
                # with 400.
                raise HTTPException(status_code=413, detail=TOO_LARGE)
        return message

    return wrapped


def declared_too_large(request: Request, limit: int) -> bool:
    declared = request.headers.get("content-length", "")
    # `isdigit` alone also takes digits that `int` cannot read, such as a superscript two.
    return declared.isascii() and declared.isdigit() and int(declared) > limit


def user_values(scope: Scope, header: str) -> list[bytes]:
    # From the raw headers, since Starlette's own reading would hide a second copy.
    name = header.lower().encode()
    return [value for key, value in scope["headers"] if key == name]


def named(values: list[bytes]) -> bool:
    # A blank value names no one, so it is no header at all.
    return len(values) > 1 or (len(values) == 1 and bool(values[0].strip()))


def _cookies(request: Request, token: str | None) -> list[tuple[bytes, bytes]]:
    """The Set-Cookie headers sign-in sends for a new session, or sign-out for none."""
    response = Response()
    if token is None:
        clear_cookie(response, request, SESSION_COOKIE)
    else:
        set_cookie(response, request, SESSION_COOKIE, token, max_age=LIFETIME_MS // 1000)
    return [(key, value) for key, value in response.raw_headers if key == b"set-cookie"]


def _with_cookies(send: Send, cookies: list[tuple[bytes, bytes]]) -> Send:
    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            # First, so that a cookie the route sets itself, as a sign-in does, comes after and
            # wins.
            message["headers"] = [*cookies, *message.get("headers", [])]
        await send(message)

    return wrapped


def _own_token(scope: Scope) -> bool:
    # Whatever the scheme, and in any of the headers: only Panoptes's own tokens are refused, so
    # that a proxy which passes its own credential on keeps working.
    return any(
        key == b"authorization" and carries_token(value.decode("latin-1"))
        for key, value in scope["headers"]
    )


class Guard:
    def __init__(self, app: ASGIApp, *, listener: Audience = "lan") -> None:
        # Here rather than at the top, since the grant gate is built from this module's pieces.
        from panoptes.api.grant_gate import GrantGate
        from panoptes.api.oauth_gate import OAuthGate

        self.app = app
        self._listener: Audience = listener
        self._grant_gate = GrantGate(app)
        self._oauth_gate = OAuthGate(app)
        # Each explanation is logged once, so that a page retrying cannot flood the log.
        self._explained: set[str] = set()
        self._ignored_ms: int | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        scope[LISTENER_KEY] = self._listener
        if self._listener == "public":
            if _vouched(scope):
                # The proxy's word never signs anyone in on the public listener, whatever the
                # path: it is reached from outside, and what a proxy in front vouches for is not
                # ours.
                await self._refuse_vouched(scope, receive, no_store(send))
                return
            if _unplain(scope):
                await _not_served(scope, receive, no_store(send))
                return
            if scope["type"] == "http" and _published_over_https(scope):
                # The browser is on https, whether or not the proxy publishing this port says so
                # in a header the hub trusts, so its cookies are Secure and named as for https.
                scope["scheme"] = "https"
        row = route_for(scope["path"])
        if row is not None and row.gate == "web" and self._listener in row.listeners:
            await self.app(scope, receive, send)
            return
        # Answers outside the web app carry tokens, or refuse them, and no cache should keep any.
        send = no_store(send)
        if row is None or self._listener not in row.listeners:
            await _not_served(scope, receive, send)
            return
        if scope["type"] == "websocket":
            # Nothing here checks a WebSocket's session or origin yet, so none is let through:
            # closed before it is accepted, the handshake is answered with 403.
            await WebSocketClose(code=WS_1008_POLICY_VIOLATION)(scope, receive, send)
            return
        if row.methods is not None and scope["method"] not in row.methods:
            allow = ", ".join(sorted(row.methods))
            await refuse(405, "Method Not Allowed", headers={"allow": allow})(scope, receive, send)
            return
        if row.gate == "grant":
            await self._grant_gate(scope, receive, send)
            return
        if row.gate == "oauth":
            await self._oauth_gate(scope, receive, send)
            return
        if row.gate == "open":
            # Fixed documents anyone may read; nothing a request carries changes them.
            await self.app(scope, receive, send)
            return
        await self._session_gate(scope, receive, send)

    @staticmethod
    async def _refuse_vouched(scope: Scope, receive: Receive, send: Send) -> None:
        proxy: ProxySettings = scope["app"].state.proxy
        if scope["type"] == "websocket":
            await WebSocketClose(code=WS_1008_POLICY_VIOLATION)(scope, receive, send)
            return
        detail = PROXY_REFUSED.format(header=proxy.header)
        await refuse(400, detail, code="proxy_identity")(scope, receive, send)

    async def _session_gate(self, scope: Scope, receive: Receive, send: Send) -> None:
        if _own_token(scope):
            # A program's token is for /mcp alone, so that a leaked one never reaches settings.
            await refuse(401, USE_SESSION, code="use_session")(scope, receive, send)
            return
        request = Request(scope)
        # Before the session is read, so that an oversized request costs nothing at all.
        if declared_too_large(request, _body_limit(request)):
            await refuse(413, TOO_LARGE)(scope, receive, send)
            return
        session = await _session(request)
        if self._listener == "lan":
            session, send = await self._vouch(request, session, send)
        elif session is not None and session.via == VIA_PROXY:
            # A session the proxy opened lasts only while the proxy vouches for it, which it
            # cannot do here; it is not ended either, since the proxy may still vouch for it on
            # the hub's port.
            session = None
        scope.setdefault("state", {})["session"] = session

        method = request.method
        if method not in _SAFE_METHODS:
            # On the hub's port the request's own origin, as always; on the public listener the
            # address it is published at, when one is set.
            expected = configured_origin(request) if self._listener == "public" else None
            foreign = foreign_origin(request, expected)
            if foreign is None and request.headers.get("sec-fetch-site") == "cross-site":
                # The refusal points the owner at the log, so every refusal has a line there.
                foreign = FROM_ANOTHER_SITE
            if foreign is not None:
                if foreign not in self._explained:
                    self._explained.add(foreign)
                    logger.warning(foreign)
                await refuse(403, CROSS_SITE)(scope, receive, send)
                return
            if not _token_matches(request, session):
                await refuse(403, OUT_OF_DATE)(scope, receive, send)
                return
        if session is None and (method, scope["path"]) not in PUBLIC:
            # Also for a path that matches no route, so that a signed-out client cannot tell
            # which routes exist.
            await refuse(401, SIGN_IN_FIRST)(scope, receive, send)
            return
        await self.app(scope, _bounded(receive, _body_limit(request)), send)

    async def _vouch(
        self, request: Request, session: StoredSession | None, send: Send
    ) -> tuple[StoredSession | None, Send]:
        """The session after the proxy's say-so, and the send that hands over any change to it.

        A proxy session lasts only while the proxy vouches for the same name on every request,
        so that signing out of the proxy signs out of Panoptes. A session opened any other way is
        never touched: a request straight to the hub is the way back when the proxy breaks. No
        failure is counted for anything here, or anyone on the proxy's network could lock the
        owner out.
        """
        state = request.app.state
        proxy: ProxySettings | None = state.proxy
        scope = request.scope
        proxied = proxy is not None and scope.get(PROXIED_KEY) is True
        values = user_values(scope, proxy.header) if proxy is not None else []
        if proxy is not None and not proxied and named(values):
            self._tell_ignored(state.clock(), proxy.header)
        vouched_for = False
        if proxied and named(values):
            owner = await _is_owner(request, values[0]) if len(values) == 1 else False
            if owner is True:
                vouched_for = True
            elif owner is False and (session is None or session.via == VIA_PROXY):
                # Said only to a page left signed out, which shows the sign-in form. Not said
                # when there is no account to compare with, so that the setup wizard is not told
                # its proxy is wrong.
                scope[MISMATCH_KEY] = True
        if session is not None and session.via == VIA_PROXY and not vouched_for:
            await _end(request, session)
            return None, _with_cookies(send, _cookies(request, None))
        if session is None and vouched_for and _opens_session(request):
            opened = await _open(request)
            if opened is not None:
                token, session = opened
                return session, _with_cookies(send, _cookies(request, token))
        return session, send

    def _tell_ignored(self, now_ms: int, header: str) -> None:
        if self._ignored_ms is not None and now_ms - self._ignored_ms < IGNORED_EVERY_MS:
            return
        self._ignored_ms = now_ms
        # The header's name as configured, never its value.
        logger.warning(PROXY_IGNORED.format(header=header))


def _unplain(scope: Scope) -> bool:
    """Whether a path on the public listener steps out of where it begins once decoded, or
    spells a slash another way, so that what it reaches could differ from what its row allows."""
    path: str = scope["path"]
    if "\\" in path or any(segment in {".", ".."} for segment in path.split("/")):
        return True
    raw = bytes(scope.get("raw_path") or b"").lower()
    return b"%2f" in raw or b"%5c" in raw


def _published_over_https(scope: Scope) -> bool:
    origins: dict[Audience, str | None] = scope["app"].state.origins
    published = origins.get("public")
    return published is not None and published.startswith("https://")


def _vouched(scope: Scope) -> bool:
    """Whether the request names someone in the proxy's user header, when sign-in through a
    proxy is set up; without it, no header means anything to the hub."""
    proxy: ProxySettings | None = scope["app"].state.proxy
    return proxy is not None and named(user_values(scope, proxy.header))


def _opens_session(request: Request) -> bool:
    # Only the state, which the page reads first and again after any 401, hands a session over.
    # Opened on any route, a monitor polling a public one would add a session on every request
    # and push the owner's others out of the limit, and a page on another site could make the
    # browser send a POST through the proxy that writes one before its origin is refused.
    return (request.method, request.scope["path"]) == ("GET", "/api/auth/state")


async def _is_owner(request: Request, value: bytes) -> bool | None:
    """Whether the value is the account's user name, or None when there is no account to compare
    with or it could not be read."""
    try:
        async with request.app.state.engine.connect() as conn:
            username = await get_username(conn)
    except SQLAlchemyError as error:
        logger.warning("The account could not be read (%s).", error.__class__.__name__)
        return None
    if username is None:
        return None
    # Exactly the stored name, in its case: the proxy's user directory decides who it is, and a
    # folded match would let a second user whose name differs only in case sign in as the owner.
    return hmac.compare_digest(value.strip(), username.encode())


async def _open(request: Request) -> tuple[str, StoredSession] | None:
    """A session for the owner the proxy vouched for, as its token and the session."""
    state = request.app.state
    now_ms: int = state.clock()
    token, csrf = new_token(), new_token()
    address = lockout_key(client_address(request))
    try:
        async with state.engine.begin() as conn:
            await clear_failures(conn, address)
            await create_session(conn, token_hash(token), csrf, now_ms, via=VIA_PROXY)
    except SQLAlchemyError as error:
        logger.warning("A session could not be opened (%s).", error.__class__.__name__)
        return None
    state.known_addresses.remember(address, now_ms)
    return token, StoredSession(token_hash(token), csrf, now_ms, now_ms, VIA_PROXY)


async def _end(request: Request, session: StoredSession) -> None:
    try:
        async with request.app.state.engine.begin() as conn:
            await delete_session(conn, session.id)
    except SQLAlchemyError as error:
        # Signed out for this request all the same; the next one tries again.
        logger.warning("A session could not be ended (%s).", error.__class__.__name__)


async def _not_served(scope: Scope, receive: Receive, send: Send) -> None:
    if scope["type"] == "websocket":
        await WebSocketClose(code=WS_1008_POLICY_VIOLATION)(scope, receive, send)
        return
    await refuse(404, NOT_FOUND)(scope, receive, send)


def refuse(
    status: int, detail: str, *, code: str | None = None, headers: dict[str, str] | None = None
) -> JSONResponse:
    # A code only where a program must tell one refusal from another to know what to do next.
    content = {"detail": detail} if code is None else {"detail": detail, "code": code}
    return JSONResponse(status_code=status, content=content, headers=headers)
