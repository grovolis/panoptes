"""The owner's way from a hub that has just started to a locked-out address, through the HTTP app
alone: no browser, the app's clock moved by hand and Docker faked."""

import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, csrf_headers
from fakes.docker import FakeContainer, FakeDocker
from panoptes.api.app import create_app
from panoptes.api.guard import PUBLIC
from panoptes.api.setup import announce_setup
from panoptes.config import Settings
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store

USERNAME = "owner"
PASSWORD = "a synthetic passphrase for the journey"  # noqa: S105  (made up for the test)
WRONG = "not the passphrase, but long"


@dataclass
class Journey:
    app: FastAPI
    client: AsyncClient
    clock: Clock
    engine: AsyncEngine
    fake: FakeDocker
    source: DockerSource
    source_id: int

    async def post(self, path: str, body: object = None) -> Response:
        return await self.client.post(path, json=body, headers=await csrf_headers(self.client))

    async def sign_in(self, code: str, *, password: str = PASSWORD) -> Response:
        body = {"username": USERNAME, "password": password, "code": code}
        return await self.post("/api/auth/sign-in", body)

    async def run(self) -> None:
        await run_once(
            self.engine, {self.source_id: self.source}, now_ms=self.clock.now_ms, box=BOX
        )

    async def state(self) -> dict[str, Any]:
        body: dict[str, Any] = (await self.client.get("/api/auth/state")).json()
        return body

    def protected(self) -> list[tuple[str, str]]:
        found = [
            (method, route.path)
            for route in iter_route_contexts(self.app.routes)
            if route.path is not None and route.path.startswith("/api/")
            for method in sorted((route.methods or set()) - {"HEAD"})
        ]
        return [route for route in found if route not in PUBLIC]


@pytest.fixture
async def journey(
    settings: Settings,
    engine: AsyncEngine,
    clock: Clock,
    docker: tuple[FakeDocker, DockerSource],
) -> AsyncIterator[Journey]:
    fake, source = docker
    fake.add(FakeContainer(id="ab" * 32, name="app"))
    fake.add(FakeContainer(id="cd" * 32, name="db"))
    # An address to watch, which nothing connects to: the fake is read by run_once directly.
    watching = settings.model_copy(update={"docker_host": "unix:///nonexistent/docker.sock"})
    app = create_app(watching, engine, box=BOX, clock=clock)
    # What the hub's start does for the local Docker host.
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, None, clock.now_ms, clock.now_ms)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield Journey(app, client, clock, engine, fake, source, source_id)


async def test_first_start_to_lockout(journey: Journey, caplog: pytest.LogCaptureFixture) -> None:
    j = journey

    # 1. A hub that has just started: no account, nobody signed in, every protected route 401,
    # and the setup code in its log.
    assert await j.state() | {"csrf": None} == {
        "account": False,
        "signed_in": False,
        "setup_complete": False,
        "csrf": None,
        # Served over plain HTTP at a name that is not localhost, so no passkey can work.
        "passkey": False,
        "passkeys_possible": False,
        "via": None,
        "proxy_mismatch": None,
    }
    protected = j.protected()
    assert ("GET", "/api/settings/pipeline") in protected
    assert ("POST", "/api/setup/finish") in protected
    headers = await csrf_headers(j.client)
    for method, path in protected:
        r = await j.client.request(method, path, headers=headers)
        assert r.status_code == 401, (method, path)
    with caplog.at_level(logging.WARNING, logger="panoptes"):
        await announce_setup(j.engine, j.app.state.setup_code)
    [line] = [r.getMessage() for r in caplog.records]
    match = re.search(r"setup code (\S+)\.$", line)
    assert match is not None
    setup_code = match.group(1)

    # 2. The wizard's first step: the account and its second factor.
    r = await j.post(
        "/api/setup/account",
        {"setup_code": setup_code, "username": USERNAME, "password": PASSWORD},
    )
    assert r.status_code == 200
    totp = pyotp.TOTP(r.json()["secret"])

    def code() -> str:
        return totp.at(j.clock.now_ms // 1000)

    r = await j.post("/api/setup/second-factor", {"code": code()})
    assert r.status_code == 200
    recovery_codes = r.json()["recovery_codes"]
    assert len(recovery_codes) == 10
    assert (await j.state())["signed_in"] is True

    # 3. The local Docker host: found once a pass has reached it, watched, and the wizard done.
    r = await j.client.get("/api/setup/docker")
    assert r.json()["configured"] is True and r.json()["reachable"] is None
    await j.run()
    r = await j.client.get("/api/setup/docker")
    assert r.json()["reachable"] is True and r.json()["containers"] == 2
    assert (await j.post("/api/setup/docker", {"watch": True})).json()["watching"] is True
    assert (await j.post("/api/setup/finish")).status_code == 204
    assert (await j.state())["setup_complete"] is True

    # 4. Signed out, the protected routes are closed again.
    assert (await j.post("/api/auth/sign-out")).status_code == 204
    assert (await j.client.get("/api/settings/pipeline")).status_code == 401

    # 5. Signed in with the password and the next step's code.
    j.clock.advance(30_000)
    assert (await j.sign_in(code())).status_code == 200
    r = await j.client.get("/api/settings/pipeline")
    assert r.status_code == 200 and r.json()["values"]["interval_seconds"] == 300
    r = await j.client.patch(
        "/api/settings/pipeline",
        json={"interval_seconds": 600},
        headers=await csrf_headers(j.client),
    )
    assert r.status_code == 200 and r.json()["values"]["interval_seconds"] == 600

    # 6. A recovery code from the setup signs in once.
    assert (await j.post("/api/auth/sign-out")).status_code == 204
    r = await j.sign_in(recovery_codes[0])
    assert r.status_code == 200 and r.json()["recovery_codes_left"] == 9
    assert (await j.post("/api/auth/sign-out")).status_code == 204
    assert (await j.sign_in(recovery_codes[0])).status_code == 401
    # A sign-in that succeeds clears the failure the spent code made.
    j.clock.advance(30_000)
    assert (await j.sign_in(code())).status_code == 200

    # 7. Six wrong passwords lock the address out, even for the right details, until the lockout
    # has passed.
    assert (await j.post("/api/auth/sign-out")).status_code == 204
    for _ in range(6):
        assert (await j.sign_in(code(), password=WRONG)).status_code == 401
    j.clock.advance(30_000)
    r = await j.sign_in(code())
    assert r.status_code == 429 and r.headers["retry-after"] == "30"
    assert (await j.client.get("/api/settings/pipeline")).status_code == 401
    j.clock.advance(30_000)
    r = await j.sign_in(code())
    assert r.status_code == 200
    assert (await j.client.get("/api/settings/pipeline")).status_code == 200
