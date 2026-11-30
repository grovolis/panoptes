"""What every answer carries, and which host names the hub answers to."""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

# The web app's pages may not be framed by any other, even one on a sibling subdomain, which a
# `SameSite` cookie counts as the same site. Only `frame-ancestors`, so that the built app's own
# scripts and styles are not second-guessed.
SECURITY_HEADERS = (
    (b"content-security-policy", b"frame-ancestors 'none'"),
    (b"x-frame-options", b"DENY"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
)

# The container's own health check and a browser on the hub's machine always reach it.
LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
WRONG_HOST = b"This hub does not answer to that host name."


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                names = {name.lower() for name, _ in message.get("headers", [])}
                extra = [(n, v) for n, v in SECURITY_HEADERS if n not in names]
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        await self.app(scope, receive, with_headers)


def host_name(value: str) -> str:
    """The host name of a `Host` header, in lower case, without its port or brackets."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1 : value.find("]")] if "]" in value else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def allowed_hosts(value: str) -> frozenset[str]:
    return frozenset(host_name(part) for part in value.split(",") if part.strip())


class HostCheck:
    """Refuse a request for a host name the owner did not list, before anything else reads it.

    A page on another name that resolves to the hub (DNS rebinding) sends its own name as `Host`
    and as `Origin`, so the origin check alone lets it reach the public routes."""

    def __init__(self, app: ASGIApp, *, allowed: frozenset[str]) -> None:
        self.app = app
        self.allowed = allowed | LOOPBACK

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        hosts = [value for name, value in scope["headers"] if name == b"host"]
        name = host_name(hosts[0].decode("latin-1")) if len(hosts) == 1 else ""
        if name in self.allowed:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await send(
            {
                "type": "http.response.start",
                "status": 421,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")],
            }
        )
        await send({"type": "http.response.body", "body": WRONG_HOST})
