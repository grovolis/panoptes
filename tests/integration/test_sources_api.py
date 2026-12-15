import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.home_assistant import TOKEN, FakeHomeAssistant
from panoptes.api.app import create_app
from panoptes.api.sources import (
    ADDRESS_WITHOUT_IT,
    LOCAL_FIXED,
    LOCAL_KEPT,
    NAME,
    NAME_LOOKS_PRIVATE,
    NAME_TAKEN,
    NEEDED,
    NETWORK,
    NO_SUCH_SOURCE,
    NO_TEST,
    NO_TOKEN,
    NOT_USED_HERE,
    SWITCH,
    TYPE_TOKEN,
    UNKNOWN,
    URL,
    URL_WATCHED,
    WITHOUT_AN_ADDRESS,
)
from panoptes.api.sources import TOKEN as TOKEN_SENTENCE
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.sources.base import SourceUnreachable
from panoptes.sources.ha_client import (
    AUTH,
    BAD_RESPONSE,
    CONFIG_PART,
    LOGS_PART,
    UNREACHABLE,
    HaClient,
)
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.sources.local import TOKEN_UNREADABLE, URL_UNUSABLE
from panoptes.store import pipeline as store
from panoptes.store.secrets import get_secret
from seed import Seed

INVALID = "Some settings are not valid."
SOURCES = "/api/sources"
ADD = "/api/sources/home-assistant"
TRY = "/api/sources/home-assistant/test"
DAY_MS = 86_400_000
# Labels of the longest length a host allows, 288 characters in all.
LONG_HOST = ".".join(["a" * 63] * 4 + ["a" * 32])
OTHER_TOKEN = "test-ha-token-also-not-real"  # noqa: S105  (made up for the tests)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def send(client: AsyncClient, method: str, path: str, body: object = None) -> Response:
    headers = await csrf_headers(client)
    if body is None:
        return await client.request(method, path, headers=headers)
    return await client.request(method, path, json=body, headers=headers)


def new_source(fake: FakeHomeAssistant, **changes: object) -> dict[str, object]:
    return {"name": "Home", "url": fake.base_url, "token": TOKEN} | changes


async def add(client: AsyncClient, fake: FakeHomeAssistant, **changes: object) -> dict[str, Any]:
    r = await send(client, "POST", ADD, new_source(fake, **changes))
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


async def stored_source(engine: AsyncEngine, source_id: int) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(sa.select(schema.sources).where(schema.sources.c.id == source_id))
        ).first()


async def stored_token(engine: AsyncEngine, source_id: int) -> str | None:
    async with engine.connect() as conn:
        return await get_secret(conn, BOX, store.ha_token_name(source_id))


async def local_source(engine: AsyncEngine, clock: Clock) -> int:
    async with engine.begin() as conn:
        return await store.ensure_local_source(conn, None, clock.now_ms)


def seen_token(*texts: str) -> bool:
    return any(TOKEN in text or OTHER_TOKEN in text for text in texts)


@pytest.fixture
async def other_home_assistant() -> AsyncIterator[FakeHomeAssistant]:
    """A second instance, which takes only its own token."""
    fake = FakeHomeAssistant()
    fake.token = OTHER_TOKEN
    await fake.start()
    yield fake
    await fake.stop()


# --- listing ------------------------------------------------------------------------------------


