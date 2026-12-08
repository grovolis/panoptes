"""The OAuth journey, through the hub's two listeners with the MCP server running: a connector
client the owner made for Claude on the public listener, and pan, a client known by its metadata
document, on the LAN listener. Each is allowed by the owner on the consent page after signing in
with the password and a code; each then calls every tool, reads every resource and the prompt,
renews its access and ends it. Every secret the journey sees, the consent handle, the code, the
verifier and each token, appears only in the one answer meant to carry it, and nowhere in any
other answer's headers or body, the database, the data directory or the log at DEBUG."""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import httpx2
import pytest
from fastapi import FastAPI
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from oauth_flow import CONSENT_COOKIE, LAN, PUBLIC, Asking, single
from panoptes.api.app import create_app
from panoptes.api.public_app import create_public_app
from panoptes.auth.grants import Scope
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.mcp import registry
from seed import Seed

PAN = "https://grovolis.github.io/panoptes/clients/pan.json"
PAN_CALLBACK = "http://127.0.0.1:49152/callback"
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"


@dataclass
class Seen:
    """One answer the journey was given: what was asked, and every byte that came back."""

    asked: str
    status: int
    headers: str
    body: str

    def holds(self, secret: str) -> bool:
        return secret in self.headers or secret in self.body


@dataclass
class Journey:
    seen: list[Seen] = field(default_factory=list)

    async def record(self, response: httpx.Response | httpx2.Response) -> None:
        await response.aread()
        request = response.request
        self.seen.append(
            Seen(
                f"{request.method} {request.url.path}",
                response.status_code,
                repr(list(response.headers.multi_items())),
                response.text,
            )
        )

    def carriers(self, secret: str) -> list[str]:
        return [seen.asked for seen in self.seen if seen.holds(secret)]


@pytest.fixture
def journey() -> Journey:
    return Journey()


@pytest.fixture
async def apps(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock, web_dir: Path
) -> AsyncIterator[tuple[FastAPI, FastAPI]]:
    configured = settings.model_copy(
        update={"web_dir": web_dir, "public_url": PUBLIC, "lan_url": LAN, "public_port": 7268}
    )
    hub = create_app(configured, engine, box=box, clock=clock)
    public = create_public_app(hub.state, configured)
    async with hub.state.mcp.lifespan():
        yield hub, public


def browser_of(app: FastAPI, base: str, peer: str, journey: Journey) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(peer, 50000)),
        base_url=base,
        event_hooks={"response": [journey.record]},
    )


async def allowed(
    browser: httpx.AsyncClient, account: Owner, asking: Asking, clock: Clock
) -> tuple[str, str]:
    """The consent handle and the code: the owner opens the request, signs in with the password
    and a code, reads the page and allows `logs` and `act`."""
    opened = await browser.get(f"/oauth/authorize?{asking.query()}")
    assert opened.status_code == 302 and opened.headers["location"] == "/connect"
    handle = opened.cookies[CONSENT_COOKIE]
    # Signed out, the page asks for the password and a code first.
    assert (await browser.get("/api/oauth/consent")).status_code == 401
    clock.advance(30_000)
    assert (await sign_in(browser, account)).status_code == 200
    shown = (await browser.get("/api/oauth/consent")).json()
    assert shown["client"]["client_id"] == asking.client_id
    assert shown["redirect_uri"] == asking.redirect_uri
    decided = await browser.post(
        "/api/oauth/consent",
        json={
            "id": shown["id"],
            "allow": True,
            "scopes": ["logs", "act"],
            "privacy": "standard",
            "password": account.password,
        },
        headers=await csrf_headers(browser),
    )
    assert decided.status_code == 200, decided.text
    redirect = urlsplit(decided.json()["redirect"])
    back = single(redirect.query)
    assert f"{redirect.scheme}://{redirect.netloc}{redirect.path}" == asking.redirect_uri
    assert back["state"] == asking.state
    return handle, back["code"]


@dataclass(frozen=True)
class Ids:
    issue: int
    stream: int


async def every_tool(app: FastAPI, base: str, token: str, journey: Journey, ids: Ids) -> None:
    """Each tool, resource and the prompt, as a grant with every scope reaches them. This hub
    reads no source, runs no schedule and has no model, so those three tools refuse, and no
    digest was sent; each still answered through the grant, which is what this holds."""
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=base,
        headers={"Authorization": f"Bearer {token}"},
        event_hooks={"response": [journey.record]},
    )
    client = Client(streamable_http_client(f"{base}/mcp", http_client=http), cache=None)
    calls: dict[str, dict[str, Any]] = {
        "overview": {},
        "list_issues": {"status": "all"},
        "get": {"kind": "issue", "id": ids.issue},
        "doctor": {},
        "read_logs": {"stream": ids.stream},
        "note_issue": {"id": ids.issue, "text": "restarted by hand"},
        "acknowledge_issue": {"id": ids.issue},
        "run_pass": {},
        "assess_issue": {"id": ids.issue},
        "propose": {"change": {"kind": "settle", "issue_id": ids.issue}, "reason": "fixed"},
    }
    # Every tool a connector may hold; the owner's go only to the owner's own app.
    assert set(calls) == {spec.name for spec in registry.tools() if Scope.OWNER not in spec.scope}
    refusing = {"read_logs", "run_pass", "assess_issue"}
    async with http, client:
        listed = {tool.name for tool in (await client.list_tools()).tools}
        assert listed == set(calls)
        for name, arguments in calls.items():
            result = await client.call_tool(name, arguments)
            assert result.is_error is (name in refusing), (name, result)
            if result.is_error:
                assert result.structured_content is not None
                assert result.structured_content["code"] in {"not_found", "busy"}
        for resource in ("panoptes://facts", "panoptes://rules"):
            assert (await client.read_resource(resource)).contents
        assert (await client.get_prompt("what-needs-attention")).messages


