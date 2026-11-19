"""The heartbeat over the network, and its routes: one plain GET, its failures, and its address
kept out of every log record and body."""

import asyncio
import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from fakes.notify import FakeWebhook, free_port
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.notify import heartbeat
from panoptes.notify.heartbeat import SENTENCES, ping
from panoptes.notify.notices import raise_notices
from panoptes.store.heartbeat import SECRET, HeartbeatState, read_state, record_ping, store_url
from panoptes.store.notify import Assignment, add_channel
from panoptes.store.secrets import has_secret, put_secret

SECRET_PART = "test-heartbeat-not-real"  # noqa: S105  (made up for the tests)
ROUTE = "/api/settings/heartbeat"
ADDRESS = (
    "The address must be an http or https address with no user name or password, at most "
    "2000 characters."
)


def address(fake: FakeWebhook) -> str:
    return f"http://127.0.0.1:{fake.port}/ping/{SECRET_PART}?status=up"


@pytest.fixture
def short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heartbeat, "TIMEOUT_SECONDS", 0.2)


@pytest.fixture
def everything_logged(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    caplog.set_level(logging.DEBUG)
    yield caplog


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def send(client: AsyncClient, method: str, path: str, body: object = None) -> Response:
    headers = await csrf_headers(client)
    if body is None:
        return await client.request(method, path, headers=headers)
    return await client.request(method, path, json=body, headers=headers)


async def test_ping_is_one_get_with_no_body_and_only_a_user_agent(
    fake_webhook: FakeWebhook, everything_logged: pytest.LogCaptureFixture
) -> None:
    assert await ping(address(fake_webhook)) is None
    # httpcore's trace names the host, which can be part of what the owner keeps secret.
    assert not [r for r in everything_logged.records if r.name.startswith("httpcore")]
    [pinged] = fake_webhook.pings
    assert pinged.path == f"/ping/{SECRET_PART}" and pinged.query == "status=up"
    assert pinged.body == b""
    assert pinged.headers == {"host": f"127.0.0.1:{fake_webhook.port}", "user-agent": "Panoptes"}
    assert fake_webhook.posts == []


async def test_redirect_is_a_failure_and_not_followed(fake_webhook: FakeWebhook) -> None:
    fake_webhook.answer(302)
    assert await ping(address(fake_webhook)) == "redirect"
    assert len(fake_webhook.pings) == 1


async def test_an_error_status_is_a_failure(fake_webhook: FakeWebhook) -> None:
    fake_webhook.answer(500, 404)
    assert await ping(address(fake_webhook)) == "status"
    assert await ping(address(fake_webhook)) == "status"


async def test_timeout_is_a_failure(fake_webhook: FakeWebhook, short_timeout: None) -> None:
    fake_webhook.delay = 11
    assert await ping(address(fake_webhook)) == "timeout"
    assert len(fake_webhook.pings) == 1


async def test_a_refused_port_is_unreachable() -> None:
    assert await ping(f"http://127.0.0.1:{free_port()}/ping/{SECRET_PART}") == "unreachable"


async def test_url_secret_in_no_log_record_or_body(
    fake_webhook: FakeWebhook,
    signed_in: AsyncClient,
    engine: AsyncEngine,
    settings: Settings,
    everything_logged: pytest.LogCaptureFixture,
    short_timeout: None,
) -> None:
    bodies: list[str] = []
    stored = await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})
    assert stored.status_code == 200
    bodies.append(stored.text)
    fake_webhook.answer(200, 500)
    for _ in range(2):
        bodies.append((await send(signed_in, "POST", f"{ROUTE}/test")).text)
    fake_webhook.delay = 11
    bodies.append((await send(signed_in, "POST", f"{ROUTE}/test")).text)
    fake_webhook.delay = 0
    refused = f"http://127.0.0.1:{free_port()}/ping/{SECRET_PART}"
    assert (await send(signed_in, "PUT", ROUTE, {"url": refused})).status_code == 200
    bodies.append((await send(signed_in, "POST", f"{ROUTE}/test")).text)
    bodies.append((await signed_in.get(ROUTE)).text)
    bodies.append((await signed_in.get("/api/dashboard")).text)
    bodies.append((await signed_in.get("/api/diagnostics")).text)
    bad = await send(signed_in, "PUT", ROUTE, {"url": f"ftp://127.0.0.1/{SECRET_PART}"})
    assert bad.status_code == 422 and bad.json() == {"detail": ADDRESS}
    bodies.append(bad.text)
    assert len(fake_webhook.pings) == 3
    assert [json.loads(b).get("problem") for b in bodies[1:4]] == [
        None,
        SENTENCES["status"],
        SENTENCES["timeout"],
    ]
    assert json.loads(bodies[4])["problem"] == SENTENCES["unreachable"]
    for body in bodies:
        assert SECRET_PART not in body
    assert SECRET_PART not in everything_logged.text
    # Sealed, so that not even the database file holds it in the clear.
    with closing(sqlite3.connect(settings.database_path)) as db:
        dumped = "\n".join(db.iterdump())
    assert SECRET_PART not in dumped


