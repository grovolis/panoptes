import asyncio
import logging
import re
import ssl
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.agent import ADDRESS, ServedAgent
from fakes.docker import FakeContainer
from fakes.home_assistant import TOKEN as HA_TOKEN
from fakes.home_assistant import FakeHomeAssistant
from panoptes.agent.keys import fingerprint, load_or_create_identity
from panoptes.api import hosts
from panoptes.api.app import create_app
from panoptes.api.hosts import ADDRESS as ADDRESS_SENTENCE
from panoptes.api.hosts import NO_SUCH_HOST, NOT_HELD, PAIRED_ALREADY, PORT, PendingCertificates
from panoptes.api.sources import (
    HOST_FIXED,
    NAME,
    NAME_TAKEN,
    NEEDED,
    NETWORK,
    NO_TEST,
    NO_TOKEN,
    NOT_USED_HERE,
    REVOKE_INSTEAD,
    UNKNOWN,
    WAITING,
)
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.sources.agent_client import (
    AGENT_CERT_CHANGED,
    AGENT_REVOKED,
    AGENT_TOKEN_REFUSED,
    AGENT_UNREACHABLE,
    connect_agent,
    hello,
)
from panoptes.sources.base import SourceUnreachable
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from seed import Seed

HOSTS = "/api/sources/hosts"
SOURCES = "/api/sources"
INVALID = "Some settings are not valid."
DAY_MS = 86_400_000
_TOKEN = re.compile(r'PANOPTES_AGENT_TOKEN: "([A-Za-z0-9_-]{43})"')


async def send(client: AsyncClient, method: str, path: str, body: object = None) -> Response:
    headers = await csrf_headers(client)
    if body is None:
        return await client.request(method, path, headers=headers)
    return await client.request(method, path, json=body, headers=headers)


def token_in(snippet: str) -> str:
    found = _TOKEN.search(snippet)
    assert found is not None, snippet
    return found.group(1)


async def add_host(client: AsyncClient, port: int, name: str = "media-box") -> tuple[int, str]:
    r = await send(client, "POST", HOSTS, {"name": name, "port": port})
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {"id", "snippet"}
    return body["id"], token_in(body["snippet"])


async def serve_with(agent: ServedAgent, token: str) -> None:
    """Start the agent again with the token in the snippet, as the owner pasting it would."""
    agent.token = token
    await agent.restart_as(agent.data_dir)


async def read_fingerprint(client: AsyncClient, source_id: int) -> Response:
    return await send(client, "POST", f"{HOSTS}/{source_id}/fingerprint", {"address": ADDRESS})


async def pair(client: AsyncClient, agent: ServedAgent, name: str = "media-box") -> tuple[int, str]:
    source_id, token = await add_host(client, agent.port, name)
    await serve_with(agent, token)
    r = await read_fingerprint(client, source_id)
    assert r.status_code == 200, r.text
    r = await send(client, "POST", f"{HOSTS}/{source_id}/pin", r.json())
    assert r.status_code == 200, r.text
    return source_id, token


async def listed(client: AsyncClient, source_id: int) -> dict[str, Any] | None:
    r = await client.get(SOURCES)
    assert r.status_code == 200
    for source in r.json()["sources"]:
        if source["id"] == source_id:
            found: dict[str, Any] = source
            return found
    return None


async def stored_host(engine: AsyncEngine, source_id: int) -> store.HostConfig | None:
    async with engine.connect() as conn:
        return await store.host_config(conn, source_id)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
async def hub(settings: Settings, engine: AsyncEngine, clock: Clock) -> AsyncIterator[FastAPI]:
    """The hub with its lifespan running, its first pass over, and no local Docker to watch."""
    app = create_app(settings, engine, box=BOX, clock=clock)
    async with app.router.lifespan_context(app):
        async with asyncio.timeout(10):
            while True:
                async with engine.connect() as conn:
                    if (await conn.execute(sa.select(schema.runs.c.id))).first() is not None:
                        break
                await asyncio.sleep(0.01)
        yield app


@pytest.fixture
async def hub_client(hub: FastAPI, account: Owner) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=hub), base_url="http://test") as client:
        assert (await sign_in(client, account)).status_code == 200
        yield client


# --- pairing ------------------------------------------------------------------------------------


