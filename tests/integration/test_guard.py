import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI, WebSocket
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import Message, Receive, Scope, Send

from accounts import Owner, csrf_headers, sign_in
from panoptes.api.guard import (
    MAX_BODY_BYTES,
    PUBLIC,
    ROUTES,
    WEB_FILES,
    Guard,
    RouteRow,
    route_for,
)
from panoptes.auth import passwords
from panoptes.auth.grants import Audience
from panoptes.store.auth import get_failures


@pytest.fixture
async def signed_in_client(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


def api_routes(app: FastAPI) -> list[tuple[str, str]]:
    # FastAPI keeps an included router as one entry in app.routes; this is the walk its own
    # OpenAPI generator makes, with each route under its full path.
    return [
        (method, route.path)
        for route in iter_route_contexts(app.routes)
        if route.path is not None and route.path.startswith("/api/")
        for method in sorted((route.methods or set()) - {"HEAD"})
    ]


async def test_every_api_route_needs_a_session_except_the_public_ones(
    account: Owner, client: AsyncClient, app: FastAPI
) -> None:
    headers = await csrf_headers(client)
    protected = [route for route in api_routes(app) if route not in PUBLIC]
    # A walk that found nothing to check would pass for the wrong reason.
    assert ("POST", "/api/auth/sign-out") in protected
    for route in (
        "/api/dashboard",
        "/api/diagnostics",
        "/api/facts",
        "/api/issues",
        "/api/issues/{issue_id}",
        "/api/learning",
        "/api/maintenance",
        "/api/quiet-hours",
        "/api/streams/{stream_id}/logs",
        "/api/settings/model",
        "/api/settings/presets",
        "/api/settings/spend",
        "/api/settings/notifications",
        "/api/settings/notifications/deliveries",
    ):
        assert ("GET", route) in protected
    assert ("DELETE", "/api/quiet-hours/{quiet_hours_id}") in protected
    assert ("POST", "/api/facts") in protected
    assert ("PUT", "/api/facts/{fact_id}") in protected
    assert ("DELETE", "/api/facts/{fact_id}") in protected
    assert ("PATCH", "/api/settings/model") in protected
    assert ("PUT", "/api/settings/model/keys/{preset_id}") in protected
    assert ("DELETE", "/api/settings/model/keys/{preset_id}") in protected
    assert ("PATCH", "/api/settings/notifications") in protected
    assert ("POST", "/api/settings/notifications/channels") in protected
    assert ("PATCH", "/api/settings/notifications/channels/{channel_id}") in protected
    assert ("PUT", "/api/settings/notifications/channels/{channel_id}/address") in protected
    assert ("DELETE", "/api/settings/notifications/channels/{channel_id}") in protected
    assert ("POST", "/api/settings/notifications/channels/{channel_id}/test") in protected
    assert ("POST", "/api/learning/{source_id}/end") in protected
    assert ("GET", "/api/suggestions") in protected
    for verb in ("accept", "dismiss", "undo"):
        assert ("POST", f"/api/suggestions/{{suggestion_id}}/{verb}") in protected
    assert ("POST", "/api/streams/{stream_id}/pin") in protected
    assert ("GET", "/api/sources") in protected
    assert ("POST", "/api/sources/home-assistant") in protected
    assert ("POST", "/api/sources/home-assistant/test") in protected
    assert ("PATCH", "/api/sources/{source_id}") in protected
    assert ("PUT", "/api/sources/{source_id}/token") in protected
    assert ("POST", "/api/sources/{source_id}/test") in protected
    assert ("DELETE", "/api/sources/{source_id}") in protected
    assert ("POST", "/api/sources/hosts") in protected
    assert ("GET", "/api/sources/hosts/{source_id}/snippet") in protected
    assert ("POST", "/api/sources/hosts/{source_id}/fingerprint") in protected
    assert ("POST", "/api/sources/hosts/{source_id}/pin") in protected
    assert ("POST", "/api/sources/hosts/{source_id}/revoke") in protected
    assert ("POST", "/api/setup/home-assistant") in protected
    assert ("POST", "/api/setup/home-assistant/skip") in protected
    assert ("GET", "/api/digests") in protected
    assert ("GET", "/api/digests/{digest_id}") in protected
    assert ("GET", "/api/account/passkeys") in protected
    assert ("POST", "/api/account/passkeys/options") in protected
    assert ("POST", "/api/account/passkeys") in protected
    assert ("PATCH", "/api/account/passkeys/{passkey_id}") in protected
    assert ("POST", "/api/account/passkeys/{passkey_id}/remove") in protected
    assert len(protected) >= 4
    for method, path in protected:
        r = await client.request(
            method, path.replace("{", "").replace("}", ""), headers=headers, json={}
        )
        assert r.status_code == 401, (method, path)
        assert r.json() == {"detail": "Sign in first."}


async def test_the_public_routes_are_the_ones_intended() -> None:
    assert (
        frozenset(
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
        == PUBLIC
    )


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
async def test_unknown_api_path_is_401_signed_out_and_404_signed_in(
    client_with_web: AsyncClient, account: Owner, method: str
) -> None:
    headers = await csrf_headers(client_with_web)
    for path in ("/api/nope", "/api/auth/nope", "/api/health/x"):
        r = await client_with_web.request(method, path, headers=headers)
        assert r.status_code == 401 and r.headers["content-type"] == "application/json"
    assert (await sign_in(client_with_web, account)).status_code == 200
    headers = await csrf_headers(client_with_web)
    for path in ("/api/nope", "/api/auth/nope"):
        r = await client_with_web.request(method, path, headers=headers)
        assert r.status_code in {404, 405}, (method, path)
        assert r.headers["content-type"] == "application/json"


@pytest.mark.parametrize(
    ("headers", "detail"),
    [
        ({"Origin": "https://evil.example"}, "Cross-site request refused. The hub's log says why."),
        ({"Origin": "https://test"}, "Cross-site request refused. The hub's log says why."),
        ({"Origin": "null"}, "Cross-site request refused. The hub's log says why."),
        ({"Sec-Fetch-Site": "cross-site"}, "Cross-site request refused. The hub's log says why."),
        ({"X-CSRF-Token": ""}, "This page is out of date. Reload it and try again."),
        ({"X-CSRF-Token": "not the token"}, "This page is out of date. Reload it and try again."),
        ({}, "This page is out of date. Reload it and try again."),
    ],
)
@pytest.mark.parametrize("path", ["/api/auth/sign-out", "/api/auth/sign-out-everywhere"])
async def test_state_change_without_origin_match_or_token_is_refused(
    signed_in_client: AsyncClient, headers: dict[str, str], detail: str, path: str
) -> None:
    # The right token goes with a foreign origin, so that only the origin is wrong.
    token = {} if not headers or "X-CSRF-Token" in headers else await csrf_headers(signed_in_client)
    r = await signed_in_client.post(path, headers=token | headers)
    assert r.status_code == 403 and r.json() == {"detail": detail}
    # Nothing changed: the session survives.
    assert (await signed_in_client.get("/api/auth/state")).json()["signed_in"] is True


async def test_a_token_that_is_not_ascii_is_refused(signed_in_client: AsyncClient) -> None:
    headers = {b"X-CSRF-Token": "t\u00f6ken".encode("latin-1")}
    r = await signed_in_client.post("/api/auth/sign-out", headers=headers)
    assert r.status_code == 403


@pytest.mark.parametrize("site", ["same-origin", "none"])
async def test_same_origin_requests_pass(signed_in_client: AsyncClient, site: str) -> None:
    headers = await csrf_headers(signed_in_client)
    headers |= {"Origin": "http://test", "Sec-Fetch-Site": site}
    assert (await signed_in_client.post("/api/auth/sign-out", headers=headers)).status_code == 204


async def test_signed_in_the_token_is_the_sessions_not_the_cookies(
    account: Owner, client: AsyncClient
) -> None:
    cookie_token = await csrf_headers(client)
    assert (await sign_in(client, account)).status_code == 200
    assert (await csrf_headers(client)) != cookie_token
    r = await client.post("/api/auth/sign-out", headers=cookie_token)
    assert r.status_code == 403


async def test_signed_out_post_needs_the_csrf_cookie_token(
    account: Owner, client: AsyncClient, engine: AsyncEngine
) -> None:
    body = {"username": account.username, "password": account.password, "code": account.code()}
    # No cookie yet, so no token can match, not even an empty one.
    r = await client.post("/api/auth/sign-in", json=body, headers={"X-CSRF-Token": ""})
    assert r.status_code == 403
    await csrf_headers(client)
    r = await client.post("/api/auth/sign-in", json=body)
    assert r.status_code == 403
    r = await client.post(
        "/api/auth/sign-in",
        json=body,
        headers=await csrf_headers(client) | {"Origin": "https://evil.example"},
    )
    assert r.status_code == 403
    # None of them was a sign-in, or a failure.
    assert "panoptes_session" not in client.cookies
    async with engine.connect() as conn:
        assert await get_failures(conn, "127.0.0.1") is None
    assert (await sign_in(client, account)).status_code == 200


async def test_health_and_static_stay_public(client_with_web: AsyncClient) -> None:
    assert (await client_with_web.get("/api/health")).status_code == 200
    assert "<title>Panoptes</title>" in (await client_with_web.get("/")).text
    assert (await client_with_web.get("/assets/app.js")).status_code == 200
    assert (await client_with_web.get("/issues/42")).status_code == 200
    assert (await client_with_web.get("/api")).status_code == 404


async def test_api_responses_are_not_stored(client_with_web: AsyncClient) -> None:
    for path in ("/api/auth/state", "/api/health", "/api/nope"):
        r = await client_with_web.get(path)
        assert r.headers["cache-control"] == "no-store", path


async def test_an_unreadable_session_signs_no_one_in(
    signed_in_client: AsyncClient, engine: AsyncEngine, break_database: Callable[[], None]
) -> None:
    await engine.dispose()
    break_database()
    # The token a signed-out page holds passes, so that the answer is about the session.
    headers = {"X-CSRF-Token": signed_in_client.cookies["panoptes_csrf"]}
    r = await signed_in_client.post("/api/auth/sign-out", headers=headers)
    assert r.status_code == 401
    assert (await signed_in_client.get("/api/health")).status_code == 503


async def test_paths_outside_the_api_pass_untouched(app: FastAPI) -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/somewhere")
        # No guard answer: the app's own 404 or 405, not 401 or 403.
        assert r.status_code in {404, 405}


class Recorder:
    """An ASGI app that records whether a scope reached it."""

    def __init__(self) -> None:
        self.reached: list[str] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.reached.append(scope["type"])


async def test_lifespan_and_websockets_outside_the_api_pass_untouched() -> None:
    inner = Recorder()
    guard = Guard(inner)
    await guard({"type": "lifespan"}, _never_receive, _never_send)
    await guard(websocket_scope("/live"), _never_receive, _never_send)
    assert inner.reached == ["lifespan", "websocket"]


async def test_a_websocket_under_the_api_is_refused(app: FastAPI) -> None:
    reached: list[str] = []

    @app.websocket("/api/live")
    async def live(websocket: WebSocket) -> None:
        reached.append("live")
        await websocket.accept()

    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        sent.append(message)

    # Refused before it is accepted, so that the server answers the handshake with 403.
    await app(websocket_scope("/api/live"), receive, send)
    assert reached == [] and [m["type"] for m in sent] == ["websocket.close"]


def websocket_scope(path: str) -> Scope:
    return {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"test")],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
        "subprotocols": [],
    }


