import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

import pyotp
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, PASSWORD, SECRET, Clock, Owner, csrf_headers, sign_in
from fakes.docker import FakeContainer, FakeDocker
from fakes.home_assistant import TOKEN as HA_TOKEN
from fakes.home_assistant import FakeHomeAssistant
from panoptes.api.app import create_app
from panoptes.api.setup import MAX_PENDING, PENDING_MS, PendingSetup, PendingSetups, announce_setup
from panoptes.api.sources import ALREADY_ADDED, NOT_USED_HERE, URL
from panoptes.auth.passwords import hash_password
from panoptes.config import Settings
from panoptes.db.schema import sources
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.sources.ha_client import AUTH, CONFIG_PART
from panoptes.store import pipeline as store
from panoptes.store.auth import (
    create_account,
    get_account,
    get_failures,
    recovery_codes_left,
    setup_completed,
)

SETUP_CODE = "abcde-fghjk"
WRONG_SETUP = {
    "detail": "That setup code is not right. The hub prints it in its log when it starts."
}
EXPIRED = {"detail": "This setup has expired. Start again."}
WRONG_CODE = {
    "detail": "That code is not right. Check the time on your phone and try the newest code."
}
ALREADY = {"detail": "Panoptes is already set up."}
NO_DOCKER = {
    "detail": "There is no local Docker host to watch. Set PANOPTES_DOCKER_HOST and restart."
}


# An address the hub would watch; nothing connects to it, since the tests do not run the lifespan.
DOCKER_HOST = "unix:///nonexistent/docker.sock"


@pytest.fixture
def app(settings: Settings, engine: AsyncEngine, clock: Clock) -> FastAPI:
    watching = settings.model_copy(update={"docker_host": DOCKER_HOST})
    return create_app(watching, engine, box=BOX, clock=clock, setup_code=SETUP_CODE)


async def post(client: AsyncClient, path: str, body: object = None) -> Response:
    return await client.post(path, json=body, headers=await csrf_headers(client))


async def start(
    client: AsyncClient,
    *,
    setup_code: str = SETUP_CODE,
    username: str = "owner",
    password: str = PASSWORD,
) -> Response:
    body = {"setup_code": setup_code, "username": username, "password": password}
    return await post(client, "/api/setup/account", body)


