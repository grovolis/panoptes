"""What a request to `/oauth/*` passes, once the guard has found its row.

These endpoints are public: a browser arrives at `/oauth/authorize` before anyone has signed in,
and a client reaches the token and revocation endpoints with nothing but what OAuth itself checks.
So no session and no CSRF token count here, and the gate only keeps them cheap to call: each is
throttled per address, an IPv6 address by its /64 as sign-in's lockout counts it, and across each
listener, sign-ins, registrations, and tokens with revocations each apart; and a body is read
whole, within 4 KiB, before any route sees it.
"""

from collections import OrderedDict, deque
from typing import Literal

from fastapi import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from panoptes.api.guard import (
    LISTENER_KEY,
    TOO_LARGE,
    client_address,
    declared_too_large,
    refuse,
)
from panoptes.auth.grants import Audience
from panoptes.auth.throttle import lockout_key

# Far above what any client sends, for the authorisation request's query too.
MAX_FORM_BYTES = 4_096
PER_ADDRESS = 10
HUB_WIDE = 60
WINDOW_MS = 60_000

TOO_MANY = "Too many requests. Wait a moment and try again."
TOO_LONG = "The request's address is too long."

# What a request counts against across its listener: sign-ins, registrations, or the rest.
type Budget = Literal["authorize", "register", "token"]
_BUDGETS: tuple[Budget, ...] = ("authorize", "register", "token")
_BUDGET_OF: dict[str, Budget] = {"/oauth/authorize": "authorize", "/oauth/register": "register"}


class OAuthRates:
    """Requests in the last minute, by address and across each listener, in memory.

    A listener's minute is kept three times, for authorisation requests, for registrations and
    for the rest, so that clients hammering the token endpoint cannot keep the owner from
    starting a sign-in, strangers registering cannot keep either from working, nor the reverse;
    and each listener keeps its own, so that strangers flooding the public port cannot
    keep the LAN's programs from renewing their access.
    """

    def __init__(
        self,
        *,
        per_address: int = PER_ADDRESS,
        hub_wide: int = HUB_WIDE,
        window_ms: int = WINDOW_MS,
        most: int = 1_000,
    ) -> None:
        self._per_address = per_address
        self._window_ms = window_ms
        self._most = most
        self._by_address: OrderedDict[str, deque[int]] = OrderedDict()
        self._all = {
            (listener, budget): deque[int](maxlen=hub_wide)
            for listener in ("lan", "public")
            for budget in _BUDGETS
        }

    def admit(
        self,
        address: str,
        now_ms: int,
        *,
        listener: Audience = "public",
        budget: Budget = "token",
    ) -> int:
        """Count one request and return 0, or return how long until the address may ask again.
        A refused request is not counted, so that refusals cannot keep an address out."""
        key = f"{listener} {address}"
        calls = self._by_address.pop(key, None) or deque(maxlen=self._per_address)
        hub = self._all[listener, budget]
        self._forget(calls, now_ms)
        self._forget(hub, now_ms)
        # Newest last, so that the addresses seen least lately go first when there are too many.
        self._by_address[key] = calls
        while len(self._by_address) > self._most:
            self._by_address.popitem(last=False)
        waits = [
            queue[0] + self._window_ms - now_ms
            for queue in (calls, hub)
            if queue.maxlen is not None and len(queue) >= queue.maxlen
        ]
        if waits:
            return max(waits)
        calls.append(now_ms)
        hub.append(now_ms)
        return 0

    def _forget(self, calls: deque[int], now_ms: int) -> None:
        while calls and calls[0] + self._window_ms <= now_ms:
            calls.popleft()


class OAuthGate:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        state = request.app.state
        if len(scope.get("query_string", b"")) > MAX_FORM_BYTES:
            await refuse(414, TOO_LONG)(scope, receive, send)
            return
        if declared_too_large(request, MAX_FORM_BYTES):
            await refuse(413, TOO_LARGE)(scope, receive, send)
            return
        rates: OAuthRates = state.oauth_rates
        wait_ms = rates.admit(
            lockout_key(client_address(request)),
            state.clock(),
            listener=scope[LISTENER_KEY],
            budget=_BUDGET_OF.get(scope["path"], "token"),
        )
        if wait_ms:
            headers = {"retry-after": str(-(-wait_ms // 1000))}
            await refuse(429, TOO_MANY, headers=headers)(scope, receive, send)
            return
        body = await _read_whole(receive)
        if body is None:
            await refuse(413, TOO_LARGE)(scope, receive, send)
            return
        await self.app(scope, _replay(body), send)


async def _read_whole(receive: Receive) -> bytes | None:
    """The body, or None once it passes the limit, counted as it arrives whatever its stated
    length; read here so that a route never meets a body cut short."""
    chunks: list[bytes] = []
    received = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return b"".join(chunks)
        chunk = message.get("body", b"")
        received += len(chunk)
        if received > MAX_FORM_BYTES:
            return None
        chunks.append(chunk)
        if not message.get("more_body", False):
            return b"".join(chunks)


def _replay(body: bytes) -> Receive:
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive
