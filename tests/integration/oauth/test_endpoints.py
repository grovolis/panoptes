"""The token and revocation endpoints as a client meets them: revocation, the gate's limits on
every OAuth endpoint, and no secret left in the log, the database or the data directory."""

import logging
from collections.abc import AsyncIterator, Mapping
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from oauth_flow import (
    CLAUDE_CODE,
    CONSENT_COOKIE,
    LAN,
    PUBLIC,
    Asking,
    authorize,
    bearer,
    client_of,
    code_for,
    consent,
    exchange,
    grant_rows,
    refresh,
    single,
    tokens_for,
)
from panoptes.config import Settings
from panoptes.store.audit import recent

DAY = 86_400_000
CODEX = "https://chatgpt.com/oauth/codex/client.json"
HEADER = "Remote-User"
PROXY_SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)
PROXY = "172.18.0.2"


# The revocation endpoint


async def test_revoking_a_token_ends_its_grant(
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
) -> None:
    tokens = await tokens_for(oauth_owner, oauth_client, account)
    access, refreshing = str(tokens["access_token"]), str(tokens["refresh_token"])
    form = {"token": access, "client_id": CODEX}
    # Another client's token is not its to end, and says nothing either way.
    r = await oauth_client.post("/oauth/revoke", data=form)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert (await oauth_client.post("/mcp", json={}, headers=bearer(access))).status_code == 200
    r = await oauth_client.post(
        "/oauth/revoke", data={"token": access, "client_id": "https://nobody.example.test/c"}
    )
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    r = await oauth_client.post(
        "/oauth/revoke", data={"token": "pna_unknown"} | {"client_id": CLAUDE_CODE}
    )
    assert r.status_code == 200
    r = await oauth_client.post("/oauth/revoke", data={"client_id": CLAUDE_CODE})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    r = await oauth_client.post(
        "/oauth/revoke", data={"token": refreshing, "client_id": CLAUDE_CODE}
    )
    assert r.status_code == 200
    assert (await oauth_client.post("/mcp", json={}, headers=bearer(access))).status_code == 401
    (grant,) = await grant_rows(engine)
    assert grant.revoked_ms is not None


# What the gate holds the endpoints to


async def test_the_endpoints_are_throttled_per_address_and_for_the_hub(
    oauth_public: FastAPI,
) -> None:
    async with client_of(oauth_public, PUBLIC, "198.51.100.200") as one:
        for _ in range(10):
            r = await one.post("/oauth/token", data={"grant_type": "refresh_token"})
            assert r.status_code != 429
        r = await one.post("/oauth/token", data={"grant_type": "refresh_token"})
        assert r.status_code == 429 and "retry-after" in r.headers
        assert (await one.get(f"/oauth/authorize?{Asking().query()}")).status_code == 429
    # Fifty more from five other addresses fill the hub's minute.
    for n in range(5):
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{210 + n}") as other:
            for _ in range(10):
                r = await other.post("/oauth/revoke", data={})
                assert r.status_code != 429
    async with client_of(oauth_public, PUBLIC, "198.51.100.220") as late:
        assert (await late.post("/oauth/revoke", data={})).status_code == 429