def totp(secret: str, clock: Clock) -> str:
    return pyotp.TOTP(secret).at(clock.now_ms // 1000)


def wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


def assert_setup_cookie_cleared(r: Response) -> None:
    [cleared] = [h for h in r.headers.get_list("set-cookie") if h.startswith("panoptes_setup=")]
    assert "max-age=0" in cleared.lower()


async def confirm(client: AsyncClient, code: str) -> Response:
    return await post(client, "/api/setup/second-factor", {"code": code})


async def finish_setup(client: AsyncClient, clock: Clock) -> dict[str, Any]:
    r = await start(client)
    assert r.status_code == 200, r.text
    r = await confirm(client, totp(r.json()["secret"], clock))
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


# --- the announcement ---------------------------------------------------------------------------


async def test_setup_needs_the_code_from_the_log(
    client: AsyncClient, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="panoptes"):
        await announce_setup(engine, SETUP_CODE)
    [record] = caplog.records
    assert record.levelno == logging.WARNING and record.name.startswith("panoptes")
    assert record.getMessage() == (
        f"Panoptes is not set up yet. Open the web app and enter the setup code {SETUP_CODE}."
    )
    r = await start(client, setup_code="zzzzz-zzzzz")
    assert r.status_code == 403 and r.json() == WRONG_SETUP
    assert "panoptes_setup" not in r.cookies
    # Typed by hand from the log: case, spaces and the hyphen do not matter.
    assert (await start(client, setup_code=" ABCDE FGHJK ")).status_code == 200


async def test_the_setup_code_is_announced_at_the_quietest_log_level(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    # With PANOPTES_LOG_LEVEL=error a warning is dropped, and the wizard would ask for a code
    # that was never printed.
    with caplog.at_level(logging.ERROR, logger="panoptes"):
        await announce_setup(engine, SETUP_CODE)
    [record] = caplog.records
    assert record.levelno == logging.ERROR and SETUP_CODE in record.getMessage()


async def test_the_setup_code_is_not_announced_once_there_is_an_account(
    account: Owner, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="panoptes"):
        await announce_setup(engine, SETUP_CODE)
    assert caplog.records == []


async def test_the_hub_announces_the_setup_code_when_it_starts(
    settings: Settings, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(settings, engine, box=BOX, setup_code=SETUP_CODE)
    with caplog.at_level(logging.WARNING, logger="panoptes"):
        async with app.router.lifespan_context(app):
            pass
    lines = [r.getMessage() for r in caplog.records if "setup code" in r.getMessage()]
    assert lines == [
        f"Panoptes is not set up yet. Open the web app and enter the setup code {SETUP_CODE}."
    ]


async def test_each_hub_makes_its_own_setup_code(settings: Settings, engine: AsyncEngine) -> None:
    first = create_app(settings, engine, box=BOX).state.setup_code
    second = create_app(settings, engine, box=BOX).state.setup_code
    assert first != second


# --- step one: the account ----------------------------------------------------------------------


async def test_setup_creates_nothing_until_the_second_factor_is_confirmed(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    r = await start(client)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"secret", "uri", "qr"}
    assert len(body["secret"]) == 32
    assert body["uri"].startswith("otpauth://totp/Panoptes:owner?")
    assert "issuer=Panoptes" in body["uri"] and f"secret={body['secret']}" in body["uri"]
    assert body["qr"].startswith("data:image/svg+xml;base64,")
    header = next(h for h in r.headers.get_list("set-cookie") if h.startswith("panoptes_setup="))
    header = header.lower()
    assert "httponly" in header and "samesite=strict" in header and "path=/" in header
    assert "max-age=1800" in header and "secure" not in header
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) is None
    state = (await client.get("/api/auth/state")).json()
    assert state["account"] is False and state["signed_in"] is False


async def test_setup_cookie_is_secure_under_https(app: FastAPI) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        r = await start(client)
    header = next(h for h in r.headers.get_list("set-cookie") if h.startswith("panoptes_setup="))
    assert "secure" in header.lower()


@pytest.mark.parametrize("username", ["", "   ", "x" * 65, "own\ner", "own\x00er", "a‮b"])
async def test_setup_refuses_a_user_name_it_cannot_show(client: AsyncClient, username: str) -> None:
    r = await start(client, username=username)
    assert r.status_code == 422
    assert r.json() == {"detail": "Choose a user name of 1 to 64 characters."}
    assert "panoptes_setup" not in r.cookies


async def test_setup_strips_the_user_name(
    client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    r = await start(client, username="  " + "x" * 64 + " ")
    assert r.status_code == 200
    assert (await confirm(client, totp(r.json()["secret"], clock))).status_code == 200
    async with engine.connect() as conn:
        account = await get_account(conn, BOX)
    assert account is not None and account.username == "x" * 64


@pytest.mark.parametrize(
    ("password", "detail"),
    [
        ("short", "Use at least 12 characters."),
        ("password1234", "That password is on a list of common passwords. Choose another."),
        ("my name is owner, ok", "The password must not contain the user name."),
    ],
)
async def test_setup_applies_the_password_policy(
    client: AsyncClient, password: str, detail: str
) -> None:
    r = await start(client, password=password)
    assert r.status_code == 422 and r.json() == {"detail": detail}


async def test_an_oversized_or_malformed_body_is_refused_without_echo(client: AsyncClient) -> None:
    long = "y" * 5_000
    r = await start(client, password=long)
    assert r.status_code == 422 and long not in r.text
    r = await client.post(
        "/api/setup/account", content=b"{not json", headers=await csrf_headers(client)
    )
    assert r.status_code == 422


async def test_wrong_setup_codes_lock_the_address_out(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    for _ in range(6):
        assert (await start(client, setup_code="zzzzz-zzzzz")).status_code == 403
    async with engine.connect() as conn:
        failures = await get_failures(conn, "127.0.0.1")
    assert failures is not None and failures.count == 6
    # Locked: refused before the code is looked at, even the right one.
    r = await start(client)
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    assert r.json() == {
        "detail": (
            "Too many failed attempts. Try again in 1 minute. Attempts before then are not counted."
        )
    }


async def test_wrong_setup_codes_from_one_ipv6_network_share_a_lockout(
    app: FastAPI, engine: AsyncEngine
) -> None:
    for address in ("2001:db8:1:2::1", "2001:db8:1:2::2") * 3:
        transport = ASGITransport(app=app, client=(address, 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await start(client, setup_code="zzzzz-zzzzz")).status_code == 403
    transport = ASGITransport(app=app, client=("2001:db8:1:2::3", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await start(client)).status_code == 429
    async with engine.connect() as conn:
        failures = await get_failures(conn, "2001:db8:1:2::/64")
    assert failures is not None and failures.count == 6


# --- step two: the second factor ----------------------------------------------------------------


async def test_setup_ends_signed_in_with_recovery_codes(
    client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    r = await start(client)
    secret = r.json()["secret"]
    r = await confirm(client, totp(secret, clock))
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"recovery_codes", "csrf"}
    assert len(body["recovery_codes"]) == 10 and len(set(body["recovery_codes"])) == 10
    assert_setup_cookie_cleared(r)
    assert "panoptes_session" in r.cookies
    state = (await client.get("/api/auth/state")).json()
    assert state == {
        "account": True,
        "signed_in": True,
        "setup_complete": False,
        "csrf": body["csrf"],
        # Served over plain HTTP at a name that is not localhost, so no passkey can work.
        "passkey": False,
        "passkeys_possible": False,
        "via": "password",
        "proxy_mismatch": None,
    }
    async with engine.connect() as conn:
        account = await get_account(conn, BOX)
        assert await recovery_codes_left(conn) == 10
    assert account is not None and account.totp_secret == secret
    # The code that confirmed the secret is spent: it cannot also sign in.
    assert account.totp_last_step == clock.now_ms // 30_000
    assert (await post(client, "/api/auth/sign-out")).status_code == 204
    owner = Owner("owner", PASSWORD, secret, body["recovery_codes"], clock)
    assert (await sign_in(client, owner)).status_code == 401
    clock.advance(30_000)
    assert (await sign_in(client, owner)).status_code == 200


async def test_setup_cookie_is_needed_for_step_two(
    client: AsyncClient, other_client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    secret = (await start(client)).json()["secret"]
    r = await confirm(other_client, totp(secret, clock))
    assert r.status_code == 410 and r.json() == EXPIRED
    other_client.cookies.set("panoptes_setup", "made-up")
    assert (await confirm(other_client, totp(secret, clock))).status_code == 410
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) is None
    # The owner's own browser still finishes.
    assert (await confirm(client, totp(secret, clock))).status_code == 200


async def test_a_setup_expires_after_thirty_minutes(client: AsyncClient, clock: Clock) -> None:
    secret = (await start(client)).json()["secret"]
    clock.advance(PENDING_MS)
    r = await confirm(client, totp(secret, clock))
    assert r.status_code == 410 and r.json() == EXPIRED


async def test_five_wrong_codes_discard_the_setup(
    client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    secret = (await start(client)).json()["secret"]
    for _ in range(4):
        r = await confirm(client, wrong(totp(secret, clock)))
        assert r.status_code == 422 and r.json() == WRONG_CODE
    r = await confirm(client, wrong(totp(secret, clock)))
    assert r.status_code == 410 and r.json() == EXPIRED
    assert_setup_cookie_cleared(r)
    # Gone for good: the right code no longer finishes it.
    assert (await confirm(client, totp(secret, clock))).status_code == 410
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) is None
        failures = await get_failures(conn, "127.0.0.1")
    # Each wrong code was a failure for the address, as at sign-in.
    assert failures is not None and failures.count == 5


async def test_a_locked_address_cannot_confirm_a_setup(client: AsyncClient, clock: Clock) -> None:
    secret = (await start(client)).json()["secret"]
    for _ in range(4):
        await confirm(client, wrong(totp(secret, clock)))
    for _ in range(2):
        await start(client, setup_code="zzzzz-zzzzz")
    r = await confirm(client, totp(secret, clock))
    assert r.status_code == 429 and "retry-after" in r.headers


async def test_abandoned_setup_starts_again_and_stops_completing_once_another_completes(
    client: AsyncClient, other_client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    abandoned = (await start(client, username="first")).json()["secret"]
    # Another browser, with the setup code, starts over and finishes. Up to 16 setups may wait at
    # once; the first cookie stops completing once another setup has completed.
    await start(other_client, username="second")
    secret = (await start(other_client, username="second")).json()["secret"]
    assert secret != abandoned
    assert (await confirm(other_client, totp(secret, clock))).status_code == 200
    r = await confirm(client, totp(abandoned, clock))
    assert r.status_code == 409 and r.json() == ALREADY
    async with engine.connect() as conn:
        account = await get_account(conn, BOX)
    assert account is not None and account.username == "second" and account.totp_secret == secret


async def test_a_restarted_hub_forgets_a_setup_half_done(
    settings: Settings, engine: AsyncEngine, clock: Clock, client: AsyncClient
) -> None:
    secret = (await start(client)).json()["secret"]
    restarted = create_app(settings, engine, box=BOX, clock=clock)
    async with AsyncClient(
        transport=ASGITransport(app=restarted), base_url="http://test", cookies=client.cookies
    ) as again:
        assert (await confirm(again, totp(secret, clock))).status_code == 410
        # The old setup code is gone with it.
        assert (await start(again)).status_code == 403
        r = await start(again, setup_code=restarted.state.setup_code)
        assert r.status_code == 200
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) is None


async def test_setup_is_closed_once_an_account_exists(
    account: Owner, client: AsyncClient, engine: AsyncEngine
) -> None:
    r = await start(client)
    assert r.status_code == 409 and r.json() == ALREADY
    # Before the body is looked at.
    r = await post(client, "/api/setup/account", {"setup_code": SETUP_CODE})
    assert r.status_code == 409
    r = await confirm(client, "123456")
    assert r.status_code == 409 and r.json() == ALREADY
    async with engine.connect() as conn:
        assert await get_failures(conn, "127.0.0.1") is None
        stored = await get_account(conn, BOX)
    assert stored is not None and stored.username == account.username


async def test_an_account_made_meanwhile_closes_step_two(
    client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    secret = (await start(client)).json()["secret"]
    # Made by another request between this setup's first step and its second.
    async with engine.begin() as conn:
        await create_account(
            conn,
            BOX,
            username="someone",
            password_hash=await hash_password(PASSWORD),
            totp_secret=SECRET,
            totp_step=0,
            now_ms=clock.now_ms,
        )
    r = await confirm(client, totp(secret, clock))
    assert r.status_code == 409 and r.json() == ALREADY


async def test_a_racing_setup_reports_its_loss(
    client: AsyncClient, engine: AsyncEngine, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The account check at the top passes, and the insert then finds the row already there.
    secret = (await start(client)).json()["secret"]

    async def lost(conn: Any, *args: Any, **values: Any) -> bool:
        return False

    monkeypatch.setattr("panoptes.api.setup.create_account", lost)
    r = await confirm(client, totp(secret, clock))
    assert r.status_code == 409 and r.json() == ALREADY
    assert_setup_cookie_cleared(r)
    assert "panoptes_session" not in r.cookies
    async with engine.connect() as conn:
        assert await recovery_codes_left(conn) == 0


async def test_setup_without_csrf_or_from_another_site_is_refused(
    client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    body = {"setup_code": SETUP_CODE, "username": "owner", "password": PASSWORD}
    headers = await csrf_headers(client)
    attempts = [
        await client.post("/api/setup/account", json=body),
        await client.post(
            "/api/setup/account", json=body, headers=headers | {"Origin": "http://evil.test"}
        ),
        await client.post(
            "/api/setup/account", json=body, headers=headers | {"Sec-Fetch-Site": "cross-site"}
        ),
        await client.post("/api/setup/account", json=body, headers={"X-CSRF-Token": "forged"}),
    ]
    for r in attempts:
        assert r.status_code == 403, r.text
        assert "panoptes_setup" not in r.cookies
    secret = (await start(client)).json()["secret"]
    code = {"code": totp(secret, clock)}
    for extra in ({"Origin": "http://evil.test"}, {"Sec-Fetch-Site": "cross-site"}):
        r = await client.post("/api/setup/second-factor", json=code, headers=headers | extra)
        assert r.status_code == 403
    r = await client.post("/api/setup/second-factor", json=code)
    assert r.status_code == 403
    async with engine.connect() as conn:
        assert await get_account(conn, BOX) is None
        # A refused request is no attempt at the code: nothing counts against the address.
        assert await get_failures(conn, "127.0.0.1") is None


# --- the pending setups -------------------------------------------------------------------------


def _pending(created_ms: int) -> PendingSetup:
    return PendingSetup("owner", "hash", "secret", created_ms)


def test_pending_setups_are_bounded_and_expire() -> None:
    setups = PendingSetups()
    for i in range(MAX_PENDING + 2):
        setups.add(f"t{i}", _pending(i), now_ms=i)
    now = MAX_PENDING + 2
    assert setups.get("t0", now) is None and setups.get("t1", now) is None
    assert setups.get("t2", now) is not None and setups.get(f"t{MAX_PENDING + 1}", now) is not None
    assert setups.get("t2", 2 + PENDING_MS) is None
    setups.discard("t3")
    setups.discard("t3")
    assert setups.get("t3", now) is None
    # Adding drops what has expired, so expired setups do not hold places.
    setups.add("late", _pending(10 * PENDING_MS), now_ms=10 * PENDING_MS)
    assert len(setups) == 1


# --- the Docker step ----------------------------------------------------------------------------


@pytest.fixture
async def client_signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
async def env_with_fake_docker(
    engine: AsyncEngine,
    clock: Clock,
    client_signed_in: AsyncClient,
    docker: tuple[FakeDocker, DockerSource],
) -> AsyncIterator[tuple[AsyncClient, FakeDocker, Any]]:
    """A signed-in client, a fake Docker with two containers and the hub's local source for it,
    and a function that runs one pass over it at the app's time."""
    fake, source = docker
    fake.add(FakeContainer(id="ab" * 32, name="app"))
    fake.add(FakeContainer(id="cd" * 32, name="db"))
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, None, clock.now_ms)

    async def run() -> None:
        await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)

    yield client_signed_in, fake, run


async def test_docker_step_before_the_first_pass_and_after(
    env_with_fake_docker: tuple[AsyncClient, FakeDocker, Any],
) -> None:
    client, fake, run = env_with_fake_docker
    r = await client.get("/api/setup/docker")
    assert r.status_code == 200
    assert r.json() == {
        "configured": True,
        "name": "local",
        "watching": True,
        "reachable": None,
        "containers": 0,
        "error": None,
    }
    # Read from the database alone: the step asks Docker nothing.
    assert fake.requests == []
    await run()
    assert (await client.get("/api/setup/docker")).json() == {
        "configured": True,
        "name": "local",
        "watching": True,
        "reachable": True,
        "containers": 2,
        "error": None,
    }


async def test_docker_step_leaves_out_containers_that_are_gone(
    env_with_fake_docker: tuple[AsyncClient, FakeDocker, Any],
) -> None:
    client, fake, run = env_with_fake_docker
    await run()
    fake.containers.pop("cd" * 32)
    await run()
    assert (await client.get("/api/setup/docker")).json()["containers"] == 1


async def test_docker_step_unreachable_shows_the_sentence(
    env_with_fake_docker: tuple[AsyncClient, FakeDocker, Any],
) -> None:
    client, fake, run = env_with_fake_docker
    fake.transport_failure = "refuse"
    await run()
    body = (await client.get("/api/setup/docker")).json()
    assert body["reachable"] is False and body["containers"] == 0
    assert isinstance(body["error"], str) and body["error"].endswith(".")
    assert "Docker" in body["error"]
    fake.transport_failure = None
    await run()
    body = (await client.get("/api/setup/docker")).json()
    assert body["reachable"] is True and body["error"] is None


async def test_not_watching_turns_the_source_off_for_runs(
    env_with_fake_docker: tuple[AsyncClient, FakeDocker, Any], engine: AsyncEngine
) -> None:
    client, fake, run = env_with_fake_docker
    r = await post(client, "/api/setup/docker", {"watch": False})
    assert r.status_code == 200 and r.json()["watching"] is False
    await run()
    assert fake.requests == []
    assert (await client.get("/api/setup/docker")).json()["reachable"] is None
    r = await post(client, "/api/setup/docker", {"watch": True})
    assert r.json()["watching"] is True
    await run()
    assert fake.requests != []
    async with engine.connect() as conn:
        enabled = (await conn.execute(select(sources.c.enabled))).scalar_one()
    assert enabled is True


async def test_docker_step_takes_only_a_boolean(
    env_with_fake_docker: tuple[AsyncClient, FakeDocker, Any],
) -> None:
    client, _, _ = env_with_fake_docker
    for body in ({"watch": "no"}, {"watch": 0}, {}, None):
        assert (await post(client, "/api/setup/docker", body)).status_code == 422


async def test_docker_step_without_a_local_host(client_signed_in: AsyncClient) -> None:
    assert (await client_signed_in.get("/api/setup/docker")).json() == {
        "configured": False,
        "name": None,
        "watching": False,
        "reachable": None,
        "containers": 0,
        "error": None,
    }
    r = await post(client_signed_in, "/api/setup/docker", {"watch": True})
    assert r.status_code == 409 and r.json() == NO_DOCKER


async def test_docker_step_follows_the_setting_not_a_row_from_an_earlier_start(
    settings: Settings, engine: AsyncEngine, clock: Clock, account: Owner
) -> None:
    # PANOPTES_DOCKER_HOST=none now, though an earlier start left the local source's row.
    async with engine.begin() as conn:
        await store.ensure_local_source(conn, "dockerhost", 0)
    app = create_app(settings, engine, box=BOX, clock=clock)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await sign_in(client, account)).status_code == 200
        assert (await client.get("/api/setup/docker")).json() == {
            "configured": False,
            "name": None,
            "watching": False,
            "reachable": None,
            "containers": 0,
            "error": None,
        }
        r = await post(client, "/api/setup/docker", {"watch": True})
        assert r.status_code == 409 and r.json() == NO_DOCKER
    async with engine.connect() as conn:
        assert (await conn.execute(select(sources.c.enabled))).scalar_one() is True


async def test_docker_step_reads_the_first_local_source(
    client_signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", 0)
        await conn.execute(
            update(sources).where(sources.c.id == source_id).values(last_ok_ms=clock.now_ms)
        )
    body = (await client_signed_in.get("/api/setup/docker")).json()
    assert body["name"] == "dockerhost" and body["reachable"] is True


async def test_the_docker_step_and_finish_need_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/setup/docker")).status_code == 401
    assert (await post(client, "/api/setup/docker", {"watch": True})).status_code == 401
    assert (await post(client, "/api/setup/finish")).status_code == 401


# --- the Home Assistant step --------------------------------------------------------------------

HA_STEP = "/api/setup/home-assistant"


async def test_the_home_assistant_step_tests_and_adds_one_instance(
    client_signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    second_home_assistant: FakeHomeAssistant,
) -> None:
    body = {"url": fake_home_assistant.base_url, "token": HA_TOKEN}
    r = await post(client_signed_in, HA_STEP, body)
    assert r.status_code == 201, r.text
    added = r.json()
    assert (added["kind"], added["name"], added["token_set"]) == (
        "home_assistant",
        "Home Assistant",
        True,
    )
    assert [c["type"] for c in fake_home_assistant.commands] == ["get_config"]
    # One instance in the wizard, before any second test is made.
    r = await post(client_signed_in, HA_STEP, body | {"name": "Cabin"})
    assert (r.status_code, r.json()) == (409, {"detail": ALREADY_ADDED})
    assert [c["type"] for c in fake_home_assistant.commands] == ["get_config"]
    # The API itself takes a second, at an address of its own.
    other = {"name": "Cabin", "url": second_home_assistant.base_url, "token": HA_TOKEN}
    r = await post(client_signed_in, "/api/sources/home-assistant", other)
    assert r.status_code == 201
    async with engine.connect() as conn:
        assert len(await store.ha_source_urls(conn)) == 2
    assert HA_TOKEN not in r.text


async def test_the_home_assistant_step_reports_a_failed_test_and_adds_nothing(
    client_signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.refuse_token = True
    body = {"url": fake_home_assistant.base_url, "token": HA_TOKEN}
    r = await post(client_signed_in, HA_STEP, body)
    assert (r.status_code, r.json()) == (422, {"detail": f"{CONFIG_PART} {AUTH}", "part": "config"})
    r = await post(client_signed_in, HA_STEP, body | {"url": "http://192.0.2.10:8123/api"})
    assert r.json() == {"detail": "Some settings are not valid.", "fields": {"url": URL}}
    assert HA_TOKEN not in r.text
    async with engine.connect() as conn:
        assert await store.ha_source_urls(conn) == {}


async def test_the_home_assistant_step_does_not_take_a_network(
    client_signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    body = {"url": fake_home_assistant.base_url, "token": HA_TOKEN, "network": "Office"}
    r = await post(client_signed_in, HA_STEP, body)
    assert r.status_code == 422
    assert r.json() == {
        "detail": "Some settings are not valid.",
        "fields": {"unknown": NOT_USED_HERE},
    }
    assert fake_home_assistant.commands == []
    async with engine.connect() as conn:
        assert await store.ha_source_urls(conn) == {}


async def test_two_home_assistant_steps_at_once_add_one(
    client_signed_in: AsyncClient, engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> None:
    body = {"url": fake_home_assistant.base_url, "token": HA_TOKEN}
    answers = await asyncio.gather(
        post(client_signed_in, HA_STEP, body), post(client_signed_in, HA_STEP, body)
    )
    assert sorted(r.status_code for r in answers) == [201, 409]
    async with engine.connect() as conn:
        assert len(await store.ha_source_urls(conn)) == 1


async def test_a_home_assistant_added_between_the_checks_is_already_added(
    client_signed_in: AsyncClient,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Another request's source commits just after this one finds no Home Assistant yet, as two
    # steps at once can: the answer is still that it is already added, not that the address is.
    found_none = store.ha_source_urls
    calls = 0

    async def then_another_commits(conn: Any) -> dict[int, object]:
        nonlocal calls
        calls += 1
        found = await found_none(conn)
        if calls == 1:
            async with engine.begin() as other:
                await store.add_home_assistant_source(
                    other,
                    BOX,
                    name="Other",
                    url=fake_home_assistant.base_url,
                    token=HA_TOKEN,
                    now_ms=0,
                )
        return found

    monkeypatch.setattr(store, "ha_source_urls", then_another_commits)
    body = {"url": fake_home_assistant.base_url, "token": HA_TOKEN}
    r = await post(client_signed_in, HA_STEP, body)
    assert (r.status_code, r.json()) == (409, {"detail": ALREADY_ADDED})
    async with engine.connect() as conn:
        assert len(await found_none(conn)) == 1


async def test_skipping_the_home_assistant_step_adds_nothing(
    client_signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    r = await post(client_signed_in, f"{HA_STEP}/skip")
    assert r.status_code == 204
    async with engine.connect() as conn:
        assert await store.ha_source_urls(conn) == {}


async def test_the_home_assistant_step_needs_a_session(client: AsyncClient) -> None:
    body = {"url": "http://192.0.2.10:8123", "token": HA_TOKEN}
    assert (await post(client, HA_STEP, body)).status_code == 401
    assert (await post(client, f"{HA_STEP}/skip")).status_code == 401


async def test_finish_marks_setup_complete(
    client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    await finish_setup(client, clock)
    r = await post(client, "/api/setup/finish")
    assert r.status_code == 204
    assert (await client.get("/api/auth/state")).json()["setup_complete"] is True
    # Saying it again changes nothing.
    assert (await post(client, "/api/setup/finish")).status_code == 204
    async with engine.connect() as conn:
        assert await setup_completed(conn)
