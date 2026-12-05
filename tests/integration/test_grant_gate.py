"""The gate programs pass at `/mcp`, tried against a stand-in for the MCP server.

The real server comes later; what is tested here is everything a request meets before it.
"""

import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from accounts import Clock, Owner, sign_in
from panoptes.api.app import create_app
from panoptes.api.grant_gate import CALLS_PER_MINUTE, MAX_BODY_BYTES, GrantRates
from panoptes.api.guard import Guard
from panoptes.auth.grants import Audience
from panoptes.auth.grants import Scope as GrantScope
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db.schema import grants
from panoptes.store.grants import Grant, create_token_grant, revoke

DAY = 86_400_000
HEADER = "Remote-User"
SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)
PROXY = "172.18.0.2"


class Program:
    """Stands in for the MCP server: reads the whole body, then says what reached it."""

    def __init__(self) -> None:
        self.grants: list[Grant] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        self.grants.append(scope["state"]["grant"])
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b'{"read": %d}' % len(body)})


def with_program(app: FastAPI) -> Program:
    program = Program()
    # First, ahead of any web app's catch-all, as the real server will be.
    app.router.routes.insert(0, Route("/mcp", program))
    return program


@pytest.fixture
def program(app: FastAPI) -> Program:
    return with_program(app)


async def make_grant(
    engine: AsyncEngine,
    clock: Clock,
    name: str = "Laptop agent",
    *,
    audience: Audience = "lan",
) -> tuple[Grant, str]:
    async with engine.begin() as conn:
        return await create_token_grant(
            conn,
            name=name,
            scopes=frozenset({GrantScope.READ}),
            privacy="standard",
            audience=audience,
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )


@pytest.fixture
async def token(engine: AsyncEngine, clock: Clock) -> str:
    return (await make_grant(engine, clock))[1]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def leaks(response: Response, token: str) -> bool:
    body = token.removeprefix("pno_")
    seen = response.text + "".join(f"{k}: {v}\n" for k, v in response.headers.items())
    return token in seen or body[:8] in seen


async def test_a_live_grant_reaches_the_program_with_its_grant(
    client: AsyncClient, program: Program, engine: AsyncEngine, clock: Clock
) -> None:
    grant, token = await make_grant(engine, clock)
    r = await client.post("/mcp", headers=bearer(token), content=b"{}")
    assert r.status_code == 200 and r.json() == {"read": 2}
    assert [found.id for found in program.grants] == [grant.id]
    assert r.headers["cache-control"] == "no-store"
    for method in ("GET", "DELETE"):
        assert (await client.request(method, "/mcp", headers=bearer(token))).status_code == 200


async def test_the_scheme_is_read_in_any_case(
    client: AsyncClient, program: Program, token: str
) -> None:
    r = await client.post("/mcp", headers={"Authorization": f"bearer {token}"})
    assert r.status_code == 200


async def test_without_a_token_the_answer_asks_for_one(
    client: AsyncClient, program: Program
) -> None:
    r = await client.post("/mcp")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert r.json()["detail"] == "A bearer token is needed."
    assert r.headers["cache-control"] == "no-store"
    for header in ("Basic dXNlcjpwYXNz", "Bearer", "Bearer ", "Token abc"):
        r = await client.post("/mcp", headers={"Authorization": header})
        assert r.status_code == 401, header
    assert program.grants == []


async def test_two_authorisation_headers_are_refused(
    client: AsyncClient, program: Program, token: str
) -> None:
    headers = [("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")]
    r = await client.post("/mcp", headers=headers)
    assert r.status_code == 401 and program.grants == []


