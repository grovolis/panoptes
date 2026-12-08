"""The clients the hub knows for OAuth: those it ships knowing by the address of their metadata
document, and connector clients the owner makes; every other client is refused first, and none is
looked up by fetching anything."""

import asyncio
import json
import re
import socket
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.auth.grants import new_access_token, new_code
from panoptes.auth.sessions import token_hash
from panoptes.config import Settings
from panoptes.db.schema import grant_tokens, grants, oauth_clients, oauth_codes
from panoptes.oauth.clients import (
    CLAUDE_CALLBACKS,
    KNOWN_DOCUMENT_CLIENTS,
    Client,
    Refused,
    admit_client,
    connector_callback,
    resolve_client,
)
from panoptes.store.grants import grant_for_bearer, grant_name, read_epoch
from panoptes.store.oauth_clients import create_connector

CLAUDE_CODE = "https://claude.ai/oauth/claude-code-client-metadata"
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
# Where Anthropic says the callback may move to, asking servers that list callbacks to add both.
CLAUDE_COM_CALLBACK = "https://claude.com/api/mcp/auth_callback"
CODEX = "https://chatgpt.com/oauth/codex/client.json"
PAN = "https://grovolis.github.io/panoptes/clients/pan.json"
IOS = "https://grovolis.github.io/panoptes/clients/ios.json"
# The app's private-use scheme (RFC 8252, 7.1): the reverse of a domain its publisher holds.
IOS_CALLBACK = "io.github.grovolis.panoptes:/oauth"
DAY = 86_400_000
NAME_RULE = "A connector's name is 1 to 60 characters, and holds no token or password."
CALLBACK_RULE = (
    "A callback is an https:// address with a host name and a path, and no query, as the client "
    "documents it."
)
ROOT = Path(__file__).resolve().parents[3]
OTHER_CALLBACK = "https://assistant.example.test/oauth/callback"
WRONG = "a wrong password, long enough"