async def test_a_host_is_added_paired_and_read(
    hub: FastAPI,
    hub_client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    served_agent: ServedAgent,
    caplog: pytest.LogCaptureFixture,
) -> None:
    served_agent.fake.add(FakeContainer(id="ab" * 32, name="web"))
    caplog.set_level(logging.DEBUG)
    client = hub_client
    # Every response but the two that carry the snippet, and their headers.
    others: list[str] = []

    def keep(r: Response) -> Response:
        others.append(r.text)
        others.extend(f"{k}: {v}" for k, v in r.headers.items())
        return r

    r = await send(client, "POST", HOSTS, {"name": "media-box", "port": served_agent.port})
    assert r.status_code == 201, r.text
    source_id, token = r.json()["id"], token_in(r.json()["snippet"])
    keep(await client.get(SOURCES))
    waiting = await listed(client, source_id)
    assert waiting is not None
    assert waiting["kind"] == store.AGENT_KIND
    assert waiting["enabled"] is False
    assert waiting["host"] == {
        "state": "waiting",
        "address": None,
        "port": served_agent.port,
        "fingerprint": None,
        "docker_api": None,
    }
    assert source_id not in hub.state.sources

    r = await client.get(f"{HOSTS}/{source_id}/snippet")
    assert r.status_code == 200
    assert token_in(r.json()["snippet"]) == token

    await serve_with(served_agent, token)
    r = keep(await read_fingerprint(client, source_id))
    assert r.status_code == 200, r.text
    assert r.json() == {"fingerprint": fingerprint(served_agent.cert_pem)}
    # Reading the certificate sends nothing after the handshake.
    assert served_agent.requests == []

    r = keep(await send(client, "POST", f"{HOSTS}/{source_id}/pin", r.json()))
    assert r.status_code == 200, r.text
    paired = r.json()
    assert paired["id"] == source_id
    assert paired["enabled"] is True
    assert paired["host"] == {
        "state": "paired",
        "address": ADDRESS,
        "port": served_agent.port,
        "fingerprint": fingerprint(served_agent.cert_pem),
        "docker_api": None,
    }
    # Its first read is the next pass's.
    assert paired["first_read_ms"] is None
    assert paired == await listed(client, source_id)
    # The pin was checked with the token before it was saved.
    assert [path for path, _ in served_agent.requests] == ["/panoptes/hello"]
    assert isinstance(hub.state.sources[source_id], DockerSource)

    await hub.state.scheduler._run(engine, hub.state.sources)
    async with engine.connect() as conn:
        keys = (
            await conn.execute(
                sa.select(schema.streams.c.key).where(schema.streams.c.source_id == source_id)
            )
        ).scalars()
        assert list(keys) == ["web"]

    r = keep(await client.get(f"{HOSTS}/{source_id}/snippet"))
    assert r.status_code == 409
    assert r.json()["detail"] == PAIRED_ALREADY

    keep(await client.get(SOURCES))
    keep(await send(client, "PATCH", f"{SOURCES}/{source_id}", {"name": "media-box two"}))
    keep(await send(client, "POST", f"{HOSTS}/{source_id}/revoke"))
    assert not any(token in text for text in others)
    records = [record.getMessage() for record in caplog.records]
    assert not any(token in message for message in records)
    assert token not in caplog.text


async def test_the_token_is_stored_only_sealed(
    signed_in: AsyncClient, engine: AsyncEngine, served_agent: ServedAgent
) -> None:
    source_id, token = await pair(signed_in, served_agent)
    async with engine.connect() as conn:
        for table in schema.metadata.sorted_tables:
            for row in (await conn.execute(sa.select(table))).all():
                assert token not in repr(row), table.name
    assert await stored_host(engine, source_id) is not None


async def test_a_pin_refused_by_the_agent_pins_nothing_and_can_be_tried_again(
    signed_in: AsyncClient, engine: AsyncEngine, served_agent: ServedAgent
) -> None:
    # The agent still runs with the fixture's own token, not the one in the snippet.
    source_id, token = await add_host(signed_in, served_agent.port)
    found = (await read_fingerprint(signed_in, source_id)).json()
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/pin", found)
    assert r.status_code == 422
    assert r.json() == {"detail": AGENT_TOKEN_REFUSED}
    host = await stored_host(engine, source_id)
    assert host is not None and not host.paired and not host.enabled

    await serve_with(served_agent, token)
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/pin", found)
    assert r.status_code == 200, r.text
    assert r.json()["host"]["state"] == "paired"