async def test_the_list_holds_the_local_docker_and_home_assistant(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    docker_id = await local_source(engine, clock)
    async with engine.begin() as conn:
        ha_id = await store.add_home_assistant_source(
            conn, BOX, name="Home", url="http://192.0.2.10:8123", token=TOKEN, now_ms=clock.now_ms
        )
    r = await signed_in.get(SOURCES)
    assert r.status_code == 200
    by_id = {s["id"]: s for s in r.json()["sources"]}
    assert by_id[docker_id] == {
        "id": docker_id,
        "kind": "docker_local",
        "name": "local",
        "network": None,
        "enabled": True,
        "url": None,
        "token_set": None,
        "state": "not_read",
        "error": None,
        "first_read_ms": None,
        "host": None,
    }
    assert by_id[ha_id] == {
        "id": ha_id,
        "kind": "home_assistant",
        "name": "Home",
        "network": None,
        "enabled": True,
        "url": "http://192.0.2.10:8123",
        "token_set": True,
        "state": "not_read",
        "error": None,
        "first_read_ms": None,
        "host": None,
    }
    assert not seen_token(r.text)


async def test_the_pickers_list_each_source_with_its_streams_and_nothing_more(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    later = await seed.source("zeta", kind="home_assistant", first_read_ms=None)
    first = await seed.source("alpha")
    db = await seed.stream(first, "db")
    gone = await seed.stream(first, "old", gone=True)
    app = await seed.stream(first, "app")
    r = await signed_in.get(f"{SOURCES}/streams")
    assert r.status_code == 200
    assert r.json() == {
        "sources": [
            {
                "id": later,
                "name": "zeta",
                "kind": "home_assistant",
                "enabled": True,
                "first_read_ms": None,
                "streams": [],
            },
            {
                "id": first,
                "name": "alpha",
                "kind": "docker_local",
                "enabled": True,
                "first_read_ms": clock.now_ms - 10 * DAY_MS,
                "streams": [
                    {"id": app, "name": "app", "gone": False},
                    {"id": db, "name": "db", "gone": False},
                    {"id": gone, "name": "old", "gone": True},
                ],
            },
        ]
    }


async def test_the_pickers_list_gives_each_stream_its_lines_an_hour_when_asked(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    host = await seed.source("alpha")
    app = await seed.stream(host, "app")
    quiet = await seed.stream(host, "quiet")
    hour_ms = 3_600_000
    current = clock.now_ms - clock.now_ms % hour_ms
    for at, events in ((current, 40), (current - hour_ms, 120), (current - 2 * hour_ms, 999)):
        await seed.insert(
            schema.stream_hours, stream_id=app, hour_ms=at, events=events, candidates=0
        )
    r = await signed_in.get(f"{SOURCES}/streams?rates=1")
    assert r.status_code == 200
    # As the dashboard counts them: this clock hour, and the share of the one before that the
    # last sixty minutes still cover.
    covered = 1 - (clock.now_ms % hour_ms) / hour_ms
    assert r.json()["sources"][0]["streams"] == [
        {"id": app, "name": "app", "gone": False, "events_per_hour": 40 + round(120 * covered)},
        {"id": quiet, "name": "quiet", "gone": False, "events_per_hour": 0},
    ]
    for unasked in ("", "?rates=0"):
        plain = (await signed_in.get(f"{SOURCES}/streams{unasked}")).json()
        assert plain["sources"][0]["streams"][0] == {"id": app, "name": "app", "gone": False}
    refused = await signed_in.get(f"{SOURCES}/streams?rates=yes")
    assert refused.status_code == 422
    assert refused.json()["detail"] == "rates must be 0 or 1."


async def test_the_pickers_list_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get(f"{SOURCES}/streams")).status_code == 401


async def test_the_list_reports_each_state_as_the_dashboard_does(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        down = await store.add_home_assistant_source(
            conn, BOX, name="Down", url="http://192.0.2.10:8123", token=TOKEN, now_ms=1
        )
        off = await store.add_home_assistant_source(
            conn, BOX, name="Off", url="http://192.0.2.11:8123", token=TOKEN, now_ms=1
        )
        await store.mark_unreachable(conn, down, AUTH, clock.now_ms)
        await store.set_source_enabled(conn, off, False, clock.now_ms)
    found = {s["id"]: s for s in (await signed_in.get(SOURCES)).json()["sources"]}
    assert (found[down]["state"], found[down]["error"]) == ("unreachable", AUTH)
    assert (found[off]["state"], found[off]["enabled"]) == ("off", False)


# --- adding -------------------------------------------------------------------------------------


async def test_adding_tests_the_connection_and_starts_the_source_learning(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    body = await add(signed_in, fake_home_assistant)
    assert body["kind"] == "home_assistant"
    assert body["name"] == "Home"
    assert body["url"] == fake_home_assistant.base_url
    assert body["token_set"] is True
    assert body["first_read_ms"] is None
    row = await stored_source(engine, body["id"])
    assert row.config == {"url": fake_home_assistant.base_url}
    assert row.created_ms == clock.now_ms
    assert await stored_token(engine, body["id"]) == TOKEN
    # The test: get_config over the WebSocket, then the newest entry of the core log.
    assert [c["type"] for c in fake_home_assistant.commands] == ["get_config"]
    logs = [r for r in fake_home_assistant.requests if r.path == "/api/hassio/core/logs"]
    assert [(r.method, r.range) for r in logs] == [("GET", "entries=:-1:1")]
    assert {r.method for r in fake_home_assistant.requests} == {"GET"}


async def test_a_trailing_slash_is_removed_and_the_name_defaults(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    r = await send(
        signed_in, "POST", ADD, {"url": f"{fake_home_assistant.base_url}/", "token": TOKEN}
    )
    assert r.status_code == 201, r.text
    assert r.json()["url"] == fake_home_assistant.base_url
    assert r.json()["name"] == "Home Assistant"


async def test_the_api_allows_more_than_one_instance(
    signed_in: AsyncClient,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    first = await add(signed_in, fake_home_assistant)
    second = await add(signed_in, other_home_assistant, name="Cabin", token=OTHER_TOKEN)
    assert first["id"] != second["id"]
    listed = (await signed_in.get(SOURCES)).json()["sources"]
    assert [s["name"] for s in listed if s["kind"] == "home_assistant"] == ["Home", "Cabin"]


async def test_a_refused_token_is_not_added(
    signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.refuse_token = True
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant))
    assert r.status_code == 422
    assert r.json() == {"detail": f"{CONFIG_PART} {AUTH}", "part": "config"}
    async with engine.connect() as conn:
        assert await store.ha_source_urls(conn) == {}


async def test_a_log_the_token_cannot_read_is_reported_as_the_logs_part(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = fake_home_assistant._respond

    def no_supervisor(method: str, path: str, headers: dict[str, str]) -> Any:
        # As for a user who is not an administrator: the Supervisor's proxy refuses the token.
        if path.startswith("/api/hassio/"):
            return 401, "text/plain", b"401: Unauthorized", []
        return answer(method, path, headers)

    monkeypatch.setattr(fake_home_assistant, "_respond", no_supervisor)
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant))
    assert r.status_code == 422
    assert r.json() == {"detail": f"{LOGS_PART} {AUTH}", "part": "logs"}


async def test_a_log_that_is_not_there_is_an_answer_panoptes_cannot_read(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = fake_home_assistant._respond

    def no_core_log(method: str, path: str, headers: dict[str, str]) -> Any:
        if path == "/api/hassio/core/logs":
            return 404, "text/plain", b"404: Not Found", []
        return answer(method, path, headers)

    monkeypatch.setattr(fake_home_assistant, "_respond", no_core_log)
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant))
    assert r.json() == {"detail": f"{LOGS_PART} {BAD_RESPONSE}", "part": "logs"}


async def test_an_address_nothing_answers_is_unreachable(
    signed_in: AsyncClient, unused_tcp_port: int
) -> None:
    r = await send(
        signed_in, "POST", ADD, {"url": f"http://127.0.0.1:{unused_tcp_port}", "token": TOKEN}
    )
    assert r.status_code == 422
    assert r.json() == {"detail": f"{CONFIG_PART} {UNREACHABLE}", "part": "config"}


@pytest.mark.parametrize(
    "url",
    [
        "ftp://192.0.2.10",
        "ws://192.0.2.10:8123",
        "http://owner:secret@192.0.2.10:8123",
        "http://owner@192.0.2.10:8123",
        "http://192.0.2.10:8123/api",
        "http://192.0.2.10:8123//",
        "http://192.0.2.10:8123?x=1",
        "http://192.0.2.10:8123/?x=1",
        "http://192.0.2.10:8123#here",
        "http://192.0.2.10:99999",
        "http://[2001:db8::1",
        "http://",
        "192.0.2.10:8123",
        "http://exa mple.org",
        "http://exämple.org",
        "http://example.org;x",
        "http://example.org:8123;x",
        "http://-example.org",
        "http://[2001:db8::zz]:8123",
        "http://example.org:",
        "http://ha..x",
        "http://a-.b",
        "http://.example.org",
        "http://example.org.",
        f"https://{LONG_HOST}.orgs",
        "",
        8123,
        None,
    ],
)
async def test_an_address_outside_its_bounds_is_refused_without_a_test(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant, url: object
) -> None:
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant, url=url))
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"url": URL}}
    assert fake_home_assistant.requests == []


