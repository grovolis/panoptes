"""Reads answered from memory over the made-up hub: the answer is the one a fresh read gives, a
write by anyone ends it, the clock ends it by each route's bucket, and only the listed reads are
ever kept."""

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import pyotp
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, csrf_headers
from panoptes.api.answers import Answers, rule_of
from panoptes.api.app import create_app
from panoptes.api.public_app import create_public_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema
from scene import PASSWORD, TOTP_SECRET, USERNAME, build_scene, scene_doctor
from scene_logs import scene_sources
from seed import DAY, Seed

NOW = 1_796_338_020_000  # Thursday 3 December 2026 at 22:47, on a minute

# Every read that is remembered, with its bucket in seconds, None for those that read no clock.
# A route added here is a decision: see `api/answers.py` and its audit in the commit.
LISTED: dict[str, int | None] = {
    "/api/dashboard": 30,
    "/api/attention": 30,
    "/api/timeline": 30,
    "/api/handled": 30,
    "/api/issues": 30,
    "/api/issues/table": 30,
    "/api/issues/problems": 30,
    "/api/issues/trouble": 30,
    "/api/stories": 30,
    "/api/sources": 30,
    "/api/sources/streams": 30,
    "/api/sources/lanes": 30,
    "/api/sources/reach": 30,
    "/api/changes": 30,
    "/api/events": 30,
    "/api/events/window": 30,
    "/api/tuning": 60,
    "/api/tuning/routines": 60,
    "/api/tuning/scorecard": 60,
    "/api/suggestions": 60,
    "/api/tuning/ledger": None,
    "/api/tuning/severity": None,
    "/api/facts": None,
    "/api/watches": None,
    "/api/ignore-rules": None,
    "/api/settings/pipeline": None,
    "/api/settings/model": None,
}
QUERIES: dict[str, dict[str, Any]] = {"/api/changes": {"since_ms": NOW - DAY}}
# Never remembered, whatever is added: sign-in, setup, consent and tokens.
NEVER = ("/api/auth", "/api/setup", "/api/oauth", "/api/access")


@dataclass
class Hub:
    app: FastAPI
    client: AsyncClient
    clock: Clock
    engine: AsyncEngine
    settings: Settings

    @property
    def answers(self) -> Answers:
        found: Answers = self.app.state.answers
        return found

    async def get(self, path: str, **query: Any) -> bytes:
        answer = await self.client.get(path, params=query or QUERIES.get(path, {}))
        assert answer.status_code == 200, (path, answer.text)
        return answer.content