@pytest.mark.parametrize("why", ["unknown", "expired", "another host's", "already used"])
async def test_a_fingerprint_not_held_for_the_host_pins_nothing(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    served_agent: ServedAgent,
    why: str,
) -> None:
    source_id, token = await add_host(signed_in, served_agent.port)
    await serve_with(served_agent, token)
    found = fingerprint(served_agent.cert_pem)
    if why == "unknown":
        await read_fingerprint(signed_in, source_id)
        found = "SHA256:" + ":".join(["00"] * 32)
    elif why == "expired":
        await read_fingerprint(signed_in, source_id)
        clock.advance(11 * 60 * 1000)
    elif why == "another host's":
        other_id, _ = await add_host(signed_in, served_agent.port, "zeus")
        await read_fingerprint(signed_in, other_id)
    else:
        await read_fingerprint(signed_in, source_id)
        r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/pin", {"fingerprint": found})
        assert r.status_code == 200
        served_agent.requests = []
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/pin", {"fingerprint": found})
    assert r.status_code == 409
    assert r.json() == {"detail": NOT_HELD}
    # Nothing, the token least of all, was sent to the agent.
    assert served_agent.requests == []
    host = await stored_host(engine, source_id)
    assert host is not None
    assert host.paired is (why == "already used")


async def test_a_repin_after_the_agent_changes_keeps_the_hosts_issues(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    served_agent: ServedAgent,
    tmp_path: Path,
) -> None:
    source_id, _ = await pair(signed_in, served_agent)
    first_read = (await listed(signed_in, source_id) or {})["first_read_ms"]
    seed = Seed(engine, clock.now_ms)
    await seed.issue(source_id, await seed.stream(source_id, "web"), "ERROR it broke")
    first = served_agent.cert_pem
    await served_agent.restart_as(tmp_path / "new-identity")
    assert served_agent.cert_pem != first
    # As the pass that met the new certificate left it.
    async with engine.begin() as conn:
        await store.mark_unreachable(conn, source_id, AGENT_CERT_CHANGED, clock.now_ms)
    assert (await listed(signed_in, source_id) or {})["error"] == AGENT_CERT_CHANGED
    clock.advance(DAY_MS)

    r = await read_fingerprint(signed_in, source_id)
    assert r.json() == {"fingerprint": fingerprint(served_agent.cert_pem)}
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/pin", r.json())
    assert r.status_code == 200, r.text
    assert r.json()["host"]["fingerprint"] == fingerprint(served_agent.cert_pem)
    assert r.json()["first_read_ms"] == first_read
    # The hello over the new pin has just answered, so the row no longer asks for a check; the
    # host's issue, waiting for a verdict, is what it is left needing.
    assert (r.json()["error"], r.json()["state"]) == (None, "attention")
    assert (await listed(signed_in, source_id) or {})["error"] is None
    host = await stored_host(engine, source_id)
    assert host is not None and host.cert == served_agent.cert_pem
    async with engine.connect() as conn:
        assert len((await conn.execute(sa.select(schema.issues))).all()) == 1


async def test_moving_a_paired_host_to_another_address_needs_the_owner_again(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    account: Owner,
    clock: Clock,
    served_agent: ServedAgent,
) -> None:
    source_id, _ = await pair(signed_in, served_agent)
    # The code that signed in is spent; the next one confirms.
    clock.advance(30_000)
    # The same agent, named another way, stands for an address a stolen session would give.
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/fingerprint", {"address": "localhost"})
    assert r.status_code == 200, r.text
    named = r.json()
    served_agent.requests = []
    path = f"{HOSTS}/{source_id}/pin"
    r = await send(signed_in, "POST", path, named)
    assert (r.status_code, r.json()) == (
        403,
        {"detail": "This host is paired at another address. Confirm it's you to move it."},
    )
    r = await send(signed_in, "POST", path, {**named, "password": account.password})
    assert r.status_code == 422
    wrong = {**named, "password": account.password, "code": account.wrong_code()}
    r = await send(signed_in, "POST", path, wrong)
    assert (r.status_code, r.json()) == (
        403,
        {"detail": "The password, code or passkey is not right."},
    )
    # Nothing, the token least of all, went to the new address.
    assert served_agent.requests == []
    host = await stored_host(engine, source_id)
    assert host is not None and host.address == ADDRESS
    right = {**named, "password": account.password, "code": account.code()}
    r = await send(signed_in, "POST", path, right)
    assert r.status_code == 200, r.text
    host = await stored_host(engine, source_id)
    assert host is not None and host.address == "localhost"


