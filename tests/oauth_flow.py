"""An OAuth client and the owner's browser, as the flow tests drive them over the public listener.

The browser keeps cookies and signs in; the client is a program with none, which only reads the
redirect the browser is sent to and posts to the token endpoint, as a connector's server or a
native client does.
"""

import base64
import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import Receive, Scope, Send

from accounts import Owner, csrf_headers
from panoptes.api.guard import LISTENER_KEY
from panoptes.db.schema import grants

LAN = "https://hub.example.test"
PUBLIC = "https://panoptes.example.test"
RESOURCE = f"{PUBLIC}/mcp"
CLAUDE_CODE = "https://claude.ai/oauth/claude-code-client-metadata"
CALLBACK = "http://127.0.0.1:3118/callback"
CONSENT_COOKIE = "__Host-panoptes_consent"


class Poster(Protocol):
    """Whatever posts as the client: one connection, or a new one from another address."""

    async def post(self, url: str, *, data: Mapping[str, Any] | None = None) -> Response: ...


def verifier() -> str:
    return secrets.token_urlsafe(48)


def challenge(of: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(of.encode()).digest()).decode().rstrip("=")


@dataclass
class Asking:
    """What a client sends the browser to /oauth/authorize with, and keeps for the exchange."""

    client_id: str = CLAUDE_CODE
    redirect_uri: str = CALLBACK
    scope: str | None = "read logs act"
    resource: str | None = RESOURCE
    state: str | None = field(default_factory=lambda: secrets.token_urlsafe(16))
    verifier: str = field(default_factory=verifier)
    method: str | None = "S256"
    response_type: str | None = "code"

    def query(self, **extra: str) -> str:
        values = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": self.response_type,
            "code_challenge": challenge(self.verifier),
            "code_challenge_method": self.method,
            "scope": self.scope,
            "resource": self.resource,
            "state": self.state,
        }
        kept = {k: v for k, v in values.items() if v is not None}
        return urlencode(kept | extra)


def returned(response: Response) -> dict[str, str]:
    """The parameters of a redirect to the client's callback, each given once."""
    location = response.headers.get("location", "")
    return single(urlsplit(location).query)


def single(query: str) -> dict[str, str]:
    found = parse_qs(query, keep_blank_values=True)
    assert all(len(v) == 1 for v in found.values()), found
    return {k: v[0] for k, v in found.items()}


async def authorize(browser: AsyncClient, asking: Asking, **extra: str) -> Response:
    return await browser.get(f"/oauth/authorize?{asking.query(**extra)}")


async def consent(
    browser: AsyncClient,
    owner: Owner,
    *,
    allow: bool = True,
    scopes: list[str] | None = None,
    privacy: str = "standard",
    password: str | None = None,
    request_id: str | None = None,
) -> Response:
    """The owner's answer to the request the page shows, by the id the page read with it."""
    if request_id is None:
        shown = await browser.get("/api/oauth/consent")
        request_id = shown.json()["id"] if shown.status_code == 200 else "none-shown"
    body: dict[str, object] = {
        "id": request_id,
        "allow": allow,
        "scopes": ["logs", "act"] if scopes is None else scopes,
        "privacy": privacy,
    }
    if allow:
        body["password"] = owner.password if password is None else password
    return await browser.post("/api/oauth/consent", json=body, headers=await csrf_headers(browser))


async def code_for(
    browser: AsyncClient, owner: Owner, asking: Asking, *, scopes: list[str] | None = None
) -> str:
    """The code the browser carries back to the client after the owner allows the request."""
    opened = await authorize(browser, asking)
    assert opened.status_code == 302, opened.text
    decided = await consent(browser, owner, scopes=scopes)
    assert decided.status_code == 200, decided.text
    back = single(urlsplit(decided.json()["redirect"]).query)
    return back["code"]


def exchange_form(asking: Asking, given: str, **changes: str | None) -> dict[str, str]:
    values: dict[str, str | None] = {
        "grant_type": "authorization_code",
        "code": given,
        "redirect_uri": asking.redirect_uri,
        "client_id": asking.client_id,
        "code_verifier": asking.verifier,
        "resource": RESOURCE,
    }
    values |= changes
    return {k: v for k, v in values.items() if v is not None}


async def exchange(client: Poster, asking: Asking, given: str, **changes: str | None) -> Response:
    return await client.post("/oauth/token", data=exchange_form(asking, given, **changes))


async def refresh(
    client: Poster, token: str, *, client_id: str = CLAUDE_CODE, **extra: str
) -> Response:
    form = {"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id}
    return await client.post("/oauth/token", data=form | extra)


async def tokens_for(
    browser: AsyncClient,
    client: Poster,
    owner: Owner,
    asking: Asking | None = None,
    *,
    scopes: list[str] | None = None,
) -> dict[str, object]:
    asking = asking or Asking()
    code = await code_for(browser, owner, asking, scopes=scopes)
    answered = await exchange(client, asking, code)
    assert answered.status_code == 200, answered.text
    body: dict[str, object] = answered.json()
    return body


class Program:
    """Stands in for the MCP server, recording which grant on which listener reached it."""

    def __init__(self) -> None:
        self.seen: list[tuple[int, str, frozenset[str]]] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        while (await receive()).get("more_body", False):
            pass
        grant = scope["state"]["grant"]
        self.seen.append((grant.id, scope[LISTENER_KEY], frozenset(grant.scopes)))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


def client_of(app: FastAPI, base: str, peer: str = "198.51.100.7") -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, client=(peer, 50000)), base_url=base)


def bearer(token: object) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def count(engine: AsyncEngine, table: Any) -> int:
    async with engine.connect() as conn:
        return int((await conn.execute(select(func.count()).select_from(table))).scalar_one())


async def grant_rows(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        return list(await conn.execute(select(grants).order_by(grants.c.id)))


def error_of(response: Response) -> dict[str, str]:
    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith(f"{CALLBACK}?")
    return returned(response)