async def _never_receive() -> Message:
    raise AssertionError("the guard should not read the request")


async def _never_send(message: Message) -> None:
    raise AssertionError("the guard should not answer")


@pytest.mark.parametrize(
    ("origin", "base_url", "headers", "warning"),
    [
        (
            "https://test",
            "http://test",
            {},
            "A request was refused because the page was loaded over https but the hub was "
            "reached over http. Behind a reverse proxy that serves HTTPS, the proxy must be "
            "listed in PANOPTES_TRUSTED_PROXIES and send X-Forwarded-Proto and X-Forwarded-For.",
        ),
        (
            "http://test",
            "http://test",
            {"Sec-Fetch-Site": "cross-site"},
            "A request was refused because the browser said it came from another site.",
        ),
        (
            "http://panoptes.example",
            "http://test",
            {},
            "A request was refused because its origin names another host than the request's "
            "Host header. Behind a reverse proxy, it must pass on the original Host header and "
            "be listed in PANOPTES_TRUSTED_PROXIES.",
        ),
    ],
)
async def test_a_refused_origin_says_what_to_fix_once(
    app: FastAPI,
    caplog: pytest.LogCaptureFixture,
    origin: str,
    base_url: str,
    headers: dict[str, str],
    warning: str,
) -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url=base_url) as client:
        token = await csrf_headers(client)
        with caplog.at_level(logging.WARNING, logger="panoptes.api.guard"):
            for _ in range(3):
                r = await client.post(
                    "/api/auth/sign-out", headers=token | headers | {"Origin": origin}
                )
                assert r.status_code == 403
    assert [record.getMessage() for record in caplog.records] == [warning]
    assert "panoptes.example" not in caplog.text