async def test_a_form_over_four_kib_or_not_a_form_is_refused(
    oauth_client: AsyncClient,
) -> None:
    r = await oauth_client.post("/oauth/token", data={"code": "x" * 5000})
    assert r.status_code == 413

    async def streamed() -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b"a" * 1000

    r = await oauth_client.post(
        "/oauth/token",
        content=streamed(),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 413
    r = await oauth_client.post("/oauth/token", json={"grant_type": "refresh_token"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    r = await oauth_client.get(f"/oauth/authorize?state={'x' * 5000}")
    assert r.status_code == 414


async def test_the_endpoints_take_only_their_methods_and_need_the_listeners_address(
    oauth_client: AsyncClient, app: FastAPI
) -> None:
    assert (await oauth_client.get("/oauth/token")).status_code == 405
    assert (await oauth_client.post("/oauth/authorize")).status_code == 405
    assert (await oauth_client.get("/oauth/revoke")).status_code == 405
    assert (await oauth_client.post("/oauth/token/")).status_code == 404
    # The hub's port with no address set offers no OAuth at all.
    async with client_of(app, "http://test") as plain:
        assert (await plain.get(f"/oauth/authorize?{Asking().query()}")).status_code == 404
        assert (await plain.post("/oauth/token", data={})).status_code == 404
        assert (await plain.post("/oauth/revoke", data={})).status_code == 404


async def test_a_session_or_proxy_header_counts_for_nothing_at_the_token_endpoint(
    oauth_owner: AsyncClient, account: Owner
) -> None:
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
    # The browser's cookies ride along, and the hub neither needs nor checks them; the code is
    # judged on its own, without the page's token.
    r = await exchange(oauth_owner, asking, code)
    assert r.status_code == 200


# Secrets


async def test_nothing_secret_reaches_the_log_or_the_data_directory(
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    settings: Settings,
    engine: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    asking = Asking()
    opened = await authorize(oauth_owner, asking)
    handle = opened.cookies[CONSENT_COOKIE]
    decided = await consent(oauth_owner, account)
    code = single(urlsplit(decided.json()["redirect"]).query)["code"]
    first = (await exchange(oauth_client, asking, code)).json()
    second = (await refresh(oauth_client, first["refresh_token"])).json()
    # A replay and a reused refresh token, each refused and ending the grant, are logged
    # without the secret they carried.
    await exchange(oauth_client, asking, code)
    await refresh(oauth_client, first["refresh_token"])
    await oauth_client.post(
        "/oauth/revoke", data={"token": second["access_token"], "client_id": CLAUDE_CODE}
    )
    secrets = [
        handle,
        code,
        asking.verifier,
        first["access_token"],
        first["refresh_token"],
        second["access_token"],
        second["refresh_token"],
    ]
    logged = "\n".join(
        f"{record.getMessage()} {record.args!r} {record.exc_text or ''}"
        for record in caplog.records
    )
    async with engine.connect() as conn:
        tables = [
            row[0]
            for row in await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        ]
        dumped = ""
        for table in tables:
            rows = await conn.execute(text(f'SELECT * FROM "{table}"'))  # noqa: S608  (names from the schema)
            dumped += repr(list(rows))
    files = b"".join(path.read_bytes() for path in settings.data_dir.rglob("*") if path.is_file())
    for secret in secrets:
        assert secret not in logged
        assert secret not in dumped
        assert secret.encode() not in files


async def test_one_network_of_ipv6_addresses_is_one_address_to_the_limit(
    oauth_public: FastAPI,
) -> None:
    async with client_of(oauth_public, PUBLIC, "2001:db8:1:2::1") as one:
        for _ in range(10):
            assert (await one.post("/oauth/revoke", data={})).status_code != 429
    # Another address of the same /64, as a client rotating through its own network would use.
    async with client_of(oauth_public, PUBLIC, "2001:db8:1:2::ffff") as other:
        assert (await other.post("/oauth/revoke", data={})).status_code == 429
    async with client_of(oauth_public, PUBLIC, "2001:db8:1:3::1") as elsewhere:
        assert (await elsewhere.post("/oauth/revoke", data={})).status_code != 429


async def test_sign_ins_have_a_budget_of_their_own(oauth_public: FastAPI) -> None:
    # Token and revocation requests filling the hub's minute leave authorisation requests their
    # own, and the reverse.
    for n in range(6):
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{150 + n}") as client:
            for _ in range(10):
                assert (await client.post("/oauth/token", data={})).status_code != 429
    async with client_of(oauth_public, PUBLIC, "198.51.100.170") as late:
        assert (await late.post("/oauth/token", data={})).status_code == 429
        assert (await late.get(f"/oauth/authorize?{Asking().query()}")).status_code == 302
    # The one above, and 59 more, fill the minute of sign-ins.
    for n in range(59):
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{180 + n // 10}") as client:
            r = await client.get(f"/oauth/authorize?{Asking().query()}")
            assert r.status_code != 429
    async with client_of(oauth_public, PUBLIC, "198.51.100.199") as last:
        assert (await last.get(f"/oauth/authorize?{Asking().query()}")).status_code == 429


async def test_each_listener_has_its_own_budget_for_the_hub(
    oauth_public: FastAPI, oauth_hub: FastAPI
) -> None:
    # Strangers filling the public port's minute, of tokens and of sign-ins alike, leave the LAN's
    # programs their renewals and the owner their sign-ins there.
    for n in range(6):
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{100 + n}") as client:
            for _ in range(10):
                assert (await client.post("/oauth/token", data={})).status_code != 429
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{110 + n}") as client:
            for _ in range(10):
                r = await client.get(f"/oauth/authorize?{Asking().query()}")
                assert r.status_code != 429
    async with client_of(oauth_public, PUBLIC, "198.51.100.120") as late:
        assert (await late.post("/oauth/token", data={})).status_code == 429
        assert (await late.get(f"/oauth/authorize?{Asking().query()}")).status_code == 429
    async with client_of(oauth_hub, LAN, "192.0.2.40") as inside:
        assert (await inside.post("/oauth/token", data={})).status_code == 400
        lan_asking = Asking(resource=f"{LAN}/mcp")
        assert (await inside.get(f"/oauth/authorize?{lan_asking.query()}")).status_code == 302


async def test_a_refresh_scope_is_single_spaced(
    oauth_owner: AsyncClient, oauth_client: AsyncClient, account: Owner
) -> None:
    tokens = await tokens_for(oauth_owner, oauth_client, account)
    for scope in ("read  logs", "read\tlogs", " read"):
        r = await refresh(oauth_client, str(tokens["refresh_token"]), scope=scope)
        assert r.status_code == 400 and r.json()["error"] == "invalid_scope", scope


async def test_each_step_is_recorded_for_the_access_page(
    oauth_owner: AsyncClient,
    oauth_public: FastAPI,
    oauth_lan: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    async def calls(grant_id: int) -> list[tuple[str, str | None, str, str | None]]:
        async with engine.connect() as conn:
            found = await recent(conn, grant_id, 50)
        return [(c.tool, c.target, c.outcome, c.error_code) for c in reversed(found)]

    peers = iter(f"198.51.100.{n}" for n in range(60, 120))

    async def post(path: str, data: dict[str, str]) -> Response:
        async with client_of(oauth_public, PUBLIC, next(peers)) as client:
            return await client.post(path, data=data)

    # Exchanged, refreshed, revoked by its client.
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
    first = (await exchange(_Poster(post), asking, code)).json()
    second = (await refresh(_Poster(post), first["refresh_token"])).json()
    await post("/oauth/revoke", {"token": second["access_token"], "client_id": CLAUDE_CODE})
    (one,) = await grant_rows(engine)
    assert await calls(one.id) == [
        ("oauth/token", "code", "ok", None),
        ("oauth/refresh", None, "ok", None),
        ("revoke", None, "ok", None),
    ]

    # A replayed code.
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
    await exchange(_Poster(post), asking, code)
    await exchange(_Poster(post), asking, code)
    two = (await grant_rows(engine))[-1]
    assert await calls(two.id) == [
        ("oauth/token", "code", "ok", None),
        ("oauth/token", "code", "refused", "replayed"),
    ]

    # A reused refresh token.
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
    tokens = (await exchange(_Poster(post), asking, code)).json()
    await refresh(_Poster(post), tokens["refresh_token"])
    await refresh(_Poster(post), tokens["refresh_token"])
    three = (await grant_rows(engine))[-1]
    assert await calls(three.id) == [
        ("oauth/token", "code", "ok", None),
        ("oauth/refresh", None, "ok", None),
        ("oauth/refresh", None, "refused", "reused"),
    ]

    # Each is listed as ended, with what it did, on the Access page.
    clock.advance(30_000)
    assert (await sign_in(oauth_lan, account)).status_code == 200
    listed = (await oauth_lan.get("/api/access")).json()
    assert {g["id"] for g in listed["ended"]} == {one.id, two.id, three.id}
    assert all(g["client_id"] == CLAUDE_CODE for g in listed["ended"])
    activity = (await oauth_lan.get(f"/api/access/{two.id}/activity")).json()["calls"]
    assert activity[0]["tool"] == "oauth/token" and activity[0]["error_code"] == "replayed"


class _Poster:
    def __init__(self, post: Any) -> None:
        self._post = post

    async def post(self, url: str, *, data: Mapping[str, Any] | None = None) -> Response:
        response: Response = await self._post(url, dict(data or {}))
        return response