async def test_a_token_that_is_wrong_revoked_or_expired_is_refused_without_repeating_it(
    client: AsyncClient,
    program: Program,
    engine: AsyncEngine,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    grant, token = await make_grant(engine, clock)
    _, expiring = await make_grant(engine, clock, "Short-lived")
    with caplog.at_level(logging.DEBUG):
        for wrong in (token[:-1] + ("A" if token[-1] != "A" else "B"), "pno_" + "x" * 43, "é"):
            value = f"Bearer {wrong}".encode("latin-1")
            r = await client.post("/mcp", headers={b"authorization": value})
            assert r.status_code == 401
            assert r.headers["www-authenticate"] == 'Bearer error="invalid_token"'
        async with engine.begin() as conn:
            await revoke(conn, grant.id, clock.now_ms)
        r = await client.post("/mcp", headers=bearer(token))
        assert r.status_code == 401 and not leaks(r, token)
        assert r.json()["detail"] == "The token is not valid, or has expired or been revoked."
        clock.advance(30 * DAY)
        r = await client.post("/mcp", headers=bearer(expiring))
        assert r.status_code == 401 and not leaks(r, expiring)
    assert program.grants == []
    for secret in (token, expiring):
        assert secret not in caplog.text and secret.removeprefix("pno_")[:8] not in caplog.text


async def test_a_session_cookie_is_refused_alone_and_with_a_token(
    client: AsyncClient, account: Owner, program: Program, token: str
) -> None:
    assert (await sign_in(client, account)).status_code == 200
    for headers in ({}, bearer(token)):
        r = await client.post("/mcp", headers=headers)
        assert r.status_code == 401, headers
        assert r.json() == {
            "detail": "Programs reach the hub here with a bearer token, not a browser's session.",
            "code": "use_bearer",
        }
        assert not leaks(r, token)
    assert program.grants == []


@pytest.mark.parametrize("path", ["/api/health", "/api/auth/state", "/api/dashboard", "/api/nope"])
async def test_a_bearer_token_is_refused_under_the_api(
    client: AsyncClient, token: str, path: str
) -> None:
    for header in (f"Bearer {token}", f"bearer {token}", "Bearer"):
        r = await client.get(path, headers={"Authorization": header})
        assert r.status_code == 401, (path, header)
        assert r.json() == {
            "detail": "The web app's interface takes a browser's session, not a bearer token.",
            "code": "use_session",
        }
        assert r.headers["cache-control"] == "no-store"
        assert not leaks(r, token)


async def test_a_bearer_token_is_refused_under_the_api_beside_a_session(
    client: AsyncClient, account: Owner, token: str
) -> None:
    assert (await sign_in(client, account)).status_code == 200
    assert (await client.get("/api/dashboard")).status_code == 200
    r = await client.get("/api/dashboard", headers=bearer(token))
    assert r.status_code == 401 and r.json()["code"] == "use_session"


async def test_other_authorisation_schemes_under_the_api_are_left_alone(
    client: AsyncClient,
) -> None:
    # A proxy that asks for a password may pass its own header on.
    r = await client.get("/api/health", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    assert r.status_code == 200


def proxying(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "proxy_user_header": HEADER,
            "proxy_secret": SecretStr(SECRET),
            "trusted_proxies": "172.18.0.0/16",
        }
    )


@pytest.mark.parametrize("secret", [True, False])
async def test_a_proxy_identity_header_is_refused(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    account: Owner,
    secret: bool,
) -> None:
    app = create_app(proxying(settings), engine, box=box, clock=clock)
    program = with_program(app)
    _, token = await make_grant(engine, clock)
    transport = ASGITransport(app=app, client=(PROXY, 50000))
    headers = bearer(token) | {HEADER: account.username}
    if secret:
        headers["X-Panoptes-Proxy-Secret"] = SECRET
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/mcp", headers=headers)
        assert r.status_code == 400
        assert r.json() == {
            "detail": f"Programs are not signed in by a proxy. Leave {HEADER} off requests to "
            "/mcp.",
            "code": "proxy_identity",
        }
        assert account.username not in r.text
        assert program.grants == []
        # Without the header the same token passes.
        del headers[HEADER]
        assert (await client.post("/mcp", headers=headers)).status_code == 200


async def test_an_origin_other_than_the_hubs_own_is_refused(
    client: AsyncClient, program: Program, token: str
) -> None:
    for headers in (
        {"Origin": "https://panoptes.example.test"},
        {"Origin": "https://test"},
        {"Origin": "http://test:8080"},
        {"Origin": "http://test", "Sec-Fetch-Site": "cross-site"},
    ):
        r = await client.post("/mcp", headers=bearer(token) | headers)
        assert r.status_code == 403, headers
        assert r.json() == {"detail": "Cross-site request refused. The hub's log says why."}
    assert program.grants == []
    r = await client.post("/mcp", headers=bearer(token) | {"Origin": "http://test"})
    assert r.status_code == 200


async def test_a_declared_body_over_the_cap_is_refused_before_the_token_is_looked_up(
    client: AsyncClient, program: Program, engine: AsyncEngine, token: str
) -> None:
    r = await client.post("/mcp", headers=bearer(token), content=b"x" * (MAX_BODY_BYTES + 1))
    assert r.status_code == 413 and r.json() == {"detail": "The request is too large."}
    async with engine.connect() as conn:
        assert (await conn.execute(select(grants.c.last_used_ms))).scalar_one() is None
    assert program.grants == []


async def test_a_body_at_the_cap_is_read(client: AsyncClient, program: Program, token: str) -> None:
    r = await client.post("/mcp", headers=bearer(token), content=b"x" * MAX_BODY_BYTES)
    assert r.status_code == 200 and r.json() == {"read": MAX_BODY_BYTES}


async def test_a_streamed_body_over_the_cap_is_refused(
    client: AsyncClient, program: Program, token: str
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        # Without a length, so that only counting what arrives can stop it.
        for _ in range(70):
            yield b"x" * 1_024

    r = await client.post("/mcp", headers=bearer(token), content=chunks())
    assert r.status_code == 413 and r.json() == {"detail": "The request is too large."}
    assert program.grants == []


async def test_the_call_past_the_limit_in_a_minute_is_refused(
    client: AsyncClient, program: Program, engine: AsyncEngine, clock: Clock
) -> None:
    _, token = await make_grant(engine, clock)
    _, other = await make_grant(engine, clock, "Desktop agent")
    for _ in range(CALLS_PER_MINUTE):
        assert (await client.post("/mcp", headers=bearer(token))).status_code == 200
    clock.advance(30_000)
    r = await client.post("/mcp", headers=bearer(token))
    assert r.status_code == 429
    assert r.json() == {"detail": "Too many calls. Wait a moment and try again."}
    assert r.headers["retry-after"] == "30"
    assert len(program.grants) == CALLS_PER_MINUTE
    # Each grant has a limit of its own.
    assert (await client.post("/mcp", headers=bearer(other))).status_code == 200
    clock.advance(30_000)
    assert (await client.post("/mcp", headers=bearer(token))).status_code == 200


def test_the_limit_forgets_the_oldest_grants_first() -> None:
    rates = GrantRates(limit=1, window_ms=60_000, most=2)
    assert rates.admit(1, 0) == 0
    assert rates.admit(2, 0) == 0
    assert rates.admit(1, 1) == 59_999
    # A third grant pushes out the one least recently seen, which was 2.
    assert rates.admit(3, 2) == 0
    assert rates.admit(2, 3) == 0
    assert rates.admit(1, 4) == 0


async def test_the_last_address_is_the_clients(
    client: AsyncClient, program: Program, engine: AsyncEngine, token: str
) -> None:
    assert (await client.post("/mcp", headers=bearer(token))).status_code == 200
    async with engine.connect() as conn:
        assert (await conn.execute(select(grants.c.last_address))).scalar_one() == "127.0.0.1"


async def test_an_unreadable_database_lets_no_one_through(
    client: AsyncClient,
    program: Program,
    engine: AsyncEngine,
    token: str,
    break_database: Callable[[], None],
) -> None:
    await engine.dispose()
    break_database()
    r = await client.post("/mcp", headers=bearer(token))
    assert r.status_code == 503 and not leaks(r, token)
    assert r.json() == {"detail": "The hub could not check the token. Try again shortly."}
    assert program.grants == []


@pytest.mark.parametrize("path", ["/mcp/", "/MCP", "/Mcp", "/mcp/x", "/mcp//", "/mcp%2F"])
async def test_only_the_exact_path_is_the_gate(
    client: AsyncClient, program: Program, token: str, path: str
) -> None:
    r = await client.post(path, headers=bearer(token), follow_redirects=False)
    assert r.status_code == 404, path
    assert r.json() == {"detail": "Not Found"}
    assert program.grants == []


@pytest.mark.parametrize("method", ["PUT", "PATCH", "HEAD", "OPTIONS"])
async def test_a_method_outside_the_row_is_refused(
    client: AsyncClient, program: Program, token: str, method: str
) -> None:
    r = await client.request(method, "/mcp", headers=bearer(token))
    assert r.status_code == 405, method
    assert r.headers["allow"] == "DELETE, GET, POST"
    assert program.grants == []


async def test_a_websocket_at_the_gate_is_closed(app: FastAPI, program: Program) -> None:
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        sent.append(message)

    scope: Scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"test")],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
        "subprotocols": [],
    }
    await app(scope, receive, send)
    assert [m["type"] for m in sent] == ["websocket.close"] and program.grants == []