@pytest.fixture
async def ids(engine: AsyncEngine, clock: Clock) -> Ids:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    stream = await seed.stream(nas, "web")
    return Ids(await seed.issue(nas, stream, "disk full", status="open"), stream)


async def test_two_clients_connect_through_consent_and_leave_nothing_behind(
    apps: tuple[FastAPI, FastAPI],
    account: Owner,
    clock: Clock,
    ids: Ids,
    journey: Journey,
    settings: Settings,
    engine: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    hub, public = apps
    carried: dict[str, list[str]] = {}

    # The owner makes a connector client for Claude on the LAN, and enters its id in Claude.
    async with browser_of(hub, LAN, "192.0.2.10", journey) as inside:
        assert (await sign_in(inside, account)).status_code == 200
        made = await inside.post(
            "/api/access/clients",
            json={"name": "Claude", "callback": "claude", "password": account.password},
            headers=await csrf_headers(inside),
        )
        assert made.status_code == 200, made.text
        connector = made.json()["client"]["client_id"]

    # Claude, on the public listener.
    claude = Asking(client_id=connector, redirect_uri=CLAUDE_CALLBACK)
    async with (
        browser_of(public, PUBLIC, "198.51.100.10", journey) as browser,
        browser_of(public, PUBLIC, "198.51.100.20", journey) as server,
    ):
        handle, code = await allowed(browser, account, claude, clock)
        carried |= {handle: ["GET /oauth/authorize"], code: ["POST /api/oauth/consent"]}
        carried[claude.verifier] = []
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CLAUDE_CALLBACK,
            "client_id": connector,
            "code_verifier": claude.verifier,
            "resource": f"{PUBLIC}/mcp",
        }
        first = (await server.post("/oauth/token", data=form)).json()
        await every_tool(public, PUBLIC, first["access_token"], journey, ids)
        # Not on the LAN listener, which it was not made for.
        async with browser_of(hub, LAN, "192.0.2.11", journey) as elsewhere:
            crossed = await elsewhere.post(
                "/mcp", json={}, headers={"Authorization": f"Bearer {first['access_token']}"}
            )
            assert crossed.status_code == 401
        renewed = await server.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": first["refresh_token"],
                "client_id": connector,
            },
        )
        second = renewed.json()
        await every_tool(public, PUBLIC, second["access_token"], journey, ids)
        ended = await server.post(
            "/oauth/revoke", data={"token": second["refresh_token"], "client_id": connector}
        )
        assert ended.status_code == 200
        gone = await server.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {second['access_token']}"}
        )
        assert gone.status_code == 401
        for issued in (first, second):
            for token in (issued["access_token"], issued["refresh_token"]):
                carried[token] = ["POST /oauth/token"]

    # pan, on the LAN listener, with a loopback callback.
    pan = Asking(client_id=PAN, redirect_uri=PAN_CALLBACK, resource=f"{LAN}/mcp")
    async with (
        browser_of(hub, LAN, "192.0.2.20", journey) as browser,
        browser_of(hub, LAN, "192.0.2.21", journey) as program,
    ):
        handle, code = await allowed(browser, account, pan, clock)
        carried |= {handle: ["GET /oauth/authorize"], code: ["POST /api/oauth/consent"]}
        carried[pan.verifier] = []
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": PAN_CALLBACK,
            "client_id": PAN,
            "code_verifier": pan.verifier,
            "resource": f"{LAN}/mcp",
        }
        first = (await program.post("/oauth/token", data=form)).json()
        await every_tool(hub, LAN, first["access_token"], journey, ids)
        async with browser_of(public, PUBLIC, "198.51.100.30", journey) as elsewhere:
            crossed = await elsewhere.post(
                "/mcp", json={}, headers={"Authorization": f"Bearer {first['access_token']}"}
            )
            assert crossed.status_code == 401
        second = (
            await program.post(
                "/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": first["refresh_token"],
                    "client_id": PAN,
                },
            )
        ).json()
        await every_tool(hub, LAN, second["access_token"], journey, ids)
        # pan ends its own grant as `pan logout` does with its access token.
        ended = await program.post(
            "/mcp/revoke", headers={"Authorization": f"Bearer {second['access_token']}"}
        )
        assert ended.status_code == 204
        refused = await program.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": second["refresh_token"],
                "client_id": PAN,
            },
        )
        assert refused.status_code == 400
        for issued in (first, second):
            for token in (issued["access_token"], issued["refresh_token"]):
                carried[token] = ["POST /oauth/token"]

    # Each secret is in the one answer meant to carry it, and in no other answer at all.
    assert len(carried) == 2 * (3 + 4)
    for secret, carriers in carried.items():
        assert journey.carriers(secret) == carriers, carriers

    logged = "\n".join(
        f"{record.getMessage()} {record.args!r} {record.exc_text or ''}"
        for record in caplog.records
    )
    async with engine.connect() as conn:
        names = await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        dumped = ""
        for (name,) in list(names):
            rows = await conn.execute(text(f'SELECT * FROM "{name}"'))  # noqa: S608  (names from the schema)
            dumped += repr(list(rows))
    files = b"".join(path.read_bytes() for path in settings.data_dir.rglob("*") if path.is_file())
    for secret in carried:
        assert secret not in logged
        assert secret not in dumped
        assert secret.encode() not in files