async def test_an_address_of_three_hundred_characters_is_taken(
    signed_in: AsyncClient, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def passes(url: str, token: str) -> None:
        return None

    monkeypatch.setattr("panoptes.api.sources.check_connection", passes)
    url = f"https://{LONG_HOST}.org"
    assert len(url) == 300
    r = await send(signed_in, "POST", ADD, {"url": url, "token": TOKEN})
    assert r.status_code == 201, r.text
    assert r.json()["url"] == url


@pytest.mark.parametrize(
    ("typed", "stored", "websocket"),
    [
        ("HTTPS://HA.Example.ORG:8123", "https://ha.example.org:8123", "wss://"),
        ("Https://ha.example.org/", "https://ha.example.org", "wss://"),
        ("HTTP://[2001:DB8::1]:8123", "http://[2001:db8::1]:8123", "ws://"),
    ],
)
async def test_the_scheme_and_host_are_stored_in_lower_case(
    signed_in: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    typed: str,
    stored: str,
    websocket: str,
) -> None:
    tested: list[str] = []

    async def passes(url: str, token: str) -> None:
        tested.append(url)

    monkeypatch.setattr("panoptes.api.sources.check_connection", passes)
    r = await send(signed_in, "POST", ADD, {"url": typed, "token": TOKEN})
    assert r.status_code == 201, r.text
    assert r.json()["url"] == stored
    assert tested == [stored]
    client = HaClient(stored, TOKEN)
    try:
        assert client._ws_url.startswith(websocket)
    finally:
        await client.aclose()


@pytest.mark.parametrize("typed", ["HTTPS://ha.example.org", "Https://ha.example.org:8123"])
async def test_the_client_takes_an_upper_case_https_for_a_secure_websocket(typed: str) -> None:
    # An address stored before the routes lower-cased it.
    client = HaClient(typed, TOKEN)
    try:
        assert client._ws_url.startswith("wss://")
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    "token",
    ["", "   ", "has a space", f"{TOKEN}é", "x" * 1001, 12, None, ["x"]],
)
async def test_a_token_outside_its_bounds_is_refused_without_repeating_it(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant, token: object
) -> None:
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant, token=token))
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"token": TOKEN_SENTENCE}}
    assert fake_home_assistant.requests == []


async def test_missing_fields_and_unknown_ones_are_named_without_their_values(
    signed_in: AsyncClient,
) -> None:
    r = await send(signed_in, "POST", ADD, {TOKEN: "x", "name": "Home"})
    assert r.status_code == 422
    assert r.json() == {
        "detail": INVALID,
        "fields": {UNKNOWN: NOT_USED_HERE, "url": NEEDED, "token": NEEDED},
    }
    assert not seen_token(r.text)


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("", NAME),
        ("  ", NAME),
        ("x" * 61, NAME),
        ("Home\nAssistant", NAME),
        (3, NAME),
        (f"Bearer {TOKEN}", NAME_LOOKS_PRIVATE),
    ],
)
async def test_a_name_outside_its_bounds_is_refused(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant, name: object, problem: str
) -> None:
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant, name=name))
    assert r.json() == {"detail": INVALID, "fields": {"name": problem}}
    assert not seen_token(r.text)


@pytest.mark.parametrize("body", ["[]", "not json", '"text"'])
async def test_a_body_that_is_not_an_object_is_refused(signed_in: AsyncClient, body: str) -> None:
    headers = await csrf_headers(signed_in) | {"content-type": "application/json"}
    r = await signed_in.post(ADD, content=body, headers=headers)
    assert r.status_code == 422
    assert r.json() == {"detail": "The request is not valid."}


# --- testing an address and a token before adding them ---------------------------------------


async def test_an_address_and_token_are_tested_without_saving_anything(
    signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    body = {"url": f"{fake_home_assistant.base_url}/", "token": TOKEN}
    r = await send(signed_in, "POST", TRY, body)
    assert r.status_code == 200
    assert r.json() == {"outcome": "passed", "part": None, "sentence": None}
    assert [c["type"] for c in fake_home_assistant.commands] == ["get_config"]
    fake_home_assistant.refuse_token = True
    r = await send(signed_in, "POST", TRY, body)
    assert r.json() == {"outcome": "failed", "part": "config", "sentence": f"{CONFIG_PART} {AUTH}"}
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(schema.sources))).first() is None
        assert (await conn.execute(sa.select(schema.secrets))).first() is None
    assert not seen_token(r.text)


