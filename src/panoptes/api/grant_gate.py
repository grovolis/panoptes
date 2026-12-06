"""What a program's request to /mcp passes, once the guard has found its row.

A program holds a bearer token for one grant, made for one listener. Nothing a browser carries
counts here: a session cookie is refused rather than ignored, so that a page cannot borrow the
owner's session to call tools, and a proxy's word on who is signed in is refused too, so that a
proxy which vouches for every request cannot stand in for a token.
"""

import logging
from collections import OrderedDict, deque

from fastapi import Request
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from panoptes.api.guard import (
    CROSS_SITE,
    FROM_ANOTHER_SITE,
    LISTENER_KEY,
    MAX_BODY_BYTES,
    RESOURCE_DOCUMENT,
    TOO_LARGE,
    client_address,
    configured_origin,
    declared_too_large,
    foreign_origin,
    named,
    refuse,
    user_values,
)
from panoptes.auth.grants import Audience
from panoptes.auth.proxy import ProxySettings
from panoptes.auth.sessions import SESSION_COOKIE
from panoptes.mcp.audit import AT_THE_GATE, audit
from panoptes.store.grants import Grant, grant_for_bearer

__all__ = ["CALLS_PER_MINUTE", "MAX_BODY_BYTES", "GrantGate", "GrantRates", "capped"]

CALLS_PER_MINUTE = 120
RATE_WINDOW_MS = 60_000

USE_BEARER = "Programs reach the hub here with a bearer token, not a browser's session."
PROXY_IDENTITY = "Programs are not signed in by a proxy. Leave {header} off requests to /mcp."
TOKEN_NEEDED = "A bearer token is needed."  # noqa: S105  (a sentence)
TOKEN_REFUSED = "The token is not valid, or has expired or been revoked."  # noqa: S105  (a sentence)
TOO_MANY = "Too many calls. Wait a moment and try again."
UNCHECKED = "The hub could not check the token. Try again shortly."

logger = logging.getLogger(__name__)


class GrantRates:
    """Calls by grant over the last minute, in memory, so that one program cannot take the hub's
    whole attention."""

    def __init__(
        self, *, limit: int = CALLS_PER_MINUTE, window_ms: int = RATE_WINDOW_MS, most: int = 1_000
    ) -> None:
        self._limit = limit
        self._window_ms = window_ms
        self._most = most
        self._calls: OrderedDict[int, deque[int]] = OrderedDict()
        # The grants over their limit that have been told so, until they are admitted again.
        self._told: set[int] = set()

    def admit(self, grant_id: int, now_ms: int) -> int:
        """Count one call and return 0, or return how long until the grant may call again."""
        calls = self._calls.pop(grant_id, None) or deque(maxlen=self._limit)
        while calls and calls[0] + self._window_ms <= now_ms:
            calls.popleft()
        # Newest last, so that the grants seen least lately go first when there are too many.
        self._calls[grant_id] = calls
        while len(self._calls) > self._most:
            forgotten, _ = self._calls.popitem(last=False)
            self._told.discard(forgotten)
        if len(calls) >= self._limit:
            return calls[0] + self._window_ms - now_ms
        calls.append(now_ms)
        self._told.discard(grant_id)
        return 0

    def first_over(self, grant_id: int) -> bool:
        """Whether this is the first refusal of the grant since it was last admitted: the one
        the record keeps, so that a program hammering the hub writes one row, not one a call."""
        if grant_id in self._told:
            return False
        self._told.add(grant_id)
        return True


def _token(scope: Scope) -> str | None:
    """The token of the request's one Bearer header, or None."""
    values: list[bytes] = [v for k, v in scope["headers"] if k == b"authorization"]
    if len(values) != 1:
        return None
    scheme, _, token = values[0].decode("latin-1").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def _challenge(request: Request, error: str | None) -> dict[str, str]:
    """The WWW-Authenticate header of a 401, naming the listener's resource document where OAuth
    is offered there, so that a client that has no token yet knows where to get one."""
    parameters = [error] if error is not None else []
    origin = configured_origin(request)
    if origin is not None:
        parameters.append(f'resource_metadata="{origin}{RESOURCE_DOCUMENT}/mcp"')
    return {"www-authenticate": " ".join(["Bearer", ", ".join(parameters)]).strip()}