async def _sign_in(client: AsyncClient, at_ms: int = NOW) -> None:
    body = {
        "username": USERNAME,
        "password": PASSWORD,
        "code": pyotp.TOTP(TOTP_SECRET).at(at_ms // 1000),
    }
    signed = await client.post("/api/auth/sign-in", json=body, headers=await csrf_headers(client))
    assert signed.status_code == 200, signed.text


@pytest.fixture
async def hub(settings: Settings, engine: AsyncEngine, box: SecretBox) -> AsyncIterator[Hub]:
    scene = await build_scene(engine, box, NOW)
    clock = Clock(NOW)
    app = create_app(settings, engine, box=box, clock=clock, sources=scene_sources(scene, NOW))
    app.state.doctor = scene_doctor(scene)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        await _sign_in(client)
        yield Hub(app, client, clock, engine, settings)
    app.state.answers.close()


def _remembered(app: FastAPI) -> dict[str, int | None]:
    found = {}
    # FastAPI keeps an included router as one entry in app.routes, so walk them as it does.
    for route in iter_route_contexts(app.routes):
        if route.path is not None and (rule := rule_of(route.endpoint)) is not None:
            assert route.methods == {"GET"}, route.path
            found[route.path] = rule.bucket_s
    return found


def test_only_the_listed_reads_are_remembered(app: FastAPI) -> None:
    assert _remembered(app) == LISTED
    assert not [path for path in LISTED if path.startswith(NEVER)]


def test_the_public_listener_serves_no_remembered_read(app: FastAPI, settings: Settings) -> None:
    public = create_public_app(app.state, settings)
    assert _remembered(public) == {}


async def test_each_kept_answer_is_the_answer_a_fresh_read_gives(hub: Hub) -> None:
    for path in LISTED:
        built = hub.answers.built
        first = await hub.get(path)
        assert await hub.get(path) == first
        assert hub.answers.built == built + 1, f"{path} was built again"
        # The decorator steps aside without a store, so this read is built afresh.
        kept, hub.app.state.answers = hub.app.state.answers, None
        try:
            assert await hub.get(path) == first, path
        finally:
            hub.app.state.answers = kept
        # Nothing about a session is kept, so another session could never be shown it.
        assert b"csrf" not in first, path


async def test_the_middleware_headers_are_added_to_a_kept_answer(hub: Hub) -> None:
    await hub.get("/api/dashboard")
    answer = await hub.client.get("/api/dashboard")
    assert answer.headers["cache-control"] == "no-store"
    assert "server-timing" in answer.headers
    assert "etag" not in answer.headers


async def test_a_write_from_another_connection_ends_every_kept_answer(hub: Hub) -> None:
    for path in LISTED:
        await hub.get(path)
    built = hub.answers.built
    # As `panoptes run-once` or a restore would, from outside the hub's engine.
    with closing(sqlite3.connect(hub.settings.database_path)) as other, other:
        other.execute("UPDATE account SET issues_looked_ms = issues_looked_ms + 1")
    for path in LISTED:
        await hub.get(path)
    assert hub.answers.built == built + len(LISTED)


async def test_a_write_from_another_connection_changes_the_next_answer(hub: Hub) -> None:
    before = (await hub.client.get("/api/sources")).json()["sources"]
    with closing(sqlite3.connect(hub.settings.database_path)) as other, other:
        other.execute("UPDATE sources SET name = 'renamed' WHERE id = ?", (before[0]["id"],))
    after = (await hub.client.get("/api/sources")).json()["sources"]
    assert "renamed" in [source["name"] for source in after]


async def test_a_write_through_the_store_changes_the_next_answer(hub: Hub) -> None:
    before = (await hub.client.get("/api/issues")).json()
    seed = Seed(hub.engine, NOW)
    source = await seed.source("made-up-host")
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "ERROR a new one")
    after = (await hub.client.get("/api/issues")).json()
    assert after != before


async def test_a_write_through_the_interface_changes_the_next_answer(hub: Hub) -> None:
    before = (await hub.client.get("/api/settings/pipeline")).json()["values"]
    wanted = 3600 if before["interval_seconds"] != 3600 else 1800
    changed = await hub.client.patch(
        "/api/settings/pipeline",
        json={"interval_seconds": wanted},
        headers=await csrf_headers(hub.client),
    )
    assert changed.status_code == 200, changed.text
    after = (await hub.client.get("/api/settings/pipeline")).json()["values"]
    assert after["interval_seconds"] == wanted


async def test_the_clock_ends_an_answer_at_its_bucket(hub: Hub) -> None:
    await hub.get("/api/dashboard")
    await hub.get("/api/tuning")
    await hub.get("/api/facts")
    built = hub.answers.built
    # Within the bucket every answer stands, and within the session's minute nothing is written.
    hub.clock.advance(29_000)
    for path in ("/api/dashboard", "/api/tuning", "/api/facts"):
        await hub.get(path)
    assert hub.answers.built == built
    hub.clock.advance(1_000)
    await hub.get("/api/dashboard")
    assert hub.answers.built == built + 1
    await hub.get("/api/tuning")
    await hub.get("/api/facts")
    assert hub.answers.built == built + 1