async def test_put_then_get_says_a_url_is_set_and_never_gives_it(
    signed_in: AsyncClient, fake_webhook: FakeWebhook
) -> None:
    before = (await signed_in.get(ROUTE)).json()
    assert before == {
        "url_set": False,
        "last_ms": None,
        "ok": None,
        "problem": None,
        "failing_since_ms": None,
    }
    assert (await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})).status_code == 200
    after = (await signed_in.get(ROUTE)).json()
    assert after == before | {"url_set": True}


@pytest.mark.parametrize(
    "body",
    [
        {"url": "https://user:pw@hc.example.org/ping"},
        {"url": 5},
        {},
        {"url": "https://hc.example.org/ping", "other": 1},
    ],
)
async def test_put_refuses_without_repeating_the_body(
    signed_in: AsyncClient, body: dict[str, object]
) -> None:
    refused = await send(signed_in, "PUT", ROUTE, body)
    assert refused.status_code == 422
    assert "hc.example.org" not in refused.text and "pw" not in refused.text
    assert (await signed_in.get(ROUTE)).json()["url_set"] is False


async def test_put_refuses_a_body_that_is_not_json(signed_in: AsyncClient) -> None:
    headers = await csrf_headers(signed_in) | {"Content-Type": "application/json"}
    refused = await signed_in.put(ROUTE, content=b"{not json", headers=headers)
    assert refused.status_code == 422


async def test_delete_clears_the_url_and_its_state(
    signed_in: AsyncClient, fake_webhook: FakeWebhook, engine: AsyncEngine
) -> None:
    await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})
    fake_webhook.answer(500)
    await send(signed_in, "POST", f"{ROUTE}/test")
    assert (await send(signed_in, "DELETE", ROUTE)).status_code == 204
    assert (await signed_in.get(ROUTE)).json()["url_set"] is False
    async with engine.connect() as conn:
        assert await read_state(conn) == HeartbeatState()
        assert not await has_secret(conn, SECRET)


async def test_a_new_url_starts_a_new_record(
    signed_in: AsyncClient, fake_webhook: FakeWebhook, engine: AsyncEngine
) -> None:
    await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})
    async with engine.begin() as conn:
        await record_ping(conn, 1, "status")
    await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})
    assert (await signed_in.get(ROUTE)).json()["last_ms"] is None


async def test_test_returns_ok_and_is_recorded(
    signed_in: AsyncClient, fake_webhook: FakeWebhook, clock: Clock
) -> None:
    await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})
    tested = await send(signed_in, "POST", f"{ROUTE}/test")
    assert tested.status_code == 200 and tested.json() == {"ok": True, "problem": None}
    read = (await signed_in.get(ROUTE)).json()
    assert read["last_ms"] == clock.now_ms and read["ok"] is True
    fake_webhook.answer(500, 500, 500)
    for _ in range(3):
        await send(signed_in, "POST", f"{ROUTE}/test")
    read = (await signed_in.get(ROUTE)).json()
    assert read["ok"] is False and read["problem"] == SENTENCES["status"]