async def test_dockers_api_version_is_listed_once_the_agent_has_given_it(
    signed_in: AsyncClient, served_agent: ServedAgent
) -> None:
    source_id, token = await pair(signed_in, served_agent)
    assert (await listed(signed_in, source_id) or {})["host"]["docker_api"] is None
    # The agent knows Docker's version from the first read it relays.
    source = connect_agent(ADDRESS, served_agent.port, served_agent.cert_pem, token)
    await source.list_streams()
    await source.aclose()
    r = await read_fingerprint(signed_in, source_id)
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/pin", r.json())
    assert r.json()["host"]["docker_api"] == "1.47"
    assert (await listed(signed_in, source_id) or {})["host"]["docker_api"] == "1.47"


async def test_a_repin_leaves_a_host_turned_off_off(
    signed_in: AsyncClient, served_agent: ServedAgent
) -> None:
    source_id, _ = await pair(signed_in, served_agent)
    r = await send(signed_in, "PATCH", f"{SOURCES}/{source_id}", {"enabled": False})
    assert r.status_code == 200, r.text
    r = await read_fingerprint(signed_in, source_id)
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/pin", r.json())
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is False


async def test_a_fingerprint_from_an_agent_that_does_not_answer(
    signed_in: AsyncClient, served_agent: ServedAgent
) -> None:
    source_id, _ = await add_host(signed_in, served_agent.port)
    await served_agent.stop()
    r = await read_fingerprint(signed_in, source_id)
    assert r.status_code == 422
    assert r.json() == {"detail": AGENT_UNREACHABLE}


# --- revoking -----------------------------------------------------------------------------------


async def test_revoking_tells_the_agent_and_removes_the_host(
    hub: FastAPI, hub_client: AsyncClient, engine: AsyncEngine, served_agent: ServedAgent
) -> None:
    source_id, token = await pair(hub_client, served_agent)
    assert source_id in hub.state.sources
    r = await send(hub_client, "POST", f"{HOSTS}/{source_id}/revoke")
    assert r.status_code == 200
    assert r.json() == {"agent_told": True}
    assert await listed(hub_client, source_id) is None
    assert await stored_host(engine, source_id) is None
    assert source_id not in hub.state.sources
    with pytest.raises(SourceUnreachable) as refused:
        await hello(ADDRESS, served_agent.port, served_agent.cert_pem, token)
    assert str(refused.value) == AGENT_REVOKED


async def test_revoking_a_host_whose_agent_is_stopped_still_removes_it(
    signed_in: AsyncClient, engine: AsyncEngine, served_agent: ServedAgent
) -> None:
    source_id, _ = await pair(signed_in, served_agent)
    await served_agent.stop()
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/revoke")
    assert r.status_code == 200
    assert r.json() == {"agent_told": False}
    assert await stored_host(engine, source_id) is None