async def test_a_kept_answer_tells_the_hub_s_clock_as_it_is_now(hub: Hub) -> None:
    # The page sets its clock by the answer's `now_ms`, so a kept answer must not tell the time
    # it was built at.
    paths = [p for p in ("/api/issues", "/api/timeline", "/api/stories", "/api/dashboard")]
    first = {p: json.loads(await hub.get(p)) for p in paths}
    built = hub.answers.built
    hub.clock.advance(20_000)
    for path in paths:
        again = json.loads(await hub.get(path))
        if "now_ms" in first[path]:
            assert again["now_ms"] == hub.clock(), path
            assert {k: v for k, v in again.items() if k != "now_ms"} == {
                k: v for k, v in first[path].items() if k != "now_ms"
            }, path
    assert hub.answers.built == built
    assert any("now_ms" in body for body in first.values())


async def test_what_the_schedule_holds_in_memory_ends_the_dashboard(hub: Hub) -> None:
    @dataclass
    class Schedule:
        next_pass_ms: int
        interval_seconds: int

    hub.app.state.scheduler = Schedule(NOW + 60_000, 300)
    await hub.get("/api/attention")
    built = hub.answers.built
    hub.app.state.scheduler.next_pass_ms += 300_000
    await hub.get("/api/attention")
    assert hub.answers.built == built + 1


async def test_what_the_hosts_page_holds_in_memory_ends_its_read(hub: Hub) -> None:
    await hub.get("/api/sources")
    built = hub.answers.built
    hub.app.state.docker_apis[1] = "1.47"
    await hub.get("/api/sources")
    assert hub.answers.built == built + 1


async def test_reads_at_once_are_built_once(hub: Hub) -> None:
    built = hub.answers.built
    answers = await asyncio.gather(*(hub.client.get("/api/issues") for _ in range(8)))
    assert {answer.content for answer in answers} == {answers[0].content}
    assert hub.answers.built == built + 1


async def test_a_refused_read_is_not_kept(hub: Hub) -> None:
    kept = len(hub.answers)
    assert (await hub.client.get("/api/changes")).status_code == 422
    assert (await hub.client.get("/api/issues", params={"limit": 0})).status_code == 422
    assert len(hub.answers) == kept


async def test_a_read_off_the_list_is_never_kept(hub: Hub) -> None:
    kept = len(hub.answers)
    for path in ("/api/auth/state", "/api/doctor", "/api/settings/spend", "/api/access/grants"):
        await hub.client.get(path)
    assert len(hub.answers) == kept


async def test_a_kept_answer_is_never_shown_to_someone_signed_out(hub: Hub) -> None:
    await hub.get("/api/dashboard")
    async with AsyncClient(
        transport=ASGITransport(app=hub.app), base_url="http://localhost"
    ) as stranger:
        assert (await stranger.get("/api/dashboard")).status_code == 401


async def test_another_session_is_given_the_same_answer(hub: Hub) -> None:
    # The next step of the authenticator, since a code is taken once; it is the next bucket too.
    hub.clock.advance(30_000)
    async with AsyncClient(
        transport=ASGITransport(app=hub.app), base_url="http://localhost"
    ) as two:
        await _sign_in(two, hub.clock.now_ms)
        first = await hub.get("/api/dashboard")
        built = hub.answers.built
        assert (await two.get("/api/dashboard")).content == first
        assert hub.answers.built == built


async def test_a_write_moves_the_number_and_a_read_does_not(hub: Hub) -> None:
    versions = hub.answers.versions
    start = versions.current()
    # A transaction that commits having only read, as the guard's check of a session does.
    async with hub.engine.begin() as conn:
        await conn.execute(sa.select(schema.account.c.id))
    assert versions.current() == start
    # Reads through the interface by a session touched within the minute write nothing.
    await hub.get("/api/facts")
    await hub.client.get("/api/doctor")
    assert versions.current() == start
    async with hub.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.account).values(issues_looked_ms=schema.account.c.issues_looked_ms + 1)
        )
    moved = versions.current()
    assert moved != start
    with closing(sqlite3.connect(hub.settings.database_path)) as other, other:
        other.execute("UPDATE account SET issues_looked_ms = issues_looked_ms + 1")
    assert versions.current() != moved