@pytest.mark.parametrize(
    ("body", "fields"),
    [
        ({}, {"url": NEEDED, "token": NEEDED}),
        ({"url": "http://192.0.2.10/api", "token": TOKEN}, {"url": URL}),
        ({"url": "http://192.0.2.10", "token": f"{TOKEN} x"}, {"token": TOKEN_SENTENCE}),
        ({"url": "http://192.0.2.10", "token": TOKEN, "name": "Home"}, {UNKNOWN: NOT_USED_HERE}),
        ({"url": "http://192.0.2.10", TOKEN: TOKEN}, {UNKNOWN: NOT_USED_HERE, "token": NEEDED}),
    ],
)
async def test_a_trial_outside_its_bounds_is_refused_without_repeating_the_token(
    signed_in: AsyncClient,
    fake_home_assistant: FakeHomeAssistant,
    body: dict[str, object],
    fields: dict[str, str],
) -> None:
    r = await send(signed_in, "POST", TRY, body)
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": fields}
    assert not seen_token(r.text)


# --- changing -----------------------------------------------------------------------------------


async def test_a_home_assistant_source_is_renamed_turned_off_and_given_a_new_address(
    signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    r = await send(
        signed_in,
        "PATCH",
        f"{SOURCES}/{source_id}",
        {"name": " Cabin ", "enabled": False},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["name"], body["enabled"], body["url"], body["state"]) == (
        "Cabin",
        False,
        fake_home_assistant.base_url,
        "off",
    )


async def test_a_new_address_needs_the_token_in_the_same_request(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    r = await send(
        signed_in, "PATCH", f"{SOURCES}/{source_id}", {"url": other_home_assistant.base_url}
    )
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"token": ADDRESS_WITHOUT_IT}}
    # The stored token went nowhere new.
    assert other_home_assistant.requests == []
    assert (await stored_source(engine, source_id)).config == {"url": fake_home_assistant.base_url}
    r = await send(signed_in, "PATCH", f"{SOURCES}/{source_id}", {"token": OTHER_TOKEN})
    assert r.json() == {"detail": INVALID, "fields": {"token": WITHOUT_AN_ADDRESS}}
    assert await stored_token(engine, source_id) == TOKEN


async def test_a_new_address_and_token_are_tested_together_before_they_are_saved(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    before = len(fake_home_assistant.requests)
    # The old token is refused there, so the pair is not saved.
    r = await send(
        signed_in,
        "PATCH",
        f"{SOURCES}/{source_id}",
        {"name": "Cabin", "url": other_home_assistant.base_url, "token": TOKEN},
    )
    assert r.status_code == 422
    assert r.json() == {"detail": f"{CONFIG_PART} {AUTH}", "part": "config"}
    row = await stored_source(engine, source_id)
    assert (row.name, row.config) == ("Home", {"url": fake_home_assistant.base_url})
    r = await send(
        signed_in,
        "PATCH",
        f"{SOURCES}/{source_id}",
        {"name": "Cabin", "url": f"{other_home_assistant.base_url}/", "token": OTHER_TOKEN},
    )
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["url"]) == ("Cabin", other_home_assistant.base_url)
    assert await stored_token(engine, source_id) == OTHER_TOKEN
    assert [c["type"] for c in other_home_assistant.commands] == ["get_config"]
    # The stored test reads the stored pair, which is now the new one.
    r = await send(signed_in, "POST", f"{SOURCES}/{source_id}/test")
    assert r.json()["outcome"] == "passed"
    assert len(fake_home_assistant.requests) == before
    assert not seen_token(r.text)