async def test_revoking_a_waiting_host_removes_it(
    signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    source_id, _ = await add_host(signed_in, 7267)
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/revoke")
    assert r.json() == {"agent_told": False}
    assert await stored_host(engine, source_id) is None
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/revoke")
    assert r.status_code == 404


async def test_a_failure_to_tell_the_agent_is_logged_and_the_host_removed(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    served_agent: ServedAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    source_id, token = await pair(signed_in, served_agent)

    async def unloadable(*_: object) -> bool:
        # As a stored certificate that will not load would fail, outside the HTTP errors.
        raise ssl.SSLError("not a certificate")

    monkeypatch.setattr(hosts, "revoke", unloadable)
    with caplog.at_level(logging.WARNING, logger="panoptes"):
        r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/revoke")
    assert r.status_code == 200
    assert r.json() == {"agent_told": False}
    assert await stored_host(engine, source_id) is None
    [record] = [r for r in caplog.records if r.name.startswith("panoptes")]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == (
        f"Host {source_id} could not be told of its revocation (SSLError)."
    )
    assert token not in caplog.text and "not a certificate" not in caplog.text


async def test_a_paired_host_is_revoked_not_deleted(
    signed_in: AsyncClient, engine: AsyncEngine, served_agent: ServedAgent
) -> None:
    source_id, token = await pair(signed_in, served_agent)
    r = await send(signed_in, "DELETE", f"{SOURCES}/{source_id}")
    assert r.status_code == 409
    assert r.json() == {"detail": REVOKE_INSTEAD}
    assert await stored_host(engine, source_id) is not None
    # The agent still takes the token: nothing was revoked or removed.
    await hello(ADDRESS, served_agent.port, served_agent.cert_pem, token)


async def test_deleting_a_waiting_host_forgets_what_the_hub_held_for_it(
    app: FastAPI,
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    served_agent: ServedAgent,
) -> None:
    source_id, token = await add_host(signed_in, served_agent.port)
    await serve_with(served_agent, token)
    held = (await read_fingerprint(signed_in, source_id)).json()["fingerprint"]
    app.state.docker_apis[source_id] = "1.47"
    r = await send(signed_in, "DELETE", f"{SOURCES}/{source_id}")
    assert r.status_code == 204
    assert await stored_host(engine, source_id) is None
    assert app.state.pending_certificates.take(source_id, held, clock.now_ms) is None
    assert source_id not in app.state.docker_apis


# --- bounds -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "field", "sentence"),
    [
        ({"port": 7267}, "name", NEEDED),
        ({"name": "", "port": 7267}, "name", NAME),
        ({"name": "x" * 61, "port": 7267}, "name", NAME),
        ({"name": "media-box", "port": 0}, "port", PORT),
        ({"name": "media-box", "port": 65536}, "port", PORT),
        ({"name": "media-box", "port": "7267"}, "port", PORT),
        ({"name": "media-box", "port": True}, "port", PORT),
        ({"name": "media-box", "port": 7267, "secret-ish": 1}, UNKNOWN, NOT_USED_HERE),
    ],
)
async def test_an_add_out_of_bounds_names_the_field(
    signed_in: AsyncClient, engine: AsyncEngine, body: dict[str, object], field: str, sentence: str
) -> None:
    r = await send(signed_in, "POST", HOSTS, body)
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {field: sentence}}
    async with engine.connect() as conn:
        assert await store.agent_hosts(conn) == []
        assert (await conn.execute(sa.select(schema.sources))).first() is None


async def test_the_port_defaults_to_the_agents_own(signed_in: AsyncClient) -> None:
    r = await send(signed_in, "POST", HOSTS, {"name": "media-box"})
    assert r.status_code == 201
    assert '"7267:7267"' in r.json()["snippet"]


async def test_the_snippet_names_the_image_of_the_hubs_settings(
    settings: Settings, engine: AsyncEngine, account: Owner, clock: Clock
) -> None:
    built = settings.model_copy(update={"image": "ghcr.io/grovolis/panoptes:9.9.9"})
    app = create_app(built, engine, box=BOX, clock=clock)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await sign_in(client, account)).status_code == 200
        r = await send(client, "POST", HOSTS, {"name": "media-box"})
        assert r.status_code == 201
        assert "    image: ghcr.io/grovolis/panoptes:9.9.9\n" in r.json()["snippet"]
        r = await client.get(f"{HOSTS}/{r.json()['id']}/snippet")
        assert "    image: ghcr.io/grovolis/panoptes:9.9.9\n" in r.json()["snippet"]


@pytest.mark.parametrize(
    "address",
    [
        "https://host.example.org",
        "host.example.org/agent",
        "owner@host.example.org",
        "host.example.org:7267",
        "2001:db8::1",
        "[2001:db8::zz]",
        "",
        "a" * 254,
        ".".join(["a" * 63] * 3 + ["a" * 62]),
    ],
)
async def test_an_address_out_of_bounds_names_the_field_without_repeating_it(
    signed_in: AsyncClient, served_agent: ServedAgent, address: str
) -> None:
    source_id, _ = await add_host(signed_in, served_agent.port)
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/fingerprint", {"address": address})
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"address": ADDRESS_SENTENCE}}
    assert address == "" or address not in r.text


