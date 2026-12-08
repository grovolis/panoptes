"""Settings, Access: the owner's tokens for programs, made, listed, followed and revoked."""

import logging
import re
import sqlite3
from collections.abc import AsyncIterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.store.audit import Entry, record
from panoptes.store.auth import get_failures
from panoptes.store.grants import EPOCH_FILE, read_epoch, read_epoch_file
from panoptes.store.model import set_model_settings

DAY = 86_400_000
WRONG = "a wrong password, long enough"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
JSON_RPC = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
ROOT = Path(__file__).parents[2]
NAME_RULE = "A token's name is 1 to 60 characters, and holds no token or password."
PROXY_HEADER = "Remote-User"
PROXY_SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)


@pytest.fixture
async def hub(mcp_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=mcp_app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def owner_hub(hub: AsyncClient, account: Owner) -> AsyncClient:
    assert (await sign_in(hub, account)).status_code == 200
    return hub


@pytest.fixture
async def program(mcp_app: FastAPI) -> AsyncIterator[AsyncClient]:
    """A program on the LAN, with no session of its own: the gate refuses a session cookie."""
    async with AsyncClient(transport=ASGITransport(app=mcp_app), base_url="http://test") as client:
        yield client


async def post(client: AsyncClient, path: str, body: object = None) -> Response:
    return await client.post(path, json=body, headers=await csrf_headers(client))


async def delete(client: AsyncClient, path: str) -> Response:
    return await client.delete(path, headers=await csrf_headers(client))


def new_token(**values: object) -> dict[str, object]:
    return {
        "name": "Laptop agent",
        "scopes": [],
        "privacy": "standard",
        "expires_days": 90,
        "password": None,
    } | values


async def make(client: AsyncClient, owner: Owner, **values: object) -> dict[str, Any]:
    r = await post(client, "/api/access/tokens", new_token(password=owner.password, **values))
    assert r.status_code == 200, r.text
    made: dict[str, Any] = r.json()
    return made


async def at_the_gate(program: AsyncClient, token: str) -> int:
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}
    return (await program.post("/mcp", json=INITIALIZE, headers=headers)).status_code


def leaks(response: Response, token: str) -> bool:
    seen = response.text + "".join(f"{k}: {v}\n" for k, v in response.headers.items())
    return token in seen or token[4:12] in seen


def entry(grant_id: int, at_ms: int) -> Entry:
    return Entry(
        grant_id=grant_id,
        tool="overview",
        target=None,
        result_bytes=10,
        outcome="ok",
        error_code=None,
        at_ms=at_ms,
    )


def database_text(settings: Settings) -> str:
    # Closed by hand: sqlite3's own context manager ends a transaction, not the connection.
    with closing(sqlite3.connect(settings.data_dir / "panoptes.db")) as db:
        return "\n".join(line for line in db.iterdump())


async def test_the_page_needs_a_session(hub: AsyncClient, account: Owner) -> None:
    assert (await hub.get("/api/access")).status_code == 401
    r = await post(hub, "/api/access/tokens", new_token(password=account.password))
    assert r.status_code == 401


async def test_a_new_hub_lists_no_grants_and_offers_its_own_privacy(
    owner_hub: AsyncClient, engine: AsyncEngine
) -> None:
    r = await owner_hub.get("/api/access")
    assert r.status_code == 200
    assert r.json() == {
        "grants": [],
        "ended": [],
        "clients": [],
        "callbacks": {
            "claude": [
                "https://claude.ai/api/mcp/auth_callback",
                "https://claude.com/api/mcp/auth_callback",
            ]
        },
        "registration": False,
        "registered": [],
        "privacy": "standard",
        "expiries": [30, 90, 365],
    }
    async with engine.begin() as conn:
        await set_model_settings(conn, {"privacy": "strict"}, box=BOX)
    assert (await owner_hub.get("/api/access")).json()["privacy"] == "strict"


