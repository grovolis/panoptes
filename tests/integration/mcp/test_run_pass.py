"""`run_pass`, under `act`: a pass asked for through the scheduler, which admits it or refuses it
as busy, never runs it beside another and leaves the schedule as it was, and what it answers and
records."""

import asyncio
from collections.abc import AsyncIterator, Mapping
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from mcp.types import ToolAnnotations
from sqlalchemy.ext.asyncio import AsyncEngine
from test_note_ack import call, parts, refusal, token_for

from accounts import Clock
from fakes.mcp_client import connect
from panoptes.auth.grants import Scope
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.pipeline.runner import RunSummary
from panoptes.pipeline.scheduler import MANUAL_GAP_MS, Scheduler
from panoptes.sources.base import Source
from panoptes.sources.local import LocalRuns
from panoptes.store.settings import set_setting

NOT_WATCHING = "This hub is not watching now, so it cannot run a pass."


async def settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


async def asleep(_seconds: float) -> None:
    # The schedule's next pass never comes within a test.
    await asyncio.Event().wait()


class Passes:
    def __init__(self) -> None:
        self.count = 0

    async def __call__(self, engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        self.count += 1
        return RunSummary(None, 0, 0, 0, 0, 0, 0, 0, 0, ())


@pytest.fixture
async def passes(mcp_app: FastAPI, engine: AsyncEngine, clock: Clock) -> AsyncIterator[Passes]:
    """The hub's scheduler, running passes that do nothing but count."""
    counted = Passes()
    scheduler = Scheduler(
        engine, {}, interval=lambda: asyncio.sleep(0, 300), run=counted, sleep=asleep, clock=clock
    )
    mcp_app.state.scheduler = scheduler
    await scheduler.start()
    await settle()
    try:
        yield counted
    finally:
        await scheduler.stop()


async def audit_rows(engine: AsyncEngine) -> list[Any]:
    a = schema.mcp_audit.c
    async with engine.connect() as conn:
        return list(await conn.execute(sa.select(schema.mcp_audit).order_by(a.id)))


async def test_it_needs_act_and_is_shown_only_with_it(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, passes: Passes
) -> None:
    clock.advance(MANUAL_GAP_MS)
    reading = await token_for(engine, clock, Scope.LOGS)
    async with connect(mcp_app, reading) as client:
        assert "run_pass" not in [tool.name for tool in (await client.list_tools()).tools]
    assert await refusal(mcp_app, reading, "run_pass") == "scope"
    await settle()
    assert passes.count == 1
    acting = await token_for(engine, clock, Scope.ACT)
    async with connect(mcp_app, acting) as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert listed["run_pass"].annotations == ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    )


async def test_an_admitted_pass_runs_and_the_answer_says_where_to_see_it(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, passes: Passes
) -> None:
    clock.advance(MANUAL_GAP_MS)
    token = await token_for(engine, clock, Scope.ACT)
    result = await call(mcp_app, token, "run_pass")
    assert not result.is_error
    structured, summary = parts(result)
    assert structured == {"at_ms": clock.now_ms}
    assert "overview" in summary and "background" in summary
    await settle()
    assert passes.count == 2


async def test_a_second_request_within_a_minute_is_busy(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, passes: Passes
) -> None:
    token = await token_for(engine, clock, Scope.ACT)
    result = await call(mcp_app, token, "run_pass")
    structured, summary = parts(result)
    assert result.is_error and structured["code"] == "busy"
    assert summary == "The last pass ended less than a minute ago; ask again once it has been one."
    clock.advance(MANUAL_GAP_MS)
    assert not (await call(mcp_app, token, "run_pass")).is_error
    await settle()
    assert await refusal(mcp_app, token, "run_pass") == "busy"
    assert passes.count == 2


async def test_a_request_while_another_holds_the_lease_is_busy(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, passes: Passes
) -> None:
    clock.advance(MANUAL_GAP_MS)
    async with engine.begin() as conn:
        await set_setting(
            conn, "lease.run", {"holder": "run-once", "expires_ms": clock.now_ms + 60_000}
        )
    token = await token_for(engine, clock, Scope.ACT)
    result = await call(mcp_app, token, "run_pass")
    structured, summary = parts(result)
    assert result.is_error and structured["code"] == "busy"
    assert summary == "A pass is running now; overview shows what it found once it ends."
    await settle()
    assert passes.count == 1


async def test_past_ten_in_an_hour_it_is_busy(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, passes: Passes
) -> None:
    token = await token_for(engine, clock, Scope.ACT)
    for _ in range(10):
        clock.advance(MANUAL_GAP_MS)
        assert not (await call(mcp_app, token, "run_pass")).is_error
        await settle()
    clock.advance(MANUAL_GAP_MS)
    result = await call(mcp_app, token, "run_pass")
    structured, summary = parts(result)
    assert result.is_error and structured["code"] == "busy"
    assert summary == (
        "Ten passes were asked for in the last hour, the most allowed; ask again later."
    )
    assert passes.count == 11


async def test_without_a_running_scheduler_it_refuses_with_a_fixed_sentence(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await token_for(engine, clock, Scope.ACT)
    result = await call(mcp_app, token, "run_pass")
    structured, summary = parts(result)
    assert result.is_error and structured["code"] == "not_found" and summary == NOT_WATCHING
    # Made, but stopped, as while the hub shuts down.
    mcp_app.state.scheduler = Scheduler(
        engine, {}, interval=lambda: asyncio.sleep(0, 300), run=Passes(), sleep=asleep
    )
    result = await call(mcp_app, token, "run_pass")
    assert parts(result) == ({"code": "not_found", "detail": NOT_WATCHING}, NOT_WATCHING)


async def test_every_call_is_audited(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, passes: Passes
) -> None:
    token = await token_for(engine, clock, Scope.ACT)
    reading = await token_for(engine, clock, Scope.LOGS)
    await call(mcp_app, token, "run_pass")
    clock.advance(MANUAL_GAP_MS)
    await call(mcp_app, token, "run_pass")
    await call(mcp_app, reading, "run_pass")
    rows = await audit_rows(engine)
    assert [(r.tool, r.target, r.outcome, r.error_code) for r in rows] == [
        ("run_pass", None, "refused", "busy"),
        ("run_pass", None, "ok", None),
        ("run_pass", None, "refused", "scope"),
    ]
    assert all(r.result_bytes > 0 for r in rows)


async def test_a_pass_asked_for_is_a_real_pass_under_the_runner_s_lease(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    scheduler = Scheduler(
        engine,
        {},
        interval=lambda: asyncio.sleep(0, 300),
        run=LocalRuns(box),
        sleep=asleep,
        clock=clock,
    )
    mcp_app.state.scheduler = scheduler
    await scheduler.start()

    async def recorded() -> int:
        async with engine.connect() as conn:
            count = sa.select(sa.func.count()).select_from(schema.runs)
            return int((await conn.execute(count)).scalar_one())

    async def until(count: int) -> None:
        for _ in range(500):
            if await recorded() == count:
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"{count} passes were not recorded")

    try:
        await until(1)
        clock.advance(MANUAL_GAP_MS)
        token = await token_for(engine, clock, Scope.ACT)
        assert not (await call(mcp_app, token, "run_pass")).is_error
        await until(2)
        async with engine.connect() as conn:
            lease = schema.settings.c.key == "lease.run"
            assert (await conn.execute(sa.select(schema.settings).where(lease))).first() is None
    finally:
        await scheduler.stop()