async def test_failed_test_pings_raise_no_notice(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    box: SecretBox,
    fake_webhook: FakeWebhook,
    clock: Clock,
) -> None:
    async with engine.begin() as conn:
        await add_channel(
            conn,
            box,
            name="Phone",
            kind="apprise",
            assignment=Assignment(False, False, True),
            url="json://example.org/hook",
            now_ms=clock.now_ms,
        )
    await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})
    fake_webhook.answer(500, 500, 500)
    for _ in range(3):
        assert (await send(signed_in, "POST", f"{ROUTE}/test")).json()["ok"] is False
    async with engine.connect() as conn:
        recorded = await read_state(conn)
    # Shown as tested, but only a pass's ping counts towards the notice.
    assert (recorded.last_ms, recorded.ok, recorded.problem) == (clock.now_ms, False, "status")
    assert (recorded.failures, recorded.failing_since_ms) == (0, None)
    assert await raise_notices(engine, clock.now_ms) == 0


async def test_a_test_ping_leaves_a_passes_streak_as_it_was(
    signed_in: AsyncClient, engine: AsyncEngine, fake_webhook: FakeWebhook, clock: Clock
) -> None:
    await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})
    async with engine.begin() as conn:
        await record_ping(conn, clock.now_ms - 60_000, "timeout")
        await record_ping(conn, clock.now_ms - 30_000, "timeout")
    assert (await send(signed_in, "POST", f"{ROUTE}/test")).json()["ok"] is True
    async with engine.connect() as conn:
        recorded = await read_state(conn)
    assert (recorded.last_ms, recorded.ok, recorded.problem) == (clock.now_ms, True, None)
    assert (recorded.failures, recorded.failing_since_ms) == (2, clock.now_ms - 60_000)


async def test_test_without_a_url(signed_in: AsyncClient) -> None:
    refused = await send(signed_in, "POST", f"{ROUTE}/test")
    assert refused.status_code == 409 and refused.json() == {
        "detail": "No heartbeat address is set."
    }


async def test_test_with_a_url_this_key_cannot_open(
    signed_in: AsyncClient, engine: AsyncEngine, fake_webhook: FakeWebhook
) -> None:
    # Sealed under another key, as after the secret key was changed.
    async with engine.begin() as conn:
        await put_secret(conn, SecretBox(bytes(32)), SECRET, address(fake_webhook), 1)
    refused = await send(signed_in, "POST", f"{ROUTE}/test")
    assert refused.status_code == 409
    assert "Enter it again" in refused.json()["detail"]
    assert fake_webhook.pings == []


async def test_dashboard_and_diagnostics_carry_the_heartbeat(
    signed_in: AsyncClient, engine: AsyncEngine, fake_webhook: FakeWebhook, clock: Clock
) -> None:
    for path in ("/api/dashboard", "/api/diagnostics"):
        assert (await signed_in.get(path)).json()["heartbeat"] == {
            "configured": False,
            "last_ms": None,
            "ok": None,
            "failing_since_ms": None,
        }
    await send(signed_in, "PUT", ROUTE, {"url": address(fake_webhook)})
    # A pass's ping, since a test ping starts no failing run.
    async with engine.begin() as conn:
        await record_ping(conn, clock.now_ms, "status")
    for path in ("/api/dashboard", "/api/diagnostics"):
        assert (await signed_in.get(path)).json()["heartbeat"] == {
            "configured": True,
            "last_ms": clock.now_ms,
            "ok": False,
            "failing_since_ms": clock.now_ms,
        }


async def test_the_hub_pings_after_its_first_pass(
    settings: Settings, engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    async with engine.begin() as conn:
        await store_url(conn, box, address(fake_webhook), 1)
    app = create_app(settings, engine, box=box)
    async with app.router.lifespan_context(app):
        for _ in range(500):
            if fake_webhook.pings:
                break
            await asyncio.sleep(0.01)
    assert len(fake_webhook.pings) == 1
    async with engine.connect() as conn:
        assert (await read_state(conn)).ok is True
