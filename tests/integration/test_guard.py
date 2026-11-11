from collections.abc import Callable

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Owner, csrf_headers, sign_in
from panoptes.api.guard import PUBLIC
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
        ({"Origin": "https://evil.example"}, "Cross-site request refused."),
        ({"Origin": "https://test"}, "Cross-site request refused."),
        ({"Origin": "null"}, "Cross-site request refused."),
        ({"Sec-Fetch-Site": "cross-site"}, "Cross-site request refused."),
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


async def test_other_paths_and_scopes_pass_untouched(app: FastAPI) -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/somewhere")
        # No guard answer: the app's own 404 or 405, not 401 or 403.
        assert r.status_code in {404, 405}


async def test_a_route_added_later_is_protected_too(client: AsyncClient, app: FastAPI) -> None:
    later = APIRouter()

    @later.post("/api/later/{name}")
    async def unguarded(name: str) -> dict[str, str]:
        return {"reached": name}

    app.include_router(later)
    assert ("POST", "/api/later/{name}") in api_routes(app)
    r = await client.post("/api/later/x", headers=await csrf_headers(client))
    assert r.status_code == 401