@pytest.mark.parametrize(
    "address", ["192.0.2.20", "host.example.org", "[2001:db8::1]", "a" * 63 + "." + "b" * 63]
)
async def test_an_address_in_bounds_is_tried(
    signed_in: AsyncClient, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    tried: list[tuple[str, int]] = []

    async def nothing_answers(host: str, port: int) -> str:
        tried.append((host, port))
        raise SourceUnreachable(AGENT_UNREACHABLE)

    monkeypatch.setattr("panoptes.api.hosts.read_certificate", nothing_answers)
    source_id, _ = await add_host(signed_in, 7300)
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/fingerprint", {"address": address})
    assert r.json() == {"detail": AGENT_UNREACHABLE}
    assert tried == [(address, 7300)]


@pytest.mark.parametrize(
    ("path", "body"),
    [("pin", {"fingerprint": 5}), ("pin", {}), ("fingerprint", {}), ("pin", {"fingerprint": "x"})],
)
async def test_a_pin_or_fingerprint_without_its_field(
    signed_in: AsyncClient, path: str, body: dict[str, object]
) -> None:
    source_id, _ = await add_host(signed_in, 7267)
    r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/{path}", body)
    assert r.status_code == 422
    assert set(r.json()["fields"]) == {"fingerprint" if path == "pin" else "address"}


async def test_the_host_routes_take_only_a_host(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    r = await send(
        signed_in,
        "POST",
        "/api/sources/home-assistant",
        {"name": "Home", "url": fake_home_assistant.base_url, "token": HA_TOKEN},
    )
    ha_id = r.json()["id"]
    for source_id in (ha_id, 999, "x"):
        for method, path, body in [
            ("GET", "snippet", None),
            ("POST", "fingerprint", {"address": ADDRESS}),
            ("POST", "pin", {"fingerprint": "SHA256:00"}),
            ("POST", "revoke", None),
        ]:
            r = await send(signed_in, method, f"{HOSTS}/{source_id}/{path}", body)
            assert r.status_code == 404, (source_id, path)
            assert r.json() == {"detail": NO_SUCH_HOST}
    assert await listed(signed_in, ha_id) is not None


# --- the source routes, for a host --------------------------------------------------------------


async def test_a_waiting_host_cannot_be_turned_on(signed_in: AsyncClient) -> None:
    source_id, _ = await add_host(signed_in, 7267)
    r = await send(signed_in, "PATCH", f"{SOURCES}/{source_id}", {"enabled": True})
    assert r.status_code == 409
    assert r.json() == {"detail": WAITING}
    assert (await listed(signed_in, source_id) or {})["enabled"] is False
    r = await send(signed_in, "PATCH", f"{SOURCES}/{source_id}", {"name": "zeus"})
    assert r.status_code == 200
    assert r.json()["name"] == "zeus"


async def test_a_host_takes_no_address_or_token_from_the_source_routes(
    signed_in: AsyncClient, served_agent: ServedAgent
) -> None:
    source_id, _ = await pair(signed_in, served_agent)
    r = await send(
        signed_in,
        "PATCH",
        f"{SOURCES}/{source_id}",
        {"url": "https://host.example.org", "token": "test-agent-token-not-real"},
    )
    assert r.status_code == 422
    assert r.json()["fields"] == {"url": HOST_FIXED, "token": HOST_FIXED}
    assert "test-agent-token-not-real" not in r.text
    r = await send(
        signed_in, "PUT", f"{SOURCES}/{source_id}/token", {"token": "test-agent-token-not-real"}
    )
    assert r.json() == {"detail": NO_TOKEN}
    r = await send(signed_in, "POST", f"{SOURCES}/{source_id}/test")
    assert r.json() == {"detail": NO_TEST}
    r = await send(signed_in, "PATCH", f"{SOURCES}/{source_id}", {"enabled": False})
    assert r.json()["enabled"] is False
    r = await send(signed_in, "PATCH", f"{SOURCES}/{source_id}", {"enabled": True})
    assert r.json()["enabled"] is True


# --- the certificates held for a pin ------------------------------------------------------------


@pytest.fixture
def certs(tmp_path: Path) -> list[str]:
    """Certificates of agents that are not running, more than a host holds."""
    return [
        load_or_create_identity(tmp_path / str(i))[1].read_text("ascii")
        for i in range(PendingCertificates.PER_HOST + 2)
    ]


def test_a_host_holds_only_its_latest_reads(certs: list[str]) -> None:
    pending = PendingCertificates()
    for i, cert in enumerate(certs):
        pending.hold(1, ADDRESS, cert, now_ms=i)
    held = [pending.take(1, fingerprint(cert), now_ms=len(certs)) for cert in certs]
    kept = PendingCertificates.PER_HOST
    assert held[:-kept] == [None] * (len(certs) - kept)
    assert held[-kept:] == [(ADDRESS, cert) for cert in certs[-kept:]]


def test_a_hold_runs_out_and_is_forgotten(certs: list[str]) -> None:
    pending = PendingCertificates()
    cert = certs[0]
    found = pending.hold(1, ADDRESS, cert, now_ms=0)
    assert found == fingerprint(cert)
    assert pending.take(1, found, now_ms=PendingCertificates.HOLD_MS) == (ADDRESS, cert)
    assert pending.take(1, found, now_ms=PendingCertificates.HOLD_MS + 1) is None
    pending.hold(1, ADDRESS, cert, now_ms=0)
    pending.hold(2, ADDRESS, cert, now_ms=0)
    pending.forget(1)
    assert pending.take(1, found, now_ms=0) is None
    assert pending.take(2, found, now_ms=0) == (ADDRESS, cert)


async def test_a_host_is_added_with_a_network_and_a_repin_keeps_it(
    signed_in: AsyncClient, served_agent: ServedAgent
) -> None:
    r = await send(
        signed_in, "POST", HOSTS, {"name": "db-1", "port": served_agent.port, "network": " Office "}
    )
    assert r.status_code == 201, r.text
    source_id, token = r.json()["id"], token_in(r.json()["snippet"])
    assert (await listed(signed_in, source_id) or {})["network"] == "Office"
    await serve_with(served_agent, token)
    for _ in range(2):
        r = await read_fingerprint(signed_in, source_id)
        r = await send(signed_in, "POST", f"{HOSTS}/{source_id}/pin", r.json())
        assert r.status_code == 200, r.text
        assert r.json()["network"] == "Office"
    assert (await listed(signed_in, source_id) or {})["network"] == "Office"


async def test_a_host_added_without_a_network_has_none(
    signed_in: AsyncClient, served_agent: ServedAgent
) -> None:
    source_id, _ = await add_host(signed_in, served_agent.port)
    assert (await listed(signed_in, source_id) or {})["network"] is None
    r = await send(signed_in, "POST", HOSTS, {"name": "db-2", "port": 7267, "network": None})
    assert r.status_code == 201, r.text
    assert (await listed(signed_in, r.json()["id"]) or {})["network"] is None


@pytest.mark.parametrize("network", ["x" * 61, 7, "Off\nice"])
async def test_a_bad_network_refuses_the_new_host_and_adds_nothing(
    signed_in: AsyncClient, engine: AsyncEngine, network: object
) -> None:
    r = await send(signed_in, "POST", HOSTS, {"name": "db-1", "network": network})
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"network": NETWORK}}
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(schema.sources))).all() == []