@pytest.fixture
async def web_client(
    settings: Settings, engine: AsyncEngine, box: SecretBox, web_dir: Path, clock: Clock
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings.model_copy(update={"web_dir": web_dir}), engine, box=box, clock=clock)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.mark.parametrize(
    "path",
    [
        "/oauth",
        "/oauth/authorize",
        "/oauth/token",
        "/OAuth/token",
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-authorization-server",
        "/.well-known/anything",
        "/.WELL-KNOWN/x",
    ],
)
async def test_reserved_paths_are_never_the_web_app(web_client: AsyncClient, path: str) -> None:
    for method in ("GET", "POST"):
        r = await web_client.request(method, path)
        assert r.status_code == 404, (method, path)
        assert r.json() == {"detail": "Not Found"}


async def test_the_gate_with_nothing_behind_it_is_not_the_web_app(
    web_client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    # Until the server is mounted, a good token finds nothing, never the page.
    _, token = await make_grant(engine, clock)
    r = await web_client.get("/mcp", headers=bearer(token))
    assert r.status_code == 404 and "<title>" not in r.text


async def test_the_web_app_still_falls_back_to_its_page(web_client: AsyncClient) -> None:
    for path in ("/", "/issues/42", "/mcpx", "/oauthx", "/well-known", "/settings/access"):
        r = await web_client.get(path)
        assert r.status_code == 200 and "<title>Panoptes</title>" in r.text, path


def public_listener(app: FastAPI) -> FastAPI:
    """An app over the same state that the public listener would serve, with only the gate."""
    public = FastAPI()
    for name in ("engine", "clock", "proxy", "grant_rates"):
        setattr(public.state, name, getattr(app.state, name))
    public.add_middleware(Guard, listener="public")
    return public


async def test_a_grant_works_only_on_the_listener_it_was_made_for(
    app: FastAPI, client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    lan_program = with_program(app)
    public = public_listener(app)
    public_program = with_program(public)
    lan, lan_token = await make_grant(engine, clock)
    remote, public_token = await make_grant(engine, clock, "Connector", audience="public")
    transport = ASGITransport(app=public)
    async with AsyncClient(transport=transport, base_url="http://test") as outside:
        assert (await outside.post("/mcp", headers=bearer(lan_token))).status_code == 401
        assert (await outside.post("/mcp", headers=bearer(public_token))).status_code == 200
        # Nothing of the web app or its interface is served there yet.
        for path in ("/", "/api/health", "/api/auth/state", "/issues/42"):
            assert (await outside.get(path)).status_code == 404, path
    assert (await client.post("/mcp", headers=bearer(public_token))).status_code == 401
    assert (await client.post("/mcp", headers=bearer(lan_token))).status_code == 200
    assert [g.id for g in public_program.grants] == [remote.id]
    assert [g.id for g in lan_program.grants] == [lan.id]
