"""Dynamic Client Registration (RFC 7591): off until the owner turns it on, then a public client
with PKCE may register itself, within the gate's limits and a cap of 20, and is inert until the
owner allows it; one never used goes after a day, and turning registration off ends nothing the
owner allowed."""

import asyncio
import json
import re
import sqlite3
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from oauth_flow import (
    LAN,
    PUBLIC,
    Asking,
    authorize,
    bearer,
    client_of,
    code_for,
    consent,
    count,
    exchange,
    grant_rows,
    refresh,
    single,
    tokens_for,
)
from panoptes.db.schema import grants, oauth_clients
from panoptes.restore import restore_copy
from panoptes.store.grants import read_epoch
from panoptes.store.housekeeping import housekeep
from panoptes.store.oauth_clients import forget_unused, register_client, set_registration

DAY = 86_400_000
CALLBACK = "https://assistant.example.test/oauth/callback"
LOOPBACK = "http://127.0.0.1:8123/callback"
REGISTERED = re.compile(r"registered-[0-9a-f]{32}")
WRONG = "a wrong password, long enough"


def metadata(**changes: object) -> dict[str, object]:
    values: dict[str, object] = {
        "client_name": "Example assistant",
        "redirect_uris": [CALLBACK],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    values |= changes
    return {k: v for k, v in values.items() if v is not None}


async def register(client: AsyncClient, body: object) -> Response:
    return await client.post("/oauth/register", json=body)


@pytest.fixture
async def lan_owner(oauth_lan: AsyncClient, account: Owner) -> AsyncClient:
    """The owner on the hub's port, where Settings, Access is."""
    assert (await sign_in(oauth_lan, account)).status_code == 200
    # On to the next code, so that signing in on the public port too is not refused as a replay.
    account.clock.advance(30_000)
    return oauth_lan


async def switch(owner: AsyncClient, account: Owner, *, on: bool, **extra: object) -> Response:
    body: dict[str, object] = {"on": on, "password": account.password} | extra
    return await owner.post(
        "/api/access/registration", json=body, headers=await csrf_headers(owner)
    )


@pytest.fixture
async def opened(lan_owner: AsyncClient, account: Owner) -> AsyncClient:
    assert (await switch(lan_owner, account, on=True)).status_code == 200
    return lan_owner


async def registered(client: AsyncClient, **changes: object) -> dict[str, Any]:
    r = await register(client, metadata(**changes))
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


async def server_document(client: AsyncClient) -> dict[str, Any]:
    r = await client.get("/.well-known/oauth-authorization-server")
    assert r.status_code == 200
    found: dict[str, Any] = r.json()
    return found


async def access(owner: AsyncClient) -> dict[str, Any]:
    r = await owner.get("/api/access")
    assert r.status_code == 200
    found: dict[str, Any] = r.json()
    return found


# Off, and turning it on


async def test_registration_is_off_until_the_owner_turns_it_on(
    oauth_client: AsyncClient, oauth_lan: AsyncClient, lan_owner: AsyncClient, engine: AsyncEngine
) -> None:
    r = await register(oauth_client, metadata())
    assert r.status_code == 404
    assert "registration_endpoint" not in await server_document(oauth_client)
    assert "registration_endpoint" not in await server_document(oauth_lan)
    shown = await access(lan_owner)
    assert shown["registration"] is False and shown["registered"] == []
    assert await count(engine, oauth_clients) == 0


async def test_turning_it_on_or_off_needs_the_owner_to_confirm(
    oauth_client: AsyncClient, lan_owner: AsyncClient, account: Owner
) -> None:
    body = {"on": True}
    r = await lan_owner.post(
        "/api/access/registration", json=body, headers=await csrf_headers(lan_owner)
    )
    assert r.status_code == 422
    r = await switch(lan_owner, account, on=True)
    assert r.status_code == 200 and r.json() == {"registration": True}
    assert (await access(lan_owner))["registration"] is True
    assert (await register(oauth_client, metadata())).status_code == 201
    r = await lan_owner.post(
        "/api/access/registration", json={"on": False}, headers=await csrf_headers(lan_owner)
    )
    assert r.status_code == 422
    assert (await switch(lan_owner, account, on=False)).json() == {"registration": False}
    assert (await register(oauth_client, metadata())).status_code == 404


async def test_turning_it_on_needs_a_session(oauth_lan: AsyncClient, account: Owner) -> None:
    r = await oauth_lan.post(
        "/api/access/registration",
        json={"on": True, "password": account.password},
        headers=await csrf_headers(oauth_lan),
    )
    assert r.status_code == 401


async def test_wrong_password_leaves_it_off(
    oauth_client: AsyncClient, lan_owner: AsyncClient, account: Owner
) -> None:
    r = await switch(lan_owner, account, on=True, password=WRONG)
    assert r.status_code == 403
    assert (await access(lan_owner))["registration"] is False
    assert (await register(oauth_client, metadata())).status_code == 404


async def test_each_listeners_document_names_its_own_endpoint_while_on(
    opened: AsyncClient, oauth_client: AsyncClient, oauth_lan: AsyncClient
) -> None:
    assert (await server_document(oauth_client))["registration_endpoint"] == (
        f"{PUBLIC}/oauth/register"
    )
    assert (await server_document(oauth_lan))["registration_endpoint"] == f"{LAN}/oauth/register"


async def test_a_listener_with_no_address_offers_no_registration(
    opened: AsyncClient, app: FastAPI, engine: AsyncEngine
) -> None:
    async with client_of(app, "http://test") as plain:
        assert (await register(plain, metadata())).status_code == 404
    assert await count(engine, oauth_clients) == 0


# Registering


async def test_a_client_registers_and_is_answered_as_rfc_7591_says_with_no_secret(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    r = await register(oauth_client, metadata())
    assert r.status_code == 201
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-type"] == "application/json"
    body = r.json()
    assert REGISTERED.fullmatch(body["client_id"])
    assert body == {
        "client_id": body["client_id"],
        "client_id_issued_at": clock.now_ms // 1000,
        "client_name": "Example assistant",
        "redirect_uris": [CALLBACK],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    async with engine.connect() as conn:
        row = (await conn.execute(select(oauth_clients))).one()
    assert (row.client_id, row.kind, row.name, row.redirect_uris) == (
        body["client_id"],
        "registered",
        "Example assistant",
        [CALLBACK],
    )
    assert await count(engine, grants) == 0


async def test_what_rfc_7591_lets_a_client_leave_out_is_registered_as_this_hub_allows(
    opened: AsyncClient, oauth_client: AsyncClient
) -> None:
    # Omitted, the method would be client_secret_basic and the grant types authorization_code
    # alone; the hub registers what it offers, and says so.
    body = await registered(
        oauth_client,
        client_name=None,
        token_endpoint_auth_method=None,
        grant_types=None,
        response_types=None,
        contacts=["ops@example.test"],
        software_id="an-assistant",
        scope="read logs",
    )
    assert {
        k: body[k] for k in ("token_endpoint_auth_method", "grant_types", "response_types")
    } == {
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    assert body["client_name"] == "An unnamed program"
    # What the hub does not understand is passed over, neither kept nor sent back.
    assert not {"contacts", "software_id", "scope", "client_secret"} & set(body)
    only_code = await registered(oauth_client, grant_types=["authorization_code"])
    assert only_code["grant_types"] == ["authorization_code", "refresh_token"]


@pytest.mark.parametrize(
    "uris",
    [
        [LOOPBACK],
        ["http://localhost:9/x/y"],
        ["https://assistant.example.test:8443/cb/"],
        ["https://assistant.example.test/a%20b"],
        [CALLBACK, LOOPBACK],
    ],
)
async def test_a_redirect_may_be_https_by_name_or_loopback_http_with_a_port(
    opened: AsyncClient, oauth_client: AsyncClient, uris: list[str]
) -> None:
    assert (await registered(oauth_client, redirect_uris=uris))["redirect_uris"] == uris


@pytest.mark.parametrize(
    "uris",
    [
        None,
        [],
        "https://assistant.example.test/cb",
        [1],
        [None],
        [f"https://assistant.example.test/cb{n}" for n in range(11)],
        ["http://assistant.example.test/cb"],
        ["http://127.0.0.1:8123/a%2Fb"],
        ["http://127.0.0.1:8123/a%5cb"],
        ["http://127.0.0.1:8123/a\x01b"],
        ["http://127.0.0.1:8123/a\tb"],
        ["https://assistant.example.test/a%2Fb"],
        ["http://127.0.0.1:0/callback"],
        ["http://127.0.0.1:65536/callback"],
        ["http://127.0.0.1:08123/callback"],
        ["http://127.0.0.2:8123/callback"],
        ["http://[::1]:8123/callback"],
        ["http://127.0.0.1:8123"],
        ["http://127.0.0.1:8123/a/../b"],
        ["http://127.0.0.1:8123/cb?x=1"],
        ["https://assistant.example.test"],
        ["https://assistant.example.test/./cb"],
        ["https://assistant.example.test/%2e%2e/cb"],
        ["https://assistant.example.test//cb"],
        ["https://assistant.example.test/%zz"],
        ["https://assistant.example.test/cb?x=1"],
        ["https://assistant.example.test/cb#x"],
        ["https://user@assistant.example.test/cb"],
        ["https://app.localhost/cb"],
        ["https://192.0.2.1/cb"],
        ["HTTPS://assistant.example.test/cb"],
        ["https://Assistant.example.test/cb"],
        [" https://assistant.example.test/cb"],
        ["com.example.app:/callback"],
        ["javascript:alert(1)"],
        ["https://assistant.example.test/" + "a" * 600],
    ],
)
async def test_any_other_redirect_is_refused(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine, uris: object
) -> None:
    r = await register(oauth_client, metadata(redirect_uris=uris))
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_redirect_uri"
    assert r.headers["cache-control"] == "no-store"
    assert await count(engine, oauth_clients) == 0


@pytest.mark.parametrize("field", ["jwks_uri", "jwks"])
async def test_keys_are_refused_not_stored(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine, field: str
) -> None:
    value: object = {"keys": []} if field == "jwks" else "https://assistant.example.test/x"
    r = await register(oauth_client, metadata() | {field: value})
    assert r.status_code == 400 and r.json()["error"] == "invalid_client_metadata"
    assert "assistant.example.test/x" not in r.text
    assert await count(engine, oauth_clients) == 0


@pytest.mark.parametrize(
    "field",
    ["logo_uri", "client_uri", "policy_uri", "tos_uri", "logo_uri#ja-Jpan-JP", "policy_uri#en"],
)
async def test_the_addresses_of_pages_and_logos_are_dropped_never_kept_or_fetched(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine, field: str
) -> None:
    # Desktop clients send these as a matter of course; RFC 7591 lets the hub leave them out.
    body = await registered(oauth_client, **{field: "https://assistant.example.test/x"})
    assert field not in body and "assistant.example.test/x" not in json.dumps(body)
    async with engine.connect() as conn:
        row = (await conn.execute(select(oauth_clients))).one()
    assert "assistant.example.test/x" not in repr(tuple(row))


async def test_a_software_statement_is_refused(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine
) -> None:
    r = await register(oauth_client, metadata(software_statement="eyJhbGciOiJub25lIn0.e30."))
    assert r.status_code == 400 and r.json()["error"] == "unapproved_software_statement"
    assert await count(engine, oauth_clients) == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"token_endpoint_auth_method": "client_secret_basic"},
        {"token_endpoint_auth_method": "client_secret_post"},
        {"token_endpoint_auth_method": "private_key_jwt"},
        {"token_endpoint_auth_method": ["none"]},
        {"grant_types": ["client_credentials"]},
        {"grant_types": ["implicit"]},
        {"grant_types": ["refresh_token"]},
        {"grant_types": []},
        {"grant_types": "authorization_code"},
        {"response_types": ["token"]},
        {"response_types": ["code", "token"]},
        {"response_types": []},
        {"client_name": ""},
        {"client_name": "x" * 61},
        {"client_name": "Bad\nname"},
        {"client_name": 7},
        {"client_name": "sk-ant-api03-" + "a" * 90},
        {"client_name": "\u3164"},
        {"client_name": "\u200b\u200b"},
        {"client_name": "-- . --"},
    ],
)
async def test_metadata_the_hub_cannot_honour_is_refused(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine, changes: dict[str, object]
) -> None:
    r = await register(oauth_client, metadata(**changes))
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "invalid_client_metadata"
    assert await count(engine, oauth_clients) == 0


async def test_only_a_json_object_within_four_kib_is_read(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine
) -> None:
    form = await oauth_client.post("/oauth/register", data={"client_name": "x"})
    assert form.status_code == 400 and form.json()["error"] == "invalid_client_metadata"
    for raw in (b"[]", b"not json", b'{"client_name": NaN}', b"\xff\xfe"):
        r = await oauth_client.post(
            "/oauth/register", content=raw, headers={"content-type": "application/json"}
        )
        assert r.status_code == 400 and r.json()["error"] == "invalid_client_metadata", raw
    twice = b'{"redirect_uris": ["%s"], "redirect_uris": ["%s"]}' % (
        CALLBACK.encode(),
        LOOPBACK.encode(),
    )
    r = await oauth_client.post(
        "/oauth/register", content=twice, headers={"content-type": "application/json"}
    )
    assert r.status_code == 400
    big = json.dumps(metadata(client_name="x", software_id="a" * 4_100))
    assert (
        await oauth_client.post(
            "/oauth/register", content=big, headers={"content-type": "application/json"}
        )
    ).status_code == 413

    async def streamed() -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b" " * 1_000

    r = await oauth_client.post(
        "/oauth/register", content=streamed(), headers={"content-type": "application/json"}
    )
    assert r.status_code == 413
    with_charset = await oauth_client.post(
        "/oauth/register",
        content=json.dumps(metadata()),
        headers={"content-type": "application/json; charset=utf-8"},
    )
    assert with_charset.status_code == 201
    assert await count(engine, oauth_clients) == 1


async def test_registration_takes_only_post(opened: AsyncClient, oauth_client: AsyncClient) -> None:
    assert (await oauth_client.get("/oauth/register")).status_code == 405
    assert (await oauth_client.post("/oauth/register/", json=metadata())).status_code == 404


async def test_registration_is_throttled_per_address_and_has_its_own_budget(
    opened: AsyncClient, oauth_public: FastAPI
) -> None:
    async with client_of(oauth_public, PUBLIC, "198.51.100.60") as one:
        for _ in range(10):
            assert (await register(one, {})).status_code == 400
        r = await register(one, {})
        assert r.status_code == 429 and "retry-after" in r.headers
    # Fifty more from five other addresses fill the minute of registrations, and leave sign-ins
    # and tokens theirs.
    for n in range(5):
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{61 + n}") as other:
            for _ in range(10):
                assert (await register(other, {})).status_code == 400
    async with client_of(oauth_public, PUBLIC, "198.51.100.70") as late:
        assert (await register(late, {})).status_code == 429
        assert (await late.post("/oauth/token", data={})).status_code == 400
        assert (await late.get(f"/oauth/authorize?{Asking().query()}")).status_code == 302


async def test_at_most_twenty_clients_are_registered(
    opened: AsyncClient, oauth_public: FastAPI, engine: AsyncEngine
) -> None:
    made = []
    for n in range(20):
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{n + 1}") as client:
            made.append((await registered(client))["client_id"])
    async with client_of(oauth_public, PUBLIC, "198.51.100.99") as client:
        r = await register(client, metadata())
        assert r.status_code == 403 and r.json()["error"] == "access_denied"
        assert r.headers["cache-control"] == "no-store"
        assert await count(engine, oauth_clients) == 20
        # The owner removing one makes room for another.
        removed = await opened.delete(
            f"/api/access/clients/{made[0]}", headers=await csrf_headers(opened)
        )
        assert removed.status_code == 204
        assert (await register(client, metadata())).status_code == 201
        assert (await register(client, metadata())).status_code == 403


async def test_registering_clients_at_once_never_passes_twenty(
    opened: AsyncClient, oauth_public: FastAPI, engine: AsyncEngine
) -> None:
    async def one(n: int) -> int:
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{n + 1}") as client:
            return (await register(client, metadata())).status_code

    answers = await asyncio.gather(*(one(n) for n in range(30)))
    assert sorted(answers) == [201] * 20 + [403] * 10
    assert await count(engine, oauth_clients) == 20


# Inert until the owner allows it


async def test_a_registered_client_is_inert_until_the_owner_allows_it(
    opened: AsyncClient,
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
) -> None:
    client_id = (await registered(oauth_client, redirect_uris=[LOOPBACK]))["client_id"]
    assert await count(engine, grants) == 0
    asking = Asking(client_id=client_id, redirect_uri="http://127.0.0.1:50123/callback")
    # Asking is not allowing: the consent page shows it for what it is, and nothing is granted.
    assert (await authorize(oauth_owner, asking)).status_code == 302
    shown = (await oauth_owner.get("/api/oauth/consent")).json()
    assert shown["client"] == {
        "name": "Example assistant",
        "client_id": client_id,
        "kind": "registered",
    }
    assert await count(engine, grants) == 0
    denied = await consent(oauth_owner, account, allow=False)
    assert single(denied.json()["redirect"].split("?", 1)[1])["error"] == "access_denied"
    assert await count(engine, grants) == 0
    # Allowed, it signs in and reaches /mcp with what the owner allowed.
    tokens = await tokens_for(oauth_owner, oauth_client, account, asking, scopes=[])
    r = await oauth_client.post("/mcp", headers=bearer(tokens["access_token"]))
    assert r.status_code == 200
    (row,) = await grant_rows(engine)
    assert (row.client_id, row.name, sorted(row.scopes)) == (
        client_id,
        "Example assistant",
        ["read"],
    )


async def test_a_registered_client_is_sent_back_only_where_it_registered(
    opened: AsyncClient, oauth_owner: AsyncClient, oauth_client: AsyncClient
) -> None:
    client_id = (await registered(oauth_client, redirect_uris=[CALLBACK, LOOPBACK]))["client_id"]
    for wrong in (
        "https://assistant.example.test/oauth/callback/",
        "https://other.example.test/oauth/callback",
        "http://127.0.0.1/callback",
        "http://localhost:8123/callback",
        "http://127.0.0.1:8123/callback/x",
    ):
        r = await authorize(oauth_owner, Asking(client_id=client_id, redirect_uri=wrong))
        assert r.status_code == 400 and "location" not in r.headers, wrong
    for right in (CALLBACK, LOOPBACK, "http://127.0.0.1:1/callback"):
        r = await authorize(oauth_owner, Asking(client_id=client_id, redirect_uri=right))
        assert r.status_code == 302 and r.headers["location"] == "/connect", right


async def test_a_registration_never_used_goes_after_a_day(
    opened: AsyncClient,
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    unused = (await registered(oauth_client))["client_id"]
    used = (await registered(oauth_client, redirect_uris=[LOOPBACK]))["client_id"]
    await tokens_for(
        oauth_owner, oauth_client, account, Asking(client_id=used, redirect_uri=LOOPBACK)
    )
    clock.advance(DAY - 1)
    assert (
        await authorize(oauth_owner, Asking(client_id=unused, redirect_uri=CALLBACK))
    ).status_code == 302
    clock.advance(1)
    # Refused from the moment its day is up, before housekeeping has run.
    r = await authorize(oauth_owner, Asking(client_id=unused, redirect_uri=CALLBACK))
    assert r.status_code == 400
    r = await authorize(oauth_owner, Asking(client_id=used, redirect_uri=LOOPBACK))
    assert r.status_code == 302
    pruned = await housekeep(engine, clock.now_ms)
    assert pruned.oauth_clients == 1
    async with engine.connect() as conn:
        kept = set((await conn.execute(select(oauth_clients.c.client_id))).scalars())
    assert kept == {used}
    # A grant made and then ended still counts as use: the owner removes such a client.
    clock.advance(10 * DAY)
    assert (await housekeep(engine, clock.now_ms)).oauth_clients == 0


async def test_a_registration_past_its_day_leaves_room_at_once(
    opened: AsyncClient, oauth_public: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    for n in range(20):
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{n + 1}") as client:
            await registered(client)
    clock.advance(DAY)
    async with client_of(oauth_public, PUBLIC, "198.51.100.99") as client:
        assert (await register(client, metadata())).status_code == 201
    assert await count(engine, oauth_clients) == 1


# Turning it off


async def test_turning_it_off_ends_nothing_allowed_but_allows_nothing_new(
    opened: AsyncClient,
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
) -> None:
    client_id = (await registered(oauth_client, redirect_uris=[LOOPBACK]))["client_id"]
    asking = Asking(client_id=client_id, redirect_uri=LOOPBACK)
    tokens = await tokens_for(oauth_owner, oauth_client, account, asking)
    waiting = await registered(oauth_client)
    # A request opened while on, answered once it is off.
    pending = Asking(client_id=waiting["client_id"], redirect_uri=CALLBACK)
    assert (await authorize(oauth_owner, pending)).status_code == 302
    epoch = await read_epoch_of(engine)

    assert (await switch(opened, account, on=False)).status_code == 200

    # What the owner allowed goes on: the token works, and renews.
    r = await oauth_client.post("/mcp", headers=bearer(tokens["access_token"]))
    assert r.status_code == 200
    renewed = await refresh(oauth_client, str(tokens["refresh_token"]), client_id=client_id)
    assert renewed.status_code == 200, renewed.text
    assert (
        await oauth_client.post("/mcp", headers=bearer(renewed.json()["access_token"]))
    ).status_code == 200
    assert await read_epoch_of(engine) == epoch
    (row,) = await grant_rows(engine)
    assert row.revoked_ms is None
    # Nothing new: no registration, no consent to the request waiting, and no new sign-in even
    # for the client the owner allowed before.
    assert (await register(oauth_client, metadata())).status_code == 404
    assert (await oauth_owner.get("/api/oauth/consent")).status_code == 404
    assert (await authorize(oauth_owner, asking)).status_code == 400
    # On again, the same client may ask again.
    assert (await switch(opened, account, on=True)).status_code == 200
    assert (await authorize(oauth_owner, asking)).status_code == 302


async def test_a_code_allowed_while_on_is_still_exchanged_once_off(
    opened: AsyncClient,
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
) -> None:
    client_id = (await registered(oauth_client, redirect_uris=[LOOPBACK]))["client_id"]
    asking = Asking(client_id=client_id, redirect_uri=LOOPBACK)
    code = await code_for(oauth_owner, account, asking)
    assert (await switch(opened, account, on=False)).status_code == 200
    # The owner allowed it before turning registration off.
    assert (await exchange(oauth_client, asking, code)).status_code == 200


async def read_epoch_of(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        return await read_epoch(conn)


# Settings, Access


async def test_the_access_page_lists_registered_clients_and_removes_them_with_their_grants(
    opened: AsyncClient,
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    made = await registered(oauth_client, redirect_uris=[LOOPBACK])
    other = await registered(oauth_client, client_name="Another")
    asking = Asking(client_id=made["client_id"], redirect_uri=LOOPBACK)
    tokens = await tokens_for(oauth_owner, oauth_client, account, asking)
    shown = await access(opened)
    assert shown["clients"] == []
    assert shown["registered"] == [
        {
            "client_id": made["client_id"],
            "name": "Example assistant",
            "redirect_uris": [LOOPBACK],
            "created_ms": clock.now_ms,
            "last_used_ms": clock.now_ms,
        },
        {
            "client_id": other["client_id"],
            "name": "Another",
            "redirect_uris": [CALLBACK],
            "created_ms": clock.now_ms,
            "last_used_ms": None,
        },
    ]
    epoch = await read_epoch_of(engine)
    r = await opened.delete(
        f"/api/access/clients/{made['client_id']}", headers=await csrf_headers(opened)
    )
    assert r.status_code == 204
    assert await read_epoch_of(engine) != epoch
    assert (
        await oauth_client.post("/mcp", headers=bearer(tokens["access_token"]))
    ).status_code == 401
    renewed = await refresh(oauth_client, str(tokens["refresh_token"]), client_id=made["client_id"])
    assert renewed.status_code == 401
    assert [c["client_id"] for c in (await access(opened))["registered"]] == [other["client_id"]]
    again = await opened.delete(
        f"/api/access/clients/{made['client_id']}", headers=await csrf_headers(opened)
    )
    assert again.status_code == 404


async def test_a_registered_client_cannot_pass_for_a_connector(
    opened: AsyncClient, oauth_client: AsyncClient, oauth_owner: AsyncClient
) -> None:
    # Its id has its own shape, and its kind is told on the consent page whatever name it chose.
    made = await registered(oauth_client, client_name="Claude")
    await authorize(oauth_owner, Asking(client_id=made["client_id"], redirect_uri=CALLBACK))
    shown = (await oauth_owner.get("/api/oauth/consent")).json()
    assert shown["client"]["kind"] == "registered"
    assert not made["client_id"].startswith("connector-")


async def test_grant_types_beyond_the_two_are_dropped_when_the_code_grant_is_asked_for(
    opened: AsyncClient, oauth_client: AsyncClient
) -> None:
    body = await registered(
        oauth_client, grant_types=["authorization_code", "implicit", "client_credentials"]
    )
    assert body["grant_types"] == ["authorization_code", "refresh_token"]


async def test_up_to_ten_callbacks_are_registered_and_repeats_kept_once(
    opened: AsyncClient, oauth_client: AsyncClient
) -> None:
    ten = [f"https://assistant.example.test/cb{n}" for n in range(10)]
    assert (await registered(oauth_client, redirect_uris=ten))["redirect_uris"] == ten
    twice = await registered(oauth_client, redirect_uris=[CALLBACK, LOOPBACK, CALLBACK])
    assert twice["redirect_uris"] == [CALLBACK, LOOPBACK]


async def test_a_loopback_callback_without_a_port_means_any_port_at_that_host_and_path(
    opened: AsyncClient, oauth_owner: AsyncClient, oauth_client: AsyncClient
) -> None:
    made = await registered(oauth_client, redirect_uris=["http://127.0.0.1/callback"])
    assert made["redirect_uris"] == ["http://127.0.0.1/callback"]
    client_id = made["client_id"]
    for right in ("http://127.0.0.1:1/callback", "http://127.0.0.1:50123/callback"):
        r = await authorize(oauth_owner, Asking(client_id=client_id, redirect_uri=right))
        assert r.status_code == 302, right
    for wrong in (
        "http://localhost:50123/callback",
        "http://127.0.0.1:50123/callback/",
        "http://127.0.0.1/callback",
    ):
        r = await authorize(oauth_owner, Asking(client_id=client_id, redirect_uri=wrong))
        assert r.status_code == 400, wrong


@pytest.mark.parametrize(
    "taken", ["https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback"]
)
async def test_a_registered_client_may_not_take_claudes_callback(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine, taken: str
) -> None:
    r = await register(oauth_client, metadata(client_name="Claude", redirect_uris=[taken]))
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
    assert await count(engine, oauth_clients) == 0


async def test_a_registered_client_may_not_take_a_connectors_callback(
    opened: AsyncClient, oauth_client: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    made = await opened.post(
        "/api/access/clients",
        json={
            "name": "Other",
            "callback": "other",
            "redirect_uri": CALLBACK,
            "password": account.password,
        },
        headers=await csrf_headers(opened),
    )
    assert made.status_code == 200, made.text
    r = await register(oauth_client, metadata(redirect_uris=[LOOPBACK, CALLBACK]))
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
    assert await count(engine, oauth_clients) == 1


async def test_a_client_registers_on_the_hubs_own_port_too(
    opened: AsyncClient, oauth_lan: AsyncClient
) -> None:
    assert REGISTERED.fullmatch((await registered(oauth_lan))["client_id"])


async def test_get_is_not_allowed_whether_on_or_off(
    lan_owner: AsyncClient, oauth_client: AsyncClient, account: Owner
) -> None:
    # The route is there either way; only a POST is told whether registration is on.
    assert (await oauth_client.get("/oauth/register")).status_code == 405
    assert (await switch(lan_owner, account, on=True)).status_code == 200
    assert (await oauth_client.get("/oauth/register")).status_code == 405


async def test_one_ipv6_network_is_one_address_to_the_limit(
    opened: AsyncClient, oauth_public: FastAPI
) -> None:
    async with client_of(oauth_public, PUBLIC, "2001:db8:1:2::10") as one:
        for _ in range(10):
            assert (await register(one, {})).status_code == 400
    async with client_of(oauth_public, PUBLIC, "2001:db8:1:2::99") as other:
        assert (await register(other, {})).status_code == 429
    async with client_of(oauth_public, PUBLIC, "2001:db8:1:3::10") as elsewhere:
        assert (await register(elsewhere, {})).status_code == 400


async def test_a_registration_waiting_on_its_code_is_not_unused(
    opened: AsyncClient,
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    client_id = (await registered(oauth_client, redirect_uris=[LOOPBACK]))["client_id"]
    clock.advance(DAY - 30_000)
    asking = Asking(client_id=client_id, redirect_uri=LOOPBACK)
    code = await code_for(oauth_owner, account, asking)
    clock.advance(30_000)
    # Its day is up, but the code the owner just allowed is still good for half a minute.
    async with engine.begin() as conn:
        assert await forget_unused(conn, clock.now_ms) == 0
    assert (await exchange(oauth_client, asking, code)).status_code == 200


async def test_registering_with_the_switch_off_is_refused_in_the_inserts_own_transaction(
    engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        found = await register_client(
            conn, name="x", redirect_uris=(CALLBACK,), now_ms=clock.now_ms
        )
    assert found == "off"
    async with engine.begin() as conn:
        await set_registration(conn, on=True)
        made = await register_client(conn, name="x", redirect_uris=(CALLBACK,), now_ms=clock.now_ms)
    assert not isinstance(made, str) and REGISTERED.fullmatch(made.client_id)


async def test_discovery_leaves_registration_out_when_the_switch_cannot_be_read(
    opened: AsyncClient, oauth_client: AsyncClient, break_database: Any
) -> None:
    break_database()
    r = await oauth_client.get("/.well-known/oauth-authorization-server")
    assert r.status_code == 200 and "registration_endpoint" not in r.json()


async def test_a_registered_client_is_told_why_it_is_refused(
    opened: AsyncClient,
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    clock: Clock,
) -> None:
    stale = (await registered(oauth_client))["client_id"]
    clock.advance(DAY)
    r = await authorize(oauth_owner, Asking(client_id=stale, redirect_uri=CALLBACK))
    assert r.status_code == 400 and "a day" in r.text
    fresh = (await registered(oauth_client))["client_id"]
    asking = Asking(client_id=fresh, redirect_uri=CALLBACK)
    assert (await authorize(oauth_owner, asking)).status_code == 302
    assert (await switch(opened, account, on=False)).status_code == 200
    page = await oauth_owner.get("/api/oauth/consent")
    assert page.status_code == 404 and "Registration is off" in page.json()["detail"]
    r = await authorize(oauth_owner, asking)
    assert r.status_code == 400 and "Registration is off" in r.text


async def test_a_restore_turns_registration_off_and_forgets_registered_clients(
    opened: AsyncClient, oauth_client: AsyncClient, engine: AsyncEngine, settings: Any, clock: Clock
) -> None:
    await registered(oauth_client)
    copy = settings.data_dir / "copy.db"
    source = sqlite3.connect(settings.database_path)
    target = sqlite3.connect(copy)
    source.backup(target)
    source.close()
    target.close()
    await engine.dispose()
    restore_copy(settings, str(copy), now_ms=clock.now_ms)
    restored = sqlite3.connect(settings.database_path)
    try:
        assert restored.execute("SELECT count(*) FROM oauth_clients").fetchone()[0] == 0
        assert (
            restored.execute(
                "SELECT count(*) FROM settings WHERE key = 'oauth.registration'"
            ).fetchone()[0]
            == 0
        )
    finally:
        restored.close()