# --- one name for each host ---------------------------------------------------------------------


@pytest.mark.parametrize("name", ["media-box", "MEDIA-BOX", " media-box "])
async def test_adding_a_host_with_a_name_taken_is_refused(
    signed_in: AsyncClient, engine: AsyncEngine, unused_tcp_port: int, name: str
) -> None:
    await add_host(signed_in, unused_tcp_port)
    r = await send(signed_in, "POST", HOSTS, {"name": name, "port": unused_tcp_port})
    assert r.json() == {"detail": INVALID, "fields": {"name": NAME_TAKEN}}
    async with engine.connect() as conn:
        kinds = await conn.scalars(sa.select(schema.sources.c.kind))
        assert list(kinds) == [store.AGENT_KIND]


async def test_renaming_a_host_to_a_name_taken_is_refused(
    signed_in: AsyncClient, engine: AsyncEngine, unused_tcp_port: int
) -> None:
    await add_host(signed_in, unused_tcp_port)
    other, _ = await add_host(signed_in, unused_tcp_port, name="db-1")
    r = await send(signed_in, "PATCH", f"/api/sources/{other}", {"name": "Media-Box"})
    assert r.json() == {"detail": INVALID, "fields": {"name": NAME_TAKEN}}
    async with engine.connect() as conn:
        host = await store.host_config(conn, other)
    assert host is not None and host.name == "db-1"