async def test_making_a_token_needs_the_password(
    owner_hub: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    r = await post(owner_hub, "/api/access/tokens", new_token())
    assert r.status_code == 422
    r = await post(owner_hub, "/api/access/tokens", new_token(password=WRONG))
    assert r.status_code == 403
    assert r.json() == {"detail": "The current password is not right."}
    assert (await owner_hub.get("/api/access")).json()["grants"] == []


async def test_a_token_is_answered_once_and_its_grant_listed_without_it(
    owner_hub: AsyncClient,
    program: AsyncClient,
    account: Owner,
    clock: Clock,
    engine: AsyncEngine,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    made = await make(owner_hub, account, scopes=["logs"], privacy="strict", expires_days=30)
    token = made["token"]
    assert re.fullmatch(r"pno_[A-Za-z0-9_-]{43}", token)
    grant = made["grant"]
    assert grant == {
        "id": grant["id"],
        "name": "Laptop agent",
        "kind": "token",
        "client_id": None,
        "scopes": ["logs", "read"],
        "privacy": "strict",
        "audience": "lan",
        "created_ms": clock.now_ms,
        "last_used_ms": None,
        "last_address": None,
        "expires_ms": clock.now_ms + 30 * DAY,
    }
    listed = await owner_hub.get("/api/access")
    assert listed.json()["grants"] == [grant]
    # Used once, recorded, revoked and ended with the rest: none of it repeats the token.
    assert await at_the_gate(program, token) == 200
    async with engine.begin() as conn:
        await record(conn, entry(grant["id"], clock.now_ms))
    answers = [
        listed,
        await owner_hub.get("/api/access"),
        await owner_hub.get(f"/api/access/{grant['id']}/activity"),
        await delete(owner_hub, f"/api/access/{grant['id']}"),
        await post(owner_hub, "/api/access/revoke-all", {"password": account.password}),
        await owner_hub.get("/api/access"),
    ]
    for answer in answers:
        assert not leaks(answer, token)
    # Held only as a hash, and never written to the log or anywhere in the data directory.
    assert token not in database_text(settings)
    assert token[4:12] not in caplog.text
    for path in settings.data_dir.rglob("*"):
        if path.is_file():
            held = path.read_bytes()
            assert token.encode() not in held and token[4:12].encode() not in held, path


async def test_the_new_token_reaches_the_gate(
    owner_hub: AsyncClient, program: AsyncClient, account: Owner
) -> None:
    made = await make(owner_hub, account)
    assert await at_the_gate(program, made["token"]) == 200


@pytest.mark.parametrize(
    ("change", "detail"),
    [
        ({"name": ""}, NAME_RULE),
        ({"name": "x" * 61}, NAME_RULE),
        ({"name": "agent password=" + "synthetic-7f3a"}, NAME_RULE),
        ({"name": f"agent pno_{'a' * 43}"}, NAME_RULE),
        ({"scopes": ["admin"]}, "The request is not valid."),
        ({"privacy": "loose"}, "The request is not valid."),
        ({"expires_days": 45}, "The request is not valid."),
    ],
)
async def test_a_token_that_cannot_be_made_is_refused_before_the_password_is_checked(
    owner_hub: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    change: dict[str, object],
    detail: str,
) -> None:
    # A wrong password beside the mistake: had it been checked, it would count as a failure.
    r = await post(owner_hub, "/api/access/tokens", new_token(password=WRONG, **change))
    assert r.status_code == 422
    assert r.json()["detail"] == detail
    async with engine.connect() as conn:
        assert await get_failures(conn, "127.0.0.1") is None
    assert (await owner_hub.get("/api/access")).json()["grants"] == []


async def test_revoking_a_token_ends_it_at_the_gate_and_turns_the_epoch(
    owner_hub: AsyncClient,
    program: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    settings: Settings,
) -> None:
    kept = await make(owner_hub, account, name="Desktop agent")
    gone = await make(owner_hub, account)
    async with engine.connect() as conn:
        before = await read_epoch(conn)
    r = await delete(owner_hub, f"/api/access/{gone['grant']['id']}")
    assert r.status_code == 204
    assert await at_the_gate(program, gone["token"]) == 401
    assert await at_the_gate(program, kept["token"]) == 200
    assert [g["name"] for g in (await owner_hub.get("/api/access")).json()["grants"]] == [
        "Desktop agent"
    ]
    async with engine.connect() as conn:
        after = await read_epoch(conn)
    assert after != before
    assert read_epoch_file(settings.data_dir) == after
    assert not list(settings.data_dir.glob(f"{EPOCH_FILE}.*"))


@pytest.mark.parametrize("which", ["999", "0", "x", "1" * 30])
async def test_revoking_what_is_not_a_live_grant_is_not_found(
    owner_hub: AsyncClient, which: str
) -> None:
    r = await delete(owner_hub, f"/api/access/{which}")
    assert r.status_code == 404
    assert r.json() == {"detail": "There is no such token."}


async def test_a_token_revoked_once_is_not_found_the_second_time(
    owner_hub: AsyncClient, account: Owner
) -> None:
    made = await make(owner_hub, account)
    path = f"/api/access/{made['grant']['id']}"
    assert (await delete(owner_hub, path)).status_code == 204
    assert (await delete(owner_hub, path)).status_code == 404


async def test_an_expired_token_is_no_longer_listed(
    owner_hub: AsyncClient, account: Owner, clock: Clock
) -> None:
    await make(owner_hub, account, expires_days=30)
    clock.advance(30 * DAY)
    # The session has ended too by then, after its 30 days.
    assert (await sign_in(owner_hub, account)).status_code == 200
    assert (await owner_hub.get("/api/access")).json()["grants"] == []


async def test_revoke_all_needs_the_password_and_ends_every_grant_in_one_turn(
    owner_hub: AsyncClient,
    program: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    settings: Settings,
) -> None:
    first = await make(owner_hub, account)
    second = await make(owner_hub, account, name="Desktop agent")
    assert (await post(owner_hub, "/api/access/revoke-all", {})).status_code == 422
    r = await post(owner_hub, "/api/access/revoke-all", {"password": WRONG})
    assert r.status_code == 403
    assert await at_the_gate(program, first["token"]) == 200
    async with engine.connect() as conn:
        before = await read_epoch(conn)
    r = await post(owner_hub, "/api/access/revoke-all", {"password": account.password})
    assert r.status_code == 200
    assert r.json() == {"ended": 2}
    assert await at_the_gate(program, first["token"]) == 401
    assert await at_the_gate(program, second["token"]) == 401
    assert (await owner_hub.get("/api/access")).json()["grants"] == []
    async with engine.connect() as conn:
        after = await read_epoch(conn)
    assert after != before
    assert read_epoch_file(settings.data_dir) == after


async def test_revoke_all_with_nothing_live_ends_nothing(
    owner_hub: AsyncClient, account: Owner
) -> None:
    r = await post(owner_hub, "/api/access/revoke-all", {"password": account.password})
    assert r.json() == {"ended": 0}


async def test_activity_lists_a_grants_audited_calls_newest_first(
    owner_hub: AsyncClient, account: Owner, engine: AsyncEngine, clock: Clock
) -> None:
    made = await make(owner_hub, account)
    other = await make(owner_hub, account, name="Desktop agent")
    grant_id, other_id = made["grant"]["id"], other["grant"]["id"]
    async with engine.begin() as conn:
        for at, tool, target, outcome, code, size, who in [
            (1_000, "overview", None, "ok", None, 900, grant_id),
            (2_000, "get", "issue:42", "refused", "scope", 120, grant_id),
            (3_000, "list_issues", None, "ok", None, 2_400, other_id),
        ]:
            await record(
                conn,
                Entry(
                    grant_id=who,
                    tool=tool,
                    target=target,
                    result_bytes=size,
                    outcome=outcome,
                    error_code=code,
                    at_ms=clock.now_ms + at,
                ),
            )
    r = await owner_hub.get(f"/api/access/{grant_id}/activity")
    assert r.status_code == 200
    assert r.json() == {
        "calls": [
            {
                "tool": "get",
                "target": "issue:42",
                "outcome": "refused",
                "error_code": "scope",
                "result_bytes": 120,
                "at_ms": clock.now_ms + 2_000,
            },
            {
                "tool": "overview",
                "target": None,
                "outcome": "ok",
                "error_code": None,
                "result_bytes": 900,
                "at_ms": clock.now_ms + 1_000,
            },
        ]
    }


async def test_activity_is_kept_after_a_revocation(
    owner_hub: AsyncClient, account: Owner, engine: AsyncEngine, clock: Clock
) -> None:
    made = await make(owner_hub, account)
    grant_id = made["grant"]["id"]
    async with engine.begin() as conn:
        await record(
            conn,
            Entry(
                grant_id=grant_id,
                tool="overview",
                target=None,
                result_bytes=10,
                outcome="ok",
                error_code=None,
                at_ms=clock.now_ms,
            ),
        )
    await delete(owner_hub, f"/api/access/{grant_id}")
    r = await owner_hub.get(f"/api/access/{grant_id}/activity")
    assert len(r.json()["calls"]) == 1


async def test_activity_shows_at_most_fifty_calls(
    owner_hub: AsyncClient, account: Owner, engine: AsyncEngine, clock: Clock
) -> None:
    grant_id = (await make(owner_hub, account))["grant"]["id"]
    async with engine.begin() as conn:
        for at in range(60):
            await record(
                conn,
                Entry(
                    grant_id=grant_id,
                    tool="overview",
                    target=None,
                    result_bytes=10,
                    outcome="ok",
                    error_code=None,
                    at_ms=clock.now_ms + at,
                ),
            )
    calls = (await owner_hub.get(f"/api/access/{grant_id}/activity")).json()["calls"]
    assert len(calls) == 50
    assert calls[0]["at_ms"] == clock.now_ms + 59


@pytest.mark.parametrize("which", ["999", "x"])
async def test_activity_of_no_grant_is_not_found(owner_hub: AsyncClient, which: str) -> None:
    r = await owner_hub.get(f"/api/access/{which}/activity")
    assert r.status_code == 404


def test_every_mention_of_the_access_page_names_its_title() -> None:
    index = ROOT / "web" / "src" / "settings" / "index.tsx"
    titles = set(re.findall(r'title: "([^"]+)"', index.read_text()))
    assert "Access" in titles
    places = [*(ROOT / "src" / "panoptes").rglob("*.py"), *(ROOT / "docs").glob("*.md")]
    places += [ROOT / "SECURITY.md", ROOT / "README.md"]
    named = 0
    for place in places:
        text = re.sub(r'"\n\s*f?"', "", place.read_text())
        for at in re.finditer(r"Settings, (\w+)", text):
            if at.group(1)[0].isupper() and at.group(1) not in {"People", "Repairs"}:
                named += 1
                assert any(text[at.start() + 10 :].startswith(t) for t in titles), (
                    place,
                    text[at.start() : at.start() + 40],
                )
    assert named >= 3


async def test_a_name_may_say_where_the_program_runs(
    owner_hub: AsyncClient, account: Owner
) -> None:
    # The owner's own label: an address in it is theirs to keep, unlike a token or a password.
    made = await make(owner_hub, account, name="agent on 192.0.2.10")
    assert made["grant"]["name"] == "agent on 192.0.2.10"


async def test_revoke_all_counts_only_the_tokens_still_in_force(
    owner_hub: AsyncClient, account: Owner, clock: Clock
) -> None:
    await make(owner_hub, account, expires_days=30)
    clock.advance(29 * DAY)
    # Sessions end after 72 idle hours, so the owner signs in again each time.
    assert (await sign_in(owner_hub, account)).status_code == 200
    await make(owner_hub, account, name="Desktop agent")
    clock.advance(2 * DAY)
    assert (await sign_in(owner_hub, account)).status_code == 200
    r = await post(owner_hub, "/api/access/revoke-all", {"password": account.password})
    assert r.json() == {"ended": 1}


async def test_an_ended_token_is_listed_apart_while_its_calls_are_on_record(
    owner_hub: AsyncClient, account: Owner, engine: AsyncEngine, clock: Clock
) -> None:
    revoked = (await make(owner_hub, account, name="Revoked agent"))["grant"]
    expired = (await make(owner_hub, account, name="Expired agent", expires_days=30))["grant"]
    quiet = (await make(owner_hub, account, name="Quiet agent"))["grant"]
    async with engine.begin() as conn:
        await record(conn, entry(revoked["id"], clock.now_ms))
        await record(conn, entry(expired["id"], clock.now_ms + 1))
    await delete(owner_hub, f"/api/access/{revoked['id']}")
    await delete(owner_hub, f"/api/access/{quiet['id']}")
    revoked_ms = clock.now_ms
    clock.advance(30 * DAY)
    assert (await sign_in(owner_hub, account)).status_code == 200
    listed = (await owner_hub.get("/api/access")).json()
    assert listed["grants"] == []
    # The newest ending first; one with nothing on record has nothing to show.
    assert listed["ended"] == [
        expired | {"ended": "expired", "ended_ms": expired["expires_ms"]},
        revoked | {"ended": "revoked", "ended_ms": revoked_ms},
    ]
    r = await owner_hub.get(f"/api/access/{expired['id']}/activity")
    assert len(r.json()["calls"]) == 1


def proxied(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "proxy_user_header": PROXY_HEADER,
            "proxy_secret": SecretStr(PROXY_SECRET),
            "trusted_proxies": "172.18.0.0/16",
        }
    )


@pytest.fixture
async def through_proxy(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock, account: Owner
) -> AsyncIterator[AsyncClient]:
    """A browser the authenticating proxy signed in, as the owner, with no password typed."""
    app = create_app(proxied(settings), engine, box=box, clock=clock)
    origin = "https://hub.example.test"
    vouched = {
        "X-Forwarded-For": "192.0.2.77",
        "X-Forwarded-Proto": "https",
        "X-Panoptes-Proxy-Secret": PROXY_SECRET,
        PROXY_HEADER: account.username,
        "Origin": origin,
    }
    transport = ASGITransport(app=app, client=("172.18.0.2", 50000))
    async with AsyncClient(transport=transport, base_url=origin, headers=vouched) as client:
        assert (await client.get("/api/auth/state")).json()["via"] == "proxy"
        yield client


async def test_a_proxy_session_makes_a_token_with_a_code_never_a_password(
    through_proxy: AsyncClient, account: Owner
) -> None:
    r = await post(through_proxy, "/api/access/tokens", new_token(password=account.password))
    assert r.status_code == 422
    r = await post(through_proxy, "/api/access/tokens", new_token(code=account.code()))
    assert r.status_code == 200, r.text
    assert r.json()["token"].startswith("pno_")


async def test_a_proxy_session_revokes_every_token_with_a_code_never_a_password(
    through_proxy: AsyncClient, account: Owner
) -> None:
    await post(through_proxy, "/api/access/tokens", new_token(code=account.code()))
    account.clock.advance(30_000)
    r = await post(through_proxy, "/api/access/revoke-all", {"password": account.password})
    assert r.status_code == 422
    r = await post(through_proxy, "/api/access/revoke-all", {"code": account.code()})
    assert r.status_code == 200
    assert r.json() == {"ended": 1}


async def test_a_proxy_session_adds_a_connector_with_a_code_never_a_password(
    through_proxy: AsyncClient, account: Owner
) -> None:
    body = {"name": "Claude", "callback": "claude"}
    r = await post(through_proxy, "/api/access/clients", body | {"password": account.password})
    assert r.status_code == 422
    r = await post(through_proxy, "/api/access/clients", body | {"code": account.code()})
    assert r.status_code == 200, r.text
    assert r.json()["client"]["client_id"].startswith("connector-")


async def test_no_token_made_here_holds_the_owner_scope(
    owner_hub: AsyncClient, account: Owner
) -> None:
    # Only the owner's own app holds it, through OAuth, never a token pasted into a program.
    r = await post(
        owner_hub, "/api/access/tokens", new_token(password=account.password, scopes=["owner"])
    )
    assert r.status_code == 422