def capped(scope: Scope, receive: Receive, send: Send, limit: int) -> tuple[Receive, Send]:
    """A body counted as it arrives, cut off once it passes the limit.

    Before the program has begun its answer, the gate answers 413 itself rather than raising, so
    that the refusal does not depend on how the program handles an error while reading, and drops
    whatever the program sends afterwards. Once the program has begun, its answer is left to
    finish and only the body ends.
    """
    received = 0
    started = False
    refused = False
    cut = False

    async def wrapped_send(message: Message) -> None:
        nonlocal started
        if refused:
            return
        if message["type"] == "http.response.start":
            started = True
        await send(message)

    async def wrapped_receive() -> Message:
        nonlocal received, refused, cut
        if cut:
            return {"type": "http.disconnect"}
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > limit:
                if not started:
                    await refuse(413, TOO_LARGE)(scope, receive, send)
                    refused = True
                cut = True
                return {"type": "http.disconnect"}
        return message

    return wrapped_receive, wrapped_send


class GrantGate:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        # Each explanation is logged once, so that a program retrying cannot flood the log.
        self._explained: set[str] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        state = request.app.state
        proxy: ProxySettings | None = state.proxy
        if proxy is not None and named(user_values(scope, proxy.header)):
            detail = PROXY_IDENTITY.format(header=proxy.header)
            await refuse(400, detail, code="proxy_identity")(scope, receive, send)
            return
        if SESSION_COOKIE in request.cookies:
            await refuse(401, USE_BEARER, code="use_bearer")(scope, receive, send)
            return
        foreign = foreign_origin(request, configured_origin(request))
        if foreign is None and request.headers.get("sec-fetch-site") == "cross-site":
            foreign = FROM_ANOTHER_SITE
        if foreign is not None:
            if foreign not in self._explained:
                self._explained.add(foreign)
                logger.warning(foreign)
            await refuse(403, CROSS_SITE)(scope, receive, send)
            return
        # Before the token is looked up, so that an oversized request costs no database read.
        if declared_too_large(request, MAX_BODY_BYTES):
            await refuse(413, TOO_LARGE)(scope, receive, send)
            return
        listener: Audience = scope[LISTENER_KEY]
        token = _token(scope)
        if token is None:
            refusal = refuse(401, TOKEN_NEEDED, headers=_challenge(request, None))
            await refusal(scope, receive, send)
            return
        now_ms: int = state.clock()
        try:
            async with state.engine.begin() as conn:
                grant = await grant_for_bearer(
                    conn, token, listener, now_ms, address=client_address(request)
                )
        except SQLAlchemyError as error:
            logger.warning("A token could not be checked (%s).", error.__class__.__name__)
            await refuse(503, UNCHECKED)(scope, receive, send)
            return
        if grant is None:
            headers = _challenge(request, 'error="invalid_token"')
            await refuse(401, TOKEN_REFUSED, headers=headers)(scope, receive, send)
            return
        await self._admitted(grant, now_ms, scope, receive, send)

    async def _admitted(
        self, grant: Grant, now_ms: int, scope: Scope, receive: Receive, send: Send
    ) -> None:
        rates: GrantRates = scope["app"].state.grant_rates
        wait_ms = rates.admit(grant.id, now_ms)
        if wait_ms:
            # Rounded up, so that a program waiting as told is admitted.
            headers = {"retry-after": str(-(-wait_ms // 1000))}
            # Recorded, since the grant is known (the gate's other refusals come before one is),
            # once in each window, and never at the cost of the refusal itself.
            if rates.first_over(grant.id):
                try:
                    await audit(
                        scope["app"].state.engine,
                        grant=grant,
                        tool=AT_THE_GATE,
                        outcome="refused",
                        now_ms=now_ms,
                        code="busy",
                    )
                except SQLAlchemyError as error:
                    logger.warning(
                        "A refusal could not be recorded (%s).", error.__class__.__name__
                    )
            await refuse(429, TOO_MANY, headers=headers)(scope, receive, send)
            return
        scope.setdefault("state", {})["grant"] = grant
        receive, send = capped(scope, receive, send, MAX_BODY_BYTES)
        await self.app(scope, receive, send)