async def test_a_route_added_later_is_protected_too(client: AsyncClient, app: FastAPI) -> None:
    later = APIRouter()

    @later.post("/api/later/{name}")
    async def unguarded(name: str) -> dict[str, str]:
        return {"reached": name}

    app.include_router(later)
    assert ("POST", "/api/later/{name}") in api_routes(app)
    r = await client.post("/api/later/x", headers=await csrf_headers(client))
    assert r.status_code == 401


@pytest.fixture
def no_hashing(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Records any password check, which a body refused for its size must never reach."""
    calls: list[str] = []

    async def verify(stored: str | None, password: str) -> bool:
        calls.append(password[:8])
        return False

    monkeypatch.setattr(passwords, "verify_password", verify)
    monkeypatch.setattr("panoptes.api.auth.verify_password", verify)
    return calls


async def test_oversized_body_is_refused_before_any_work(
    account: Owner, client: AsyncClient, engine: AsyncEngine, no_hashing: list[str]
) -> None:
    headers = await csrf_headers(client)
    body = b'{"username": "' + b"x" * MAX_BODY_BYTES + b'"}'
    assert len(body) > MAX_BODY_BYTES
    r = await client.post(
        "/api/auth/sign-in", content=body, headers=headers | {"Content-Type": "application/json"}
    )
    assert r.status_code == 413 and r.json() == {"detail": "The request is too large."}
    assert r.headers["cache-control"] == "no-store"
    assert no_hashing == []
    # Not a failed sign-in either: nothing of the request was looked at.
    async with engine.connect() as conn:
        assert await get_failures(conn, "127.0.0.1") is None


async def test_a_body_at_the_limit_is_read(client: AsyncClient, account: Owner) -> None:
    headers = await csrf_headers(client) | {"Content-Type": "application/json"}
    padding = b" " * (MAX_BODY_BYTES - len(b"{}"))
    r = await client.post("/api/auth/sign-in", content=b"{}" + padding, headers=headers)
    assert r.status_code == 422


async def test_streamed_body_over_the_limit_is_refused(
    account: Owner, client: AsyncClient, no_hashing: list[str]
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        # Sent without a length, so that only counting what arrives can stop it.
        yield b'{"username": "'
        for _ in range(70):
            yield b"x" * 1_024

    headers = await csrf_headers(client) | {"Content-Type": "application/json"}
    r = await client.post("/api/auth/sign-in", content=chunks(), headers=headers)
    assert r.status_code == 413 and r.json() == {"detail": "The request is too large."}
    assert no_hashing == []


async def test_a_length_in_digits_other_than_ascii_is_not_read_as_one(
    account: Owner, client: AsyncClient
) -> None:
    # A superscript two counts as a digit to `str.isdigit`, and `int` cannot read it.
    headers = {k.encode(): v.encode() for k, v in (await csrf_headers(client)).items()}
    headers |= {b"content-type": b"application/json", b"content-length": "\u00b2".encode("latin-1")}
    r = await client.post("/api/auth/sign-in", content=b"{}", headers=headers)
    assert r.status_code == 422


async def test_the_limit_holds_for_a_signed_in_route_and_an_unknown_path(
    signed_in_client: AsyncClient,
) -> None:
    headers = await csrf_headers(signed_in_client)
    big = b"x" * (MAX_BODY_BYTES + 1)
    for path in ("/api/account/password", "/api/nope"):
        r = await signed_in_client.post(path, content=big, headers=headers)
        assert r.status_code == 413, path


async def test_settings_patch_keeps_its_own_smaller_limit(signed_in_client: AsyncClient) -> None:
    r = await signed_in_client.patch(
        "/api/settings/pipeline",
        json={"interval_seconds": "x" * 20_000},
        headers=await csrf_headers(signed_in_client),
    )
    assert r.status_code == 413 and r.json() == {"detail": "The request is too large."}


def test_every_path_has_the_gate_intended() -> None:
    both: frozenset[Audience] = frozenset({"lan", "public"})
    lan: frozenset[Audience] = frozenset({"lan"})
    files = (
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
    assert (
        RouteRow("exact", "/mcp", frozenset({"POST"}), "grant", both),
        RouteRow("exact", "/mcp/revoke", frozenset({"POST"}), "grant", both),
        RouteRow(
            "exact", "/.well-known/oauth-protected-resource/mcp", frozenset({"GET"}), "open", both
        ),
        RouteRow(
            "exact", "/.well-known/oauth-protected-resource", frozenset({"GET"}), "open", both
        ),
        RouteRow(
            "exact", "/.well-known/oauth-authorization-server", frozenset({"GET"}), "open", both
        ),
        RouteRow("exact", "/oauth/authorize", frozenset({"GET"}), "oauth", both),
        RouteRow("exact", "/oauth/token", frozenset({"POST"}), "oauth", both),
        RouteRow("exact", "/oauth/revoke", frozenset({"POST"}), "oauth", both),
        RouteRow("exact", "/oauth/register", frozenset({"POST"}), "oauth", both),
        RouteRow("exact", "/api/auth/state", None, "session", both),
        RouteRow("exact", "/api/auth/sign-in", None, "session", both),
        RouteRow("exact", "/api/auth/passkey/options", None, "session", both),
        RouteRow("exact", "/api/auth/passkey/sign-in", None, "session", both),
        RouteRow("exact", "/api/auth/sign-out", None, "session", both),
        RouteRow("exact", "/api/oauth/consent", None, "session", both),
        RouteRow("exact", "/connect", None, "web", both),
        *(RouteRow("exact", path, None, "web", both) for path in files),
        RouteRow("prefix", "/assets/", None, "web", both),
        RouteRow("prefix", "/fonts/", None, "web", both),
        RouteRow("prefix", "/api/", None, "session", lan),
        RouteRow("prefix", "/", None, "web", lan),
    ) == ROUTES


@pytest.mark.parametrize(
    ("path", "gate"),
    [
        ("/mcp", "grant"),
        ("/mcp/revoke", "grant"),
        ("/api/", "session"),
        ("/api/health", "session"),
        ("/api/nope/deeper", "session"),
        ("/", "web"),
        ("/api", "web"),
        ("/issues/42", "web"),
        ("/mcpx", "web"),
        ("/oauthx/y", "web"),
        ("/assets/app.js", "web"),
        ("/mcp.", "web"),
        ("/mcp;x", "web"),
        ("/mcp ", "web"),
        ("/connect", "web"),
        ("/fonts/red-hat-text-latin.woff2", "web"),
        ("/api/auth/state", "session"),
        ("/api/oauth/consent", "session"),
        ("/.well-known/oauth-protected-resource/mcp", "open"),
        ("/.well-known/oauth-authorization-server", "open"),
        ("/oauth/authorize", "oauth"),
        ("/oauth/token", "oauth"),
        ("/oauth/revoke", "oauth"),
        ("/oauth/register", "oauth"),
    ],
)
def test_each_path_finds_its_row(path: str, gate: str) -> None:
    row = route_for(path)
    assert row is not None and row.gate == gate, path


@pytest.mark.parametrize(
    "path",
    [
        "/mcp/",
        "/MCP",
        "/mcp/x",
        "/oauth",
        "/oauth/",
        "/oauth/token/",
        "/oauth/register/",
        "/OAUTH/token",
        "/.well-known",
        "/.well-known/oauth-protected-resource/",
        "/.well-known/oauth-protected-resource/mcp/",
        "/.well-known/OAuth-Authorization-Server",
        "/.Well-Known/x",
        "//mcp",
        "///mcp/",
        "//oauth/token",
        "/mcp\n",
        "/mcp\x00",
        "/mcp\t",
        "/mcp\x7f",
        "/mcp/revoke\n",
        "/api/health\n",
        "/\n",
        "/issues/\x1f",
        "/.well-known/oauth-authorization-server\n",
    ],
)
def test_a_reserved_path_without_a_row_has_none(path: str) -> None:
    # No gate is the decision: such a path is refused before anything reads it.
    assert route_for(path) is None


def test_the_public_listener_serves_every_file_the_web_app_ships_beside_its_page() -> None:
    # The sign-in page on the public listener loads these; one added to `web/public` must be
    # listed too, or it is not found there.
    public = Path(__file__).parents[2] / "web" / "public"
    files = {f"/{entry.name}" for entry in public.iterdir() if entry.is_file()}
    folders = {f"/{entry.name}/" for entry in public.iterdir() if entry.is_dir()}
    assert files == set(WEB_FILES)
    prefixes = {row.path for row in ROUTES if row.match == "prefix" and "public" in row.listeners}
    assert folders | {"/assets/"} == prefixes