async def test_a_new_address_with_a_bad_token_is_refused_without_a_test(
    signed_in: AsyncClient,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    r = await send(
        signed_in,
        "PATCH",
        f"{SOURCES}/{source_id}",
        {"url": other_home_assistant.base_url, "token": f"{OTHER_TOKEN} x"},
    )
    assert r.json() == {"detail": INVALID, "fields": {"token": TOKEN_SENTENCE}}
    assert other_home_assistant.requests == []
    assert not seen_token(r.text)


async def test_the_local_docker_can_be_turned_off_but_keeps_its_name(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    docker_id = await local_source(engine, clock)
    r = await send(signed_in, "PATCH", f"{SOURCES}/{docker_id}", {"enabled": False})
    assert r.status_code == 200
    assert (r.json()["enabled"], r.json()["state"]) == (False, "off")
    r = await send(
        signed_in,
        "PATCH",
        f"{SOURCES}/{docker_id}",
        {"name": "nas", "url": "http://192.0.2.1", "token": TOKEN},
    )
    assert r.status_code == 422
    assert r.json() == {
        "detail": INVALID,
        "fields": {"name": LOCAL_FIXED, "url": LOCAL_FIXED, "token": LOCAL_FIXED},
    }
    assert (await stored_source(engine, docker_id)).name == "local"


async def test_a_change_with_a_bad_value_changes_nothing(
    signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    r = await send(
        signed_in,
        "PATCH",
        f"{SOURCES}/{source_id}",
        {
            "name": "Cabin",
            "enabled": "no",
            "url": "http://192.0.2.20/api",
            "token": OTHER_TOKEN,
            TOKEN: 1,
        },
    )
    assert r.status_code == 422
    assert r.json() == {
        "detail": INVALID,
        "fields": {"enabled": SWITCH, "url": URL, UNKNOWN: NOT_USED_HERE},
    }
    row = await stored_source(engine, source_id)
    assert (row.name, row.enabled) == ("Home", True)


@pytest.mark.parametrize("path_id", ["999", "0", "x", "1.5"])
async def test_changing_a_source_that_is_not_there_is_404(
    signed_in: AsyncClient, path_id: str
) -> None:
    for method, path, body in [
        ("PATCH", f"{SOURCES}/{path_id}", {"enabled": False}),
        ("PUT", f"{SOURCES}/{path_id}/token", {"token": TOKEN}),
        ("POST", f"{SOURCES}/{path_id}/test", None),
        ("DELETE", f"{SOURCES}/{path_id}", None),
    ]:
        r = await send(signed_in, method, path, body)
        assert r.status_code == 404, (method, path)
        assert r.json() == {"detail": NO_SUCH_SOURCE}


# --- the token ----------------------------------------------------------------------------------


async def test_the_token_is_replaced_and_never_returned(
    signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    r = await send(signed_in, "PUT", f"{SOURCES}/{source_id}/token", {"token": f" {OTHER_TOKEN}\n"})
    assert r.status_code == 200
    assert r.json() == {"token_set": True}
    assert await stored_token(engine, source_id) == OTHER_TOKEN


@pytest.mark.parametrize(
    ("body", "fields"),
    [
        ({}, {"token": NEEDED}),
        ({"token": "has a space"}, {"token": TOKEN_SENTENCE}),
        ({"token": TOKEN, "url": "http://192.0.2.1"}, {UNKNOWN: NOT_USED_HERE}),
        ({"key": TOKEN}, {UNKNOWN: NOT_USED_HERE, "token": NEEDED}),
    ],
)
async def test_a_bad_token_is_refused_without_repeating_it(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    body: dict[str, object],
    fields: dict[str, str],
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    r = await send(signed_in, "PUT", f"{SOURCES}/{source_id}/token", body)
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": fields}
    assert not seen_token(r.text)
    assert await stored_token(engine, source_id) == TOKEN


async def test_the_local_docker_has_no_token_and_no_test(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    docker_id = await local_source(engine, clock)
    r = await send(signed_in, "PUT", f"{SOURCES}/{docker_id}/token", {"token": TOKEN})
    assert (r.status_code, r.json()) == (422, {"detail": NO_TOKEN})
    r = await send(signed_in, "POST", f"{SOURCES}/{docker_id}/test")
    assert (r.status_code, r.json()) == (422, {"detail": NO_TEST})


# --- the connection test ------------------------------------------------------------------------


async def test_the_stored_connection_is_tested(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    r = await send(signed_in, "POST", f"{SOURCES}/{source_id}/test")
    assert r.status_code == 200
    assert r.json() == {"outcome": "passed", "part": None, "sentence": None}
    fake_home_assistant.refuse_token = True
    r = await send(signed_in, "POST", f"{SOURCES}/{source_id}/test")
    assert r.json() == {"outcome": "failed", "part": "config", "sentence": f"{CONFIG_PART} {AUTH}"}


async def test_a_stored_token_or_address_that_cannot_be_used_fails_the_test(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        no_token = await store.add_home_assistant_source(
            conn, BOX, name="A", url="http://192.0.2.10:8123", token=TOKEN, now_ms=1
        )
        bad_url = await store.add_home_assistant_source(
            conn, BOX, name="B", url="http://192.0.2.10:8123", token=TOKEN, now_ms=1
        )
        await conn.execute(
            sa.delete(schema.secrets).where(schema.secrets.c.name == store.ha_token_name(no_token))
        )
        await conn.execute(
            sa.update(schema.sources)
            .where(schema.sources.c.id == bad_url)
            .values(config={"url": "http://192.0.2.10/path"})
        )
    r = await send(signed_in, "POST", f"{SOURCES}/{no_token}/test")
    assert r.json() == {"outcome": "failed", "part": "token", "sentence": TOKEN_UNREADABLE}
    r = await send(signed_in, "POST", f"{SOURCES}/{bad_url}/test")
    assert r.json() == {"outcome": "failed", "part": "url", "sentence": URL_UNUSABLE}
    listed = {s["id"]: s for s in (await signed_in.get(SOURCES)).json()["sources"]}
    assert listed[no_token]["token_set"] is False
    assert listed[bad_url]["url"] == "http://192.0.2.10/path"


# --- removing -----------------------------------------------------------------------------------


async def test_removing_takes_the_source_and_its_token(
    signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    source_id = (await add(signed_in, fake_home_assistant))["id"]
    r = await send(signed_in, "DELETE", f"{SOURCES}/{source_id}")
    assert r.status_code == 204
    assert await stored_source(engine, source_id) is None
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(schema.secrets))).first() is None
    assert (await send(signed_in, "DELETE", f"{SOURCES}/{source_id}")).status_code == 404


async def test_the_local_docker_cannot_be_removed(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    docker_id = await local_source(engine, clock)
    r = await send(signed_in, "DELETE", f"{SOURCES}/{docker_id}")
    assert (r.status_code, r.json()) == (409, {"detail": LOCAL_KEPT})
    assert await stored_source(engine, docker_id) is not None


# --- the token stays out of sight ---------------------------------------------------------------


async def test_the_token_is_in_no_body_and_no_log_record(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    caplog: pytest.LogCaptureFixture,
    unused_tcp_port: int,
) -> None:
    bodies: list[str] = []
    with caplog.at_level(logging.DEBUG):
        r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant))
        bodies.append(r.text)
        source_id = r.json()["id"]
        for method, path, body in [
            ("GET", SOURCES, None),
            ("PUT", f"{SOURCES}/{source_id}/token", {"token": OTHER_TOKEN}),
            ("PUT", f"{SOURCES}/{source_id}/token", {"token": f"{OTHER_TOKEN} x"}),
            ("POST", f"{SOURCES}/{source_id}/test", None),
            (
                "PATCH",
                f"{SOURCES}/{source_id}",
                {"url": f"http://127.0.0.1:{unused_tcp_port}", "token": OTHER_TOKEN},
            ),
            ("PATCH", f"{SOURCES}/{source_id}", {"url": "http://192.0.2.10:8123"}),
            ("POST", TRY, {"url": fake_home_assistant.base_url, "token": TOKEN}),
            ("POST", TRY, {"url": fake_home_assistant.base_url, "token": f"{TOKEN} x"}),
            ("POST", f"{SOURCES}/{source_id}/test", None),
            ("POST", ADD, new_source(fake_home_assistant, url="http://192.0.2.10/x")),
            ("POST", ADD, {"url": f"http://127.0.0.1:{unused_tcp_port}", "token": TOKEN}),
            ("PATCH", f"{SOURCES}/{source_id}", {"name": f"Bearer {TOKEN}"}),
        ]:
            bodies.append((await send(signed_in, method, path, body)).text)
        fake_home_assistant.refuse_token = True
        bodies.append((await send(signed_in, "POST", ADD, new_source(fake_home_assistant))).text)
    assert not seen_token(*bodies, caplog.text)
    async with engine.connect() as conn:
        stored = (await conn.execute(sa.select(schema.sources))).all()
    assert not seen_token(*(str(row) for row in stored))


# --- a change applies without a restart ---------------------------------------------------------


@pytest.fixture
async def hub(settings: Settings, engine: AsyncEngine, clock: Clock) -> AsyncIterator[FastAPI]:
    """The hub with its lifespan running, its first pass over, and no Docker to watch."""
    app = create_app(settings, engine, box=BOX, clock=clock)
    async with app.router.lifespan_context(app):
        await first_pass_over(engine)
        yield app


async def first_pass_over(engine: AsyncEngine) -> None:
    async with asyncio.timeout(10):
        while True:
            async with engine.connect() as conn:
                if (await conn.execute(sa.select(schema.runs.c.id))).first() is not None:
                    return
            await asyncio.sleep(0.01)


@pytest.fixture
async def hub_client(hub: FastAPI, account: Owner) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=hub), base_url="http://test") as client:
        assert (await sign_in(client, account)).status_code == 200
        yield client


async def test_each_change_applies_to_the_open_sources_at_once(
    hub: FastAPI,
    hub_client: AsyncClient,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    opened = hub.state.sources
    # The schedule reads the same mapping.
    assert opened is hub.state.live_sources.opened
    source_id = (await add(hub_client, fake_home_assistant))["id"]
    first = opened[source_id]
    assert isinstance(first, HomeAssistantSource)

    await send(hub_client, "PATCH", f"{SOURCES}/{source_id}", {"name": "Cabin"})
    assert opened[source_id] is first

    await send(hub_client, "PATCH", f"{SOURCES}/{source_id}", {"enabled": False})
    assert source_id not in opened
    assert first._client._http.is_closed
    # The logs view may still hold a source closed under it, which then reads as unreachable.
    with pytest.raises(SourceUnreachable) as raised:
        await first.read_logs("core", since_ns=0, until_ns=None, tail=10, max_line_bytes=1024)
    assert str(raised.value) == UNREACHABLE

    await send(hub_client, "PATCH", f"{SOURCES}/{source_id}", {"enabled": True})
    second = opened[source_id]
    assert isinstance(second, HomeAssistantSource)

    await send(hub_client, "PUT", f"{SOURCES}/{source_id}/token", {"token": OTHER_TOKEN})
    third = opened[source_id]
    assert isinstance(third, HomeAssistantSource)
    assert third is not second and second._client._http.is_closed
    assert third._client._token == OTHER_TOKEN

    other_home_assistant.token = TOKEN
    r = await send(
        hub_client,
        "PATCH",
        f"{SOURCES}/{source_id}",
        {"url": other_home_assistant.base_url, "token": TOKEN},
    )
    assert r.status_code == 200, r.text
    fourth = opened[source_id]
    assert isinstance(fourth, HomeAssistantSource)
    assert fourth is not third
    assert str(fourth._client._http.base_url) == other_home_assistant.base_url

    await send(hub_client, "DELETE", f"{SOURCES}/{source_id}")
    assert source_id not in opened
    assert fourth._client._http.is_closed


async def test_an_added_source_is_read_by_the_next_pass(
    hub: FastAPI,
    hub_client: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    source_id = (await add(hub_client, fake_home_assistant))["id"]
    # The schedule's own pass, as its next tick would run it.
    await hub.state.scheduler._run(engine, hub.state.sources)
    async with engine.connect() as conn:
        keys = (
            await conn.execute(
                sa.select(schema.streams.c.key).where(schema.streams.c.source_id == source_id)
            )
        ).scalars()
        assert {"core", "supervisor", "host"} <= set(keys)


# --- the network label --------------------------------------------------------------------------


async def test_a_network_is_stored_trimmed_and_returned_for_every_kind_of_source(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    docker_id = await local_source(engine, clock)
    ha_id = (await add(signed_in, fake_home_assistant))["id"]
    async with engine.begin() as conn:
        host_id, _ = await store.add_pending_host(conn, BOX, "db-1", 7267, clock.now_ms)
    for source_id in (docker_id, ha_id, host_id):
        r = await send(signed_in, "PATCH", f"{SOURCES}/{source_id}", {"network": "  Office "})
        assert r.status_code == 200, r.text
        assert r.json()["network"] == "Office"
        assert (await stored_source(engine, source_id)).network == "Office"
    listed = {s["id"]: s["network"] for s in (await signed_in.get(SOURCES)).json()["sources"]}
    assert listed == {docker_id: "Office", ha_id: "Office", host_id: "Office"}


@pytest.mark.parametrize("cleared", ["", "   ", None])
async def test_an_empty_or_null_network_clears_it(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    cleared: str | None,
) -> None:
    docker_id = await local_source(engine, clock)
    await send(signed_in, "PATCH", f"{SOURCES}/{docker_id}", {"network": "Warehouse"})
    r = await send(signed_in, "PATCH", f"{SOURCES}/{docker_id}", {"network": cleared})
    assert r.status_code == 200, r.text
    assert r.json()["network"] is None
    assert (await stored_source(engine, docker_id)).network is None


@pytest.mark.parametrize("bad", ["x" * 61, 7, True, ["Office"], "Off\x00ice", "Off\nice"])
async def test_a_network_outside_its_bounds_is_refused_and_nothing_changes(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock, bad: object
) -> None:
    docker_id = await local_source(engine, clock)
    await send(signed_in, "PATCH", f"{SOURCES}/{docker_id}", {"network": "Office"})
    r = await send(signed_in, "PATCH", f"{SOURCES}/{docker_id}", {"network": bad, "enabled": False})
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"network": NETWORK}}
    row = await stored_source(engine, docker_id)
    assert (row.network, row.enabled) == ("Office", True)


async def test_a_network_of_sixty_characters_is_taken(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    docker_id = await local_source(engine, clock)
    r = await send(signed_in, "PATCH", f"{SOURCES}/{docker_id}", {"network": "n" * 60})
    assert r.status_code == 200, r.text
    assert r.json()["network"] == "n" * 60


async def test_a_network_that_looks_like_a_secret_or_an_address_is_refused(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    docker_id = await local_source(engine, clock)
    for pasted in (f"Bearer {TOKEN}", "https://user:pass@example.org"):
        r = await send(signed_in, "PATCH", f"{SOURCES}/{docker_id}", {"network": pasted})
        assert r.status_code == 422
        assert r.json() == {"detail": INVALID, "fields": {"network": NAME_LOOKS_PRIVATE}}
        assert pasted not in r.text
    assert (await stored_source(engine, docker_id)).network is None


async def test_the_network_does_not_open_the_other_fields_of_the_local_docker(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    docker_id = await local_source(engine, clock)
    r = await send(
        signed_in, "PATCH", f"{SOURCES}/{docker_id}", {"network": "Office", "name": "nas"}
    )
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"name": LOCAL_FIXED}}
    assert (await stored_source(engine, docker_id)).network is None


async def test_a_network_change_alone_does_not_reopen_the_source(
    hub: FastAPI, hub_client: AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    source_id = (await add(hub_client, fake_home_assistant))["id"]
    opened = hub.state.sources
    first = opened[source_id]
    changed: list[int] = []
    live = hub.state.live_sources
    original = live.changed

    async def watched(found_id: int) -> None:
        changed.append(found_id)
        await original(found_id)

    live.changed = watched
    r = await send(hub_client, "PATCH", f"{SOURCES}/{source_id}", {"network": "Office"})
    assert r.status_code == 200, r.text
    assert changed == [] and opened[source_id] is first
    r = await send(
        hub_client, "PATCH", f"{SOURCES}/{source_id}", {"network": "Warehouse", "enabled": False}
    )
    assert r.status_code == 200, r.text
    assert changed == [source_id]


async def test_home_assistant_is_added_with_a_network(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    body = await add(signed_in, fake_home_assistant, name="ha-frontdesk", network=" Office ")
    assert body["network"] == "Office"
    assert (await stored_source(engine, body["id"])).network == "Office"
    plain = await add(signed_in, other_home_assistant, token=OTHER_TOKEN, network=None)
    assert plain["network"] is None


async def test_a_bad_network_refuses_the_add_before_any_test(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant, network="n" * 61))
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"network": NETWORK}}
    assert fake_home_assistant.commands == []


async def _restored_home_assistant(engine: AsyncEngine, clock: Clock, url: str) -> int:
    async with engine.begin() as conn:
        return await store.add_restored_source(
            conn,
            BOX,
            kind=store.HA_KIND,
            name="Home",
            network=None,
            config={"url": url},
            restore_enabled=True,
            now_ms=clock.now_ms,
        )


async def test_enable_home_assistant_without_token_refused(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    source_id = await _restored_home_assistant(engine, clock, "http://192.0.2.30:8123")
    r = await send(signed_in, "PATCH", f"{SOURCES}/{source_id}", {"enabled": True, "name": "Den"})
    assert r.status_code == 409
    assert r.json()["detail"] == TYPE_TOKEN == "Type its token to turn it on."
    row = await stored_source(engine, source_id)
    assert (row.enabled, row.name, row.restore_enabled) == (False, "Home", True)


async def test_a_restored_home_assistant_turns_on_with_its_token(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    source_id = await _restored_home_assistant(engine, clock, fake_home_assistant.base_url)
    r = await send(signed_in, "PUT", f"{SOURCES}/{source_id}/token", {"token": TOKEN})
    assert r.status_code == 200, r.text
    [listed] = [s for s in (await signed_in.get(SOURCES)).json()["sources"] if s["id"] == source_id]
    assert (listed["enabled"], listed["token_set"]) == (True, True)
    row = await stored_source(engine, source_id)
    assert (row.enabled, row.restore_enabled) == (True, None)


async def test_an_address_and_token_typed_with_enabled_false_keep_it_off(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    source_id = await _restored_home_assistant(engine, clock, "http://192.0.2.30:8123")
    r = await send(
        signed_in,
        "PATCH",
        f"{SOURCES}/{source_id}",
        {"url": fake_home_assistant.base_url, "token": TOKEN, "enabled": False},
    )
    assert r.status_code == 200, r.text
    # What the owner asked for in the same request wins over what the file said.
    row = await stored_source(engine, source_id)
    assert (row.enabled, row.restore_enabled) == (False, None)


# --- one name for each host, one address for each instance ------------------------------------


@pytest.mark.parametrize("name", ["Home", "home", "  HOME  "])
async def test_a_name_another_host_has_is_refused_before_the_test(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
    name: str,
) -> None:
    await add(signed_in, fake_home_assistant)
    body = new_source(other_home_assistant, name=name, token=OTHER_TOKEN)
    r = await send(signed_in, "POST", ADD, body)
    assert r.json() == {"detail": INVALID, "fields": {"name": NAME_TAKEN}}
    assert other_home_assistant.requests == [] and other_home_assistant.commands == []
    async with engine.connect() as conn:
        assert len(await store.ha_source_urls(conn)) == 1
    assert NAME_TAKEN == "Another host has this name."


async def test_a_name_left_empty_is_refused_once_home_assistant_is_taken(
    signed_in: AsyncClient,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    await add(signed_in, fake_home_assistant, name="Home Assistant")
    body = {"url": other_home_assistant.base_url, "token": OTHER_TOKEN}
    r = await send(signed_in, "POST", ADD, body)
    assert r.json() == {"detail": INVALID, "fields": {"name": NAME_TAKEN}}


async def test_a_name_a_docker_host_has_is_refused(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    async with engine.begin() as conn:
        await store.add_pending_host(conn, BOX, "Garage", 7267, clock.now_ms)
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant, name="garage"))
    assert r.json() == {"detail": INVALID, "fields": {"name": NAME_TAKEN}}


async def test_two_adds_of_one_name_at_once_add_one(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    first, second = await asyncio.gather(
        send(signed_in, "POST", ADD, new_source(fake_home_assistant, name="Cabin")),
        send(
            signed_in,
            "POST",
            ADD,
            new_source(other_home_assistant, name="Cabin", token=OTHER_TOKEN),
        ),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 422]
    refusal = first if first.status_code == 422 else second
    assert refusal.json() == {"detail": INVALID, "fields": {"name": NAME_TAKEN}}
    async with engine.connect() as conn:
        assert len(await store.ha_source_urls(conn)) == 1


async def test_renaming_to_another_hosts_name_is_refused(
    signed_in: AsyncClient,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
    engine: AsyncEngine,
) -> None:
    await add(signed_in, fake_home_assistant)
    cabin = await add(signed_in, other_home_assistant, name="Cabin", token=OTHER_TOKEN)
    r = await send(signed_in, "PATCH", f"{SOURCES}/{cabin['id']}", {"name": " home "})
    assert r.json() == {"detail": INVALID, "fields": {"name": NAME_TAKEN}}
    assert (await stored_source(engine, cabin["id"])).name == "Cabin"


async def test_a_refused_rename_changes_nothing_else_in_the_request(
    signed_in: AsyncClient,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
    engine: AsyncEngine,
) -> None:
    await add(signed_in, fake_home_assistant)
    cabin = await add(signed_in, other_home_assistant, name="Cabin", token=OTHER_TOKEN)
    changes = {"name": "Home", "network": "Lake"}
    r = await send(signed_in, "PATCH", f"{SOURCES}/{cabin['id']}", changes)
    assert r.status_code == 422
    assert (await stored_source(engine, cabin["id"])).network is None


@pytest.mark.parametrize("name", ["Home", "home", "HOME "])
async def test_a_source_may_keep_its_own_name_in_any_case(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant, engine: AsyncEngine, name: str
) -> None:
    home = await add(signed_in, fake_home_assistant)
    r = await send(signed_in, "PATCH", f"{SOURCES}/{home['id']}", {"name": name})
    assert r.status_code == 200, r.text
    assert (await stored_source(engine, home["id"])).name == name.strip()


@pytest.mark.parametrize("written", ["{url}", "{url}/", "{upper}"])
async def test_an_address_already_watched_is_refused_before_the_test(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    written: str,
) -> None:
    await add(signed_in, fake_home_assistant)
    seen = len(fake_home_assistant.requests), len(fake_home_assistant.commands)
    url = fake_home_assistant.base_url
    again = written.format(url=url, upper=url.replace("http://127.0.0.1", "HTTP://127.0.0.1"))
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant, name="Again", url=again))
    assert r.json() == {"detail": INVALID, "fields": {"url": URL_WATCHED}}
    assert (len(fake_home_assistant.requests), len(fake_home_assistant.commands)) == seen
    async with engine.connect() as conn:
        assert len(await store.ha_source_urls(conn)) == 1
    assert URL_WATCHED == "Home Assistant at this address is already watched."


async def test_a_name_and_an_address_both_taken_are_both_said(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    await add(signed_in, fake_home_assistant)
    r = await send(signed_in, "POST", ADD, new_source(fake_home_assistant))
    assert r.json() == {"detail": INVALID, "fields": {"name": NAME_TAKEN, "url": URL_WATCHED}}


async def test_moving_to_another_instances_address_is_refused(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    other_home_assistant: FakeHomeAssistant,
) -> None:
    await add(signed_in, fake_home_assistant)
    cabin = await add(signed_in, other_home_assistant, name="Cabin", token=OTHER_TOKEN)
    changes = {"url": fake_home_assistant.base_url, "token": TOKEN}
    r = await send(signed_in, "PATCH", f"{SOURCES}/{cabin['id']}", changes)
    assert r.json() == {"detail": INVALID, "fields": {"url": URL_WATCHED}}
    row = await stored_source(engine, cabin["id"])
    assert row.config == {"url": other_home_assistant.base_url}


async def test_a_source_may_be_given_its_own_address_again(
    signed_in: AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    home = await add(signed_in, fake_home_assistant)
    changes = {"url": fake_home_assistant.base_url + "/", "token": TOKEN}
    r = await send(signed_in, "PATCH", f"{SOURCES}/{home['id']}", changes)
    assert r.status_code == 200, r.text
