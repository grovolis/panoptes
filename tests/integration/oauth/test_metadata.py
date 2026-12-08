"""The discovery documents OAuth clients read, on each listener, before they can sign in."""

from collections.abc import AsyncIterator

import httpx2
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_resource_metadata_from_www_auth,
)
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.api.app import create_app
from panoptes.api.public_app import create_public_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox

LAN = "https://hub.example.test"
PUBLIC = "https://panoptes.example.test"
RESOURCE_DOC = "/.well-known/oauth-protected-resource/mcp"
ROOT_RESOURCE_DOC = "/.well-known/oauth-protected-resource"
SERVER_DOC = "/.well-known/oauth-authorization-server"
DOCUMENTS = (RESOURCE_DOC, ROOT_RESOURCE_DOC, SERVER_DOC)


async def clients(
    app: FastAPI, settings: Settings
) -> AsyncIterator[tuple[AsyncClient, AsyncClient]]:
    public = create_public_app(app.state, settings)
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as lan,
        AsyncClient(
            transport=ASGITransport(app=public), base_url="http://panoptes.example.test"
        ) as outside,
    ):
        yield lan, outside


@pytest.fixture
async def both(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> AsyncIterator[tuple[AsyncClient, AsyncClient]]:
    configured = settings.model_copy(update={"lan_url": LAN, "public_url": PUBLIC})
    app = create_app(configured, engine, box=box, clock=clock)
    async for pair in clients(app, configured):
        yield pair


async def test_each_listener_names_its_own_resource_and_issuer(
    both: tuple[AsyncClient, AsyncClient],
) -> None:
    for client, origin in zip(both, (LAN, PUBLIC), strict=True):
        for path in (RESOURCE_DOC, ROOT_RESOURCE_DOC):
            r = await client.get(path)
            assert r.status_code == 200, path
            document = ProtectedResourceMetadata.model_validate_json(r.content)
            assert str(document.resource) == f"{origin}/mcp"
            assert [str(server).rstrip("/") for server in document.authorization_servers] == [
                origin
            ]
            assert document.scopes_supported == ["read", "logs", "act", "owner"]
            assert document.bearer_methods_supported == ["header"]
        r = await client.get(SERVER_DOC)
        assert r.status_code == 200
        server = OAuthMetadata.model_validate_json(r.content)
        assert str(server.issuer).rstrip("/") == origin
        assert str(server.authorization_endpoint) == f"{origin}/oauth/authorize"
        assert str(server.token_endpoint) == f"{origin}/oauth/token"
        assert str(server.revocation_endpoint) == f"{origin}/oauth/revoke"


async def test_the_server_offers_only_pkce_with_s256_and_no_registration(
    both: tuple[AsyncClient, AsyncClient],
) -> None:
    for client in both:
        raw = (await client.get(SERVER_DOC)).json()
        assert raw["code_challenge_methods_supported"] == ["S256"]
        assert raw["client_id_metadata_document_supported"] is True
        assert "registration_endpoint" not in raw
        assert raw["response_types_supported"] == ["code"]
        assert raw["grant_types_supported"] == ["authorization_code", "refresh_token"]
        assert raw["token_endpoint_auth_methods_supported"] == ["none"]
        assert raw["issuer"] in (LAN, PUBLIC)


async def test_the_documents_are_public_fixed_and_not_kept(
    both: tuple[AsyncClient, AsyncClient],
) -> None:
    for client in both:
        for path in DOCUMENTS:
            first = await client.get(path)
            # Sent again with a cookie and the Origin of another site, it is the same.
            again = await client.get(
                path,
                headers={
                    "Origin": "https://elsewhere.example.test",
                    "Cookie": "panoptes_session=not-a-session",
                },
            )
            assert first.status_code == again.status_code == 200, path
            assert first.content == again.content
            assert first.headers["content-type"] == "application/json"
            assert first.headers["cache-control"] == "no-store"


async def test_documents_answer_get_alone(both: tuple[AsyncClient, AsyncClient]) -> None:
    for client in both:
        for path in DOCUMENTS:
            assert (await client.post(path)).status_code == 405, path
            assert (await client.get(path + "/")).status_code == 404, path


async def test_a_listener_without_its_address_offers_no_oauth(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    configured = settings.model_copy(update={"public_url": PUBLIC})
    app = create_app(configured, engine, box=box, clock=clock)
    async for lan, outside in clients(app, configured):
        for path in DOCUMENTS:
            assert (await lan.get(path)).status_code == 404, path
            assert (await outside.get(path)).status_code == 200, path
        r = await lan.post("/mcp")
        assert r.headers["www-authenticate"] == "Bearer"
    configured = settings.model_copy(update={"lan_url": LAN})
    app = create_app(configured, engine, box=box, clock=clock)
    async for lan, outside in clients(app, configured):
        for path in DOCUMENTS:
            assert (await lan.get(path)).status_code == 200, path
            assert (await outside.get(path)).status_code == 404, path
        r = await outside.post("/mcp")
        assert r.headers["www-authenticate"] == "Bearer"


async def test_the_401_names_the_listeners_own_document(
    both: tuple[AsyncClient, AsyncClient],
) -> None:
    for client, origin in zip(both, (LAN, PUBLIC), strict=True):
        named = f"{origin}{RESOURCE_DOC}"
        no_token = await client.post("/mcp", json={})
        assert no_token.status_code == 401
        assert no_token.headers["www-authenticate"] == f'Bearer resource_metadata="{named}"'
        wrong = await client.post("/mcp", json={}, headers={"Authorization": "Bearer pno_nope"})
        assert wrong.status_code == 401
        assert wrong.headers["www-authenticate"] == (
            f'Bearer error="invalid_token", resource_metadata="{named}"'
        )


async def test_a_client_following_the_sdks_discovery_finds_both_documents(
    both: tuple[AsyncClient, AsyncClient],
) -> None:
    # As the SDK's client does after its first POST is refused: the GET a stateless server
    # answers 405 is never what discovery starts from.
    for client, origin in zip(both, (LAN, PUBLIC), strict=True):
        refused = await client.post("/mcp", json={})
        seen = httpx2.Response(refused.status_code, headers=dict(refused.headers))
        named = extract_resource_metadata_from_www_auth(seen)
        urls = build_protected_resource_metadata_discovery_urls(named, f"{origin}/mcp")
        assert urls[0] == f"{origin}{RESOURCE_DOC}"
        for url in urls:
            r = await client.get(url.removeprefix(origin))
            assert r.status_code == 200, url
        resource = ProtectedResourceMetadata.model_validate_json(r.content)
        server_urls = build_oauth_authorization_server_metadata_discovery_urls(
            str(resource.authorization_servers[0]), f"{origin}/mcp"
        )
        r = await client.get(server_urls[0].removeprefix(origin))
        assert r.status_code == 200
        assert (await client.get("/mcp")).status_code == 405