@pytest.fixture
async def hub(mcp_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=mcp_app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def owner_hub(hub: AsyncClient, account: Owner) -> AsyncClient:
    assert (await sign_in(hub, account)).status_code == 200
    return hub


async def post(client: AsyncClient, path: str, body: object) -> Response:
    return await client.post(path, json=body, headers=await csrf_headers(client))


async def delete(client: AsyncClient, path: str) -> Response:
    return await client.delete(path, headers=await csrf_headers(client))


def new_connector(**values: object) -> dict[str, object]:
    return {"name": "Claude", "callback": "claude", "password": None} | values


async def make(client: AsyncClient, owner: Owner, **values: object) -> dict[str, Any]:
    r = await post(client, "/api/access/clients", new_connector(password=owner.password, **values))
    assert r.status_code == 200, r.text
    made: dict[str, Any] = r.json()["client"]
    return made


async def resolved(engine: AsyncEngine, client_id: str) -> Client | None:
    async with engine.connect() as conn:
        return await resolve_client(conn, client_id)


async def oauth_grant(conn: AsyncConnection, client_id: str, now_ms: int) -> tuple[int, str]:
    """A grant made through a client, as the consent will make one, with an access token."""
    grant_id = (
        await conn.execute(
            grants.insert()
            .values(
                kind="oauth",
                client_id=client_id,
                name="Claude",
                scopes=["read"],
                privacy="standard",
                audience="public",
                created_ms=now_ms,
                expires_ms=now_ms + 365 * DAY,
                idle_expires_ms=now_ms + 90 * DAY,
            )
            .returning(grants.c.id)
        )
    ).scalar_one()
    token = new_access_token()
    await conn.execute(
        grant_tokens.insert().values(
            hash=token_hash(token), grant_id=grant_id, type="access", expires_ms=now_ms + DAY
        )
    )
    return grant_id, token


async def outstanding_code(conn: AsyncConnection, client_id: str, now_ms: int) -> None:
    await conn.execute(
        oauth_codes.insert().values(
            hash=token_hash(new_code()),
            client_id=client_id,
            redirect_uri=CLAUDE_CALLBACK,
            challenge="c" * 43,
            resource="https://panoptes.example.test/mcp",
            listener="public",
            scopes=["read"],
            privacy="standard",
            created_ms=now_ms,
            expires_ms=now_ms + 60_000,
        )
    )


async def codes_of(engine: AsyncEngine, client_id: str) -> int:
    async with engine.connect() as conn:
        found = await conn.execute(select(func.count()).where(oauth_codes.c.client_id == client_id))
        return int(found.scalar_one())


# Known by the address of their document.


def test_the_hub_knows_claude_code_codex_pan_and_the_ios_app_by_their_documents() -> None:
    assert set(KNOWN_DOCUMENT_CLIENTS) == {CLAUDE_CODE, CODEX, PAN, IOS}
    for client_id, client in KNOWN_DOCUMENT_CLIENTS.items():
        assert client.client_id == client_id
        assert client.kind == "document"
        # Shown on the consent page and in an issue's history as a grant's name.
        assert grant_name(client.name) == client.name
    assert [KNOWN_DOCUMENT_CLIENTS[c].name for c in (CLAUDE_CODE, CODEX, PAN, IOS)] == [
        "Claude Code",
        "Codex",
        "pan",
        "Panoptes for iOS",
    ]


async def test_the_ios_app_is_sent_back_only_to_its_own_scheme(engine: AsyncEngine) -> None:
    client = await resolved(engine, IOS)
    assert client is not None
    assert client.accepts(IOS_CALLBACK)
    for redirect in (
        "io.github.grovolis.panoptes://oauth",
        "io.github.grovolis.panoptes:/oauth/",
        "io.github.grovolis.panoptes:/oauth?x=1",
        "io.github.grovolis.panoptes:/oauth#x",
        "io.github.grovolis.panoptes:/OAuth",
        "IO.GITHUB.GROVOLIS.PANOPTES:/oauth",
        "io.github.grovolis.panoptes.evil:/oauth",
        "io.github.grovolis:/oauth",
        "panoptes:/oauth",
        f"{IOS_CALLBACK} ",
        f"{IOS_CALLBACK}\n",
        "http://127.0.0.1:3118/callback",
        "http://localhost:3118/callback",
        CLAUDE_CALLBACK,
        "",
    ):
        assert not client.accepts(redirect), redirect
    # No other known client is sent to the app's scheme.
    for other in (CLAUDE_CODE, CODEX, PAN):
        known = await resolved(engine, other)
        assert known is not None
        assert not known.accepts(IOS_CALLBACK)


def test_the_ios_apps_published_document_is_the_one_the_hub_knows() -> None:
    document = json.loads((ROOT / "docs" / "clients" / "ios.json").read_text())
    known = KNOWN_DOCUMENT_CLIENTS[IOS]
    assert document["client_id"] == IOS
    assert document["client_name"] == known.name
    assert document["redirect_uris"] == [IOS_CALLBACK] == list(known.redirect_uris)
    assert document["token_endpoint_auth_method"] == "none"  # noqa: S105  (a method's name)
    assert document["grant_types"] == ["authorization_code", "refresh_token"]
    assert document["response_types"] == ["code"]
    assert document["scope"] == "read logs act owner"


@pytest.mark.parametrize(
    ("client_id", "hosts"),
    [
        (CLAUDE_CODE, ("localhost", "127.0.0.1")),
        (CODEX, ("127.0.0.1", "localhost")),
        (PAN, ("127.0.0.1",)),
    ],
)
async def test_a_known_client_is_sent_back_only_to_its_loopback_callback_on_any_port(
    engine: AsyncEngine, client_id: str, hosts: tuple[str, ...]
) -> None:
    client = await resolved(engine, client_id)
    assert client is not None
    for host in hosts:
        for port in (1, 3118, 53280, 65535):
            assert client.accepts(f"http://{host}:{port}/callback"), (host, port)
    refused = [
        f"https://{hosts[0]}:3118/callback",
        "http://127.0.0.2:3118/callback",
        "http://[::1]:3118/callback",
        "http://evil.example.test:3118/callback",
        "http://localhost.example.test:3118/callback",
        f"http://{hosts[0]}/callback",
        f"http://{hosts[0]}:0/callback",
        f"http://{hosts[0]}:65536/callback",
        f"http://{hosts[0]}:03118/callback",
        f"http://{hosts[0]}:3118/callback/",
        f"http://{hosts[0]}:3118/callback/x",
        f"http://{hosts[0]}:3118/Callback",
        f"http://{hosts[0]}:3118/cb",
        f"http://{hosts[0]}:3118",
        f"http://{hosts[0]}:3118/callback?x=1",
        f"http://{hosts[0]}:3118/callback#x",
        "http://LOCALHOST:3118/callback",
        f"http://user@{hosts[0]}:3118/callback",
        f"http://{hosts[0]}:3118@evil.example.test/callback",
        f"http://{hosts[0]}:3118/callback ",
        f" http://{hosts[0]}:3118/callback",
        f"http://{hosts[0]}:3118/callback\n",
        f"http://{hosts[0]}:3118/./callback",
        f"http://{hosts[0]}:3118/%63allback",
        CLAUDE_CALLBACK,
        "",
    ]
    if "localhost" not in hosts:
        refused.append("http://localhost:3118/callback")
    for redirect in refused:
        assert not client.accepts(redirect), redirect


@pytest.mark.parametrize(
    "client_id",
    [
        f"{CLAUDE_CODE}/",
        CLAUDE_CODE.upper(),
        CLAUDE_CODE.replace("https://", "http://"),
        f"{CLAUDE_CODE}?x=1",
        f"{CLAUDE_CODE}#x",
        f" {CLAUDE_CODE}",
        "https://chatgpt.com/oauth/codex/abc123/client.json",
        "https://grovolis.github.io/panoptes/clients/pan.json.evil.example.test",
        "https://grovolis.github.io/panoptes/clients/ios.json/",
        "https://evil.example.test/client.json",
        "connector-" + "0" * 32,
        "connector-" + "A" * 32,
        "Claude",
        "",
        "x" * 10_000,
        "connector-\x00",
    ],
)
async def test_any_other_client_is_unknown(engine: AsyncEngine, client_id: str) -> None:
    assert await resolved(engine, client_id) is None
    async with engine.connect() as conn:
        assert (
            await admit_client(conn, client_id, CLAUDE_CALLBACK, now_ms=0) is Refused.UNKNOWN_CLIENT
        )
        # Unknown before the redirect is looked at, so a wrong one says nothing more.
        assert await admit_client(conn, client_id, "nonsense", now_ms=0) is Refused.UNKNOWN_CLIENT
        assert await admit_client(conn, client_id, None, now_ms=0) is Refused.UNKNOWN_CLIENT


async def test_a_known_client_is_admitted_only_with_a_redirect_it_may_use(
    engine: AsyncEngine,
) -> None:
    async with engine.connect() as conn:
        assert await admit_client(conn, None, "http://127.0.0.1:3118/callback", now_ms=0) is (
            Refused.UNKNOWN_CLIENT
        )
        admitted = await admit_client(conn, CLAUDE_CODE, "http://localhost:3118/callback", now_ms=0)
        assert isinstance(admitted, Client)
        assert admitted.name == "Claude Code"
        assert await admit_client(conn, CLAUDE_CODE, None, now_ms=0) is Refused.BAD_REDIRECT
        assert (
            await admit_client(conn, CLAUDE_CODE, CLAUDE_CALLBACK, now_ms=0) is Refused.BAD_REDIRECT
        )
        assert await admit_client(conn, CLAUDE_CODE, "h" * 10_000, now_ms=0) is Refused.BAD_REDIRECT


class Dialled(AssertionError):
    pass


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every way out of the process that resolving a client might take, each refusing and
    noting that it was tried."""
    tried: list[str] = []

    def refuse(name: str) -> Any:
        def refused(*args: object, **kwargs: object) -> Any:
            tried.append(name)
            raise Dialled(name)

        return refused

    async def refuse_async(*args: object, **kwargs: object) -> Any:
        tried.append("loop")
        raise Dialled("loop")

    monkeypatch.setattr(socket, "create_connection", refuse("create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", refuse("getaddrinfo"))
    monkeypatch.setattr(socket.socket, "connect", refuse("connect"))
    # Every loop the tests run on is a BaseEventLoop, which both come from.
    monkeypatch.setattr(asyncio.BaseEventLoop, "create_connection", refuse_async)
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", refuse_async)
    yield tried


async def test_resolving_a_client_fetches_nothing(
    engine: AsyncEngine, clock: Clock, no_network: list[str]
) -> None:
    async with engine.begin() as conn:
        made = await create_connector(
            conn, name="Claude", redirect_uris=CLAUDE_CALLBACKS, now_ms=clock.now_ms
        )
    # The patched ways out do refuse, so a resolution that used one would fail here.
    with pytest.raises(Dialled):
        await asyncio.get_running_loop().getaddrinfo("hub.example.test", 443)
    with pytest.raises(Dialled):
        socket.create_connection(("hub.example.test", 443))
    no_network.clear()
    for client_id in (
        CLAUDE_CODE,
        CODEX,
        PAN,
        IOS,
        made.client_id,
        "https://evil.example.test/client.json",
        "https://claude.ai/oauth/another-client-metadata",
    ):
        async with engine.connect() as conn:
            await resolve_client(conn, client_id)
            await admit_client(conn, client_id, "http://127.0.0.1:3118/callback", now_ms=0)
    assert no_network == []


# Connector clients, which the owner makes.


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        (OTHER_CALLBACK, OTHER_CALLBACK),
        ("  https://Assistant.Example.Test/oauth/callback ", OTHER_CALLBACK),
        ("https://assistant.example.test:8443/cb", "https://assistant.example.test:8443/cb"),
        ("https://assistant.example.test/", "https://assistant.example.test/"),
        (CLAUDE_CALLBACK, CLAUDE_CALLBACK),
        ("https://assistant.example.test/oauth/", "https://assistant.example.test/oauth/"),
        ("https://assistant.example.test/a%20b/cb", "https://assistant.example.test/a%20b/cb"),
        ("https://assistant.example.test/v1.0/cb", "https://assistant.example.test/v1.0/cb"),
    ],
)
def test_an_owner_entered_callback_is_kept_as_its_client_will_send_it(
    given: str, kept: str
) -> None:
    assert connector_callback(given) == kept


@pytest.mark.parametrize(
    "given",
    [
        "http://assistant.example.test/callback",
        "https://assistant.example.test",
        "https://assistant.example.test/callback?client=1",
        "https://assistant.example.test/callback?",
        "https://assistant.example.test/callback#x",
        "https://user@assistant.example.test/callback",
        "https://user:pass@assistant.example.test/callback",
        "https://localhost/callback",
        "https://127.0.0.1/callback",
        "https://192.0.2.10/callback",
        "https://[2001:db8::1]/callback",
        "https://assistant/callback",
        "https:///callback",
        "https://assistant.example.test/call back",
        "https://assistant.example.test/call\nback",
        "https://assistant.example.test/é",
        "https://assistant.example.test:0/callback",
        "https://assistant.example.test:99999/callback",
        "https://assistant.example.test:/callback",
        "https://assistant..example.test/callback",
        "https://-assistant.example.test/callback",
        "https://assistant.example.test\\@evil.example.test/callback",
        f"https://assistant.example.test/{'pno_' + 'a' * 43}",
        "https://assistant.example.test/" + "a" * 600,
        "https://assistant.example.test/oauth/../callback",
        "https://assistant.example.test/oauth/./callback",
        "https://assistant.example.test/..",
        "https://assistant.example.test/.",
        "https://assistant.example.test//callback",
        "https://assistant.example.test/oauth//callback",
        "https://assistant.example.test/%2e%2e/callback",
        "https://assistant.example.test/call%zzback",
        "https://assistant.example.test/callback%",
        "https://assistant.example.test/callback%4",
        "https://assistant.localhost/callback",
        "https://a.b.LOCALHOST/callback",
        "https://assistant.example.0/callback",
        "https://assistant.example.test./callback",
        "https://" + "0." * 250 + "/callback",
        "https://" + "0." * 250 + "0/callback",
        "javascript:alert(1)",
        "",
    ],
)
def test_an_owner_entered_callback_must_be_an_https_address_by_name(given: str) -> None:
    assert connector_callback(given) is None


async def test_a_connector_client_is_sent_back_only_to_its_callbacks(
    engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        made = await create_connector(
            conn, name="Claude", redirect_uris=CLAUDE_CALLBACKS, now_ms=clock.now_ms
        )
    assert re.fullmatch(r"connector-[0-9a-f]{32}", made.client_id)
    client = await resolved(engine, made.client_id)
    assert client is not None
    assert (client.kind, client.name) == ("connector", "Claude")
    assert CLAUDE_CALLBACKS == (CLAUDE_CALLBACK, CLAUDE_COM_CALLBACK)
    assert client.accepts(CLAUDE_CALLBACK)
    assert client.accepts(CLAUDE_COM_CALLBACK)
    for redirect in (
        "https://claude.ai:443/api/mcp/auth_callback",
        "https://claude.ai/api/mcp/auth_callback/",
        "https://claude.ai/api/mcp/auth_callback?x=1",
        "https://claude.com/api/mcp/auth_callback/",
        "https://www.claude.com/api/mcp/auth_callback",
        "https://CLAUDE.AI/api/mcp/auth_callback",
        "http://claude.ai/api/mcp/auth_callback",
        "http://127.0.0.1:3118/callback",
    ):
        assert not client.accepts(redirect), redirect


async def test_the_owner_makes_a_connector_client_for_claude_and_sees_its_id(
    owner_hub: AsyncClient, account: Owner, clock: Clock, engine: AsyncEngine
) -> None:
    r = await post(owner_hub, "/api/access/clients", new_connector(password=account.password))
    assert r.status_code == 200, r.text
    # A public client: an id to paste, and nothing secret to show.
    assert set(r.json()) == {"client"}
    made = r.json()["client"]
    assert made == {
        "client_id": made["client_id"],
        "name": "Claude",
        "redirect_uris": [CLAUDE_CALLBACK, CLAUDE_COM_CALLBACK],
        "created_ms": clock.now_ms,
        "last_used_ms": None,
    }
    assert re.fullmatch(r"connector-[0-9a-f]{32}", made["client_id"])
    assert (await owner_hub.get("/api/access")).json()["clients"] == [made]
    other = await make(
        owner_hub, account, name="Another", callback="other", redirect_uri=OTHER_CALLBACK
    )
    assert other["redirect_uris"] == [OTHER_CALLBACK]
    assert other["client_id"] != made["client_id"]
    assert [c["name"] for c in (await owner_hub.get("/api/access")).json()["clients"]] == [
        "Claude",
        "Another",
    ]
    client = await resolved(engine, other["client_id"])
    assert client is not None and client.accepts(OTHER_CALLBACK)
    assert not client.accepts(CLAUDE_CALLBACK)


async def test_making_a_connector_client_needs_a_session_and_the_password(
    hub: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    assert (await hub.get("/api/access")).status_code == 401
    r = await post(hub, "/api/access/clients", new_connector(password=account.password))
    assert r.status_code == 401
    assert (await sign_in(hub, account)).status_code == 200
    r = await post(hub, "/api/access/clients", new_connector())
    assert r.status_code == 422
    r = await post(hub, "/api/access/clients", new_connector(password=WRONG))
    assert r.status_code == 403
    async with engine.connect() as conn:
        assert (await conn.execute(select(func.count()).select_from(oauth_clients))).scalar() == 0


@pytest.mark.parametrize(
    ("values", "detail"),
    [
        ({"name": ""}, NAME_RULE),
        ({"name": "x" * 61}, NAME_RULE),
        ({"name": f"pno_{'a' * 43}"}, NAME_RULE),
        ({"callback": "other"}, CALLBACK_RULE),
        ({"callback": "other", "redirect_uri": "http://assistant.example.test/cb"}, CALLBACK_RULE),
        ({"callback": "other", "redirect_uri": "https://127.0.0.1/cb"}, CALLBACK_RULE),
        ({"callback": "claude", "redirect_uri": OTHER_CALLBACK}, CALLBACK_RULE),
    ],
)
async def test_a_refused_name_or_callback_is_said_before_the_password_is_checked(
    owner_hub: AsyncClient, values: dict[str, object], detail: str
) -> None:
    r = await post(owner_hub, "/api/access/clients", new_connector(password=WRONG, **values))
    assert r.status_code == 422
    assert r.json() == {"detail": detail}


async def test_an_unknown_callback_kind_is_refused(owner_hub: AsyncClient, account: Owner) -> None:
    r = await post(
        owner_hub, "/api/access/clients", new_connector(password=account.password, callback="x")
    )
    assert r.status_code == 422


async def test_removing_a_connector_client_ends_its_grants_and_codes_and_no_other(
    owner_hub: AsyncClient, account: Owner, clock: Clock, engine: AsyncEngine, settings: Settings
) -> None:
    gone = await make(owner_hub, account)
    kept = await make(owner_hub, account, name="Kept")
    async with engine.begin() as conn:
        gone_grant, gone_token = await oauth_grant(conn, gone["client_id"], clock.now_ms)
        _kept_grant, kept_token = await oauth_grant(conn, kept["client_id"], clock.now_ms)
        _doc_grant, doc_token = await oauth_grant(conn, CLAUDE_CODE, clock.now_ms)
        for client_id in (gone["client_id"], kept["client_id"], CLAUDE_CODE):
            await outstanding_code(conn, client_id, clock.now_ms)
        epoch = await read_epoch(conn)

    r = await delete(owner_hub, f"/api/access/clients/{gone['client_id']}")
    assert r.status_code == 204

    async with engine.begin() as conn:
        assert await grant_for_bearer(conn, gone_token, "public", clock.now_ms) is None
        revoked = await conn.execute(select(grants.c.revoked_ms).where(grants.c.id == gone_grant))
        assert revoked.scalar_one() == clock.now_ms
        for token in (kept_token, doc_token):
            assert await grant_for_bearer(conn, token, "public", clock.now_ms) is not None
        # Ended with a revocation, so that a copy put back by hand cannot bring the grant back.
        assert await read_epoch(conn) != epoch
    assert await codes_of(engine, gone["client_id"]) == 0
    assert await codes_of(engine, kept["client_id"]) == 1
    assert await codes_of(engine, CLAUDE_CODE) == 1
    assert await resolved(engine, gone["client_id"]) is None
    assert [c["client_id"] for c in (await owner_hub.get("/api/access")).json()["clients"]] == [
        kept["client_id"]
    ]
    assert (settings.data_dir / "grants.epoch").read_text().strip() != epoch

    r = await delete(owner_hub, f"/api/access/clients/{gone['client_id']}")
    assert r.status_code == 404
    assert r.json() == {"detail": "There is no such client."}


@pytest.mark.parametrize(
    "client_id", ["claude-code-client-metadata", "connector-" + "0" * 32, "nope", "0"]
)
async def test_only_a_connector_client_the_owner_made_can_be_removed(
    owner_hub: AsyncClient, client_id: str
) -> None:
    r = await delete(owner_hub, f"/api/access/clients/{client_id}")
    assert r.status_code == 404
    assert r.json() == {"detail": "There is no such client."}


async def test_removing_needs_a_session(
    hub: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    assert (await sign_in(hub, account)).status_code == 200
    made = await make(hub, account)
    headers = await csrf_headers(hub)
    assert (await hub.post("/api/auth/sign-out", headers=headers)).status_code == 204
    # With the CSRF header a signed-out page holds, so that only the missing session refuses it.
    r = await hub.delete(
        f"/api/access/clients/{made['client_id']}", headers=await csrf_headers(hub)
    )
    assert r.status_code == 401
    assert await resolved(engine, made["client_id"]) is not None


async def test_removing_a_connector_client_with_no_grants_turns_no_epoch(
    owner_hub: AsyncClient, account: Owner, clock: Clock, engine: AsyncEngine
) -> None:
    made = await make(owner_hub, account)
    async with engine.begin() as conn:
        await outstanding_code(conn, made["client_id"], clock.now_ms)
        epoch = await read_epoch(conn)
    r = await delete(owner_hub, f"/api/access/clients/{made['client_id']}")
    assert r.status_code == 204
    assert await codes_of(engine, made["client_id"]) == 0
    async with engine.connect() as conn:
        # Nothing a copy could bring back was ended, as for a revocation that ends nothing.
        assert await read_epoch(conn) == epoch


class Untouchable:
    """A connection any use of which fails the test: a client refused before any work never
    reaches the database."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the connection was used: {name}")


@pytest.mark.parametrize(
    "client_id",
    [
        "https://evil.example.test/client.json",
        f"{CLAUDE_CODE}/",
        "connector-" + "A" * 32,
        "connector-" + "0" * 31,
        "x" * 10_000,
        "",
    ],
)
async def test_a_client_of_no_known_shape_is_refused_without_touching_the_database(
    client_id: str,
) -> None:
    conn: Any = Untouchable()
    assert await admit_client(conn, client_id, CLAUDE_CALLBACK, now_ms=0) is Refused.UNKNOWN_CLIENT
    assert await admit_client(conn, None, CLAUDE_CALLBACK, now_ms=0) is Refused.UNKNOWN_CLIENT
    # A client known by its document is found without the database too.
    known = await admit_client(conn, CLAUDE_CODE, "http://127.0.0.1:3118/callback", now_ms=0)
    assert isinstance(known, Client)
