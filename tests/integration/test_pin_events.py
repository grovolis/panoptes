from typing import Any, Literal

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock
from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.db import schema
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.store import actions
from panoptes.store import pipeline as store
from panoptes.store.triage import recent_changes
from panoptes.store.views import issue_detail, read_dashboard
from seed import DAY, MIN, Seed

NOW = 1_800_000_000_000


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def pin_events(engine: AsyncEngine, issue_id: int) -> list[dict[str, Any]]:
    e = schema.issue_events.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(e.detail).where(e.issue_id == issue_id, e.type == "pinned").order_by(e.id)
        )
        return [dict(detail) for (detail,) in rows]


async def pin_changes(engine: AsyncEngine, stream_id: int) -> list[dict[str, Any]]:
    c = schema.stream_changes.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(c.detail).where(c.stream_id == stream_id, c.kind == "pinned").order_by(c.id)
        )
        return [dict(detail) for (detail,) in rows]


async def origin(engine: AsyncEngine, stream_id: int) -> str | None:
    async with engine.connect() as conn:
        found = await conn.execute(
            sa.select(schema.streams.c.pin_origin).where(schema.streams.c.id == stream_id)
        )
        value: str | None = found.scalar_one()
        return value


async def stream_pin(
    engine: AsyncEngine,
    stream_id: int,
    pin: str | None,
    now_ms: int = NOW,
    origin: Literal["owner", "suggestion"] = "owner",
) -> None:
    async with engine.begin() as conn:
        assert await actions.set_stream_pin(conn, stream_id, pin, now_ms, origin=origin)


async def test_an_issue_pin_records_who_and_what_it_replaced(seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x")
    async with seed.engine.begin() as conn:
        assert await actions.set_pin(conn, issue, "digest", NOW)
        assert await actions.set_pin(conn, issue, "alert", NOW + MIN)
    assert await pin_events(seed.engine, issue) == [
        {"pin": "digest", "from": None, "by": "owner"},
        {"pin": "alert", "from": "digest", "by": "owner"},
    ]


async def test_a_stream_pin_writes_a_change_and_its_origin(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await stream_pin(seed.engine, stream, "digest")
    assert await origin(seed.engine, stream) == "owner"
    assert await pin_changes(seed.engine, stream) == [
        {"pin": "digest", "from": None, "by": "owner"}
    ]
    await stream_pin(seed.engine, stream, "alert", NOW + MIN, origin="suggestion")
    assert await origin(seed.engine, stream) == "suggestion"
    assert (await pin_changes(seed.engine, stream))[1:] == [
        {"pin": "alert", "from": "digest", "by": "suggestion"}
    ]
    await stream_pin(seed.engine, stream, None, NOW + 2 * MIN)
    assert await origin(seed.engine, stream) is None
    assert (await pin_changes(seed.engine, stream))[2:] == [
        {"pin": None, "from": "alert", "by": "owner"}
    ]


async def test_setting_the_same_pin_again_writes_nothing(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await stream_pin(seed.engine, stream, "digest")
    await stream_pin(seed.engine, stream, "digest", NOW + MIN)
    assert len(await pin_changes(seed.engine, stream)) == 1
    await stream_pin(seed.engine, stream, "digest", NOW + 2 * MIN, origin="suggestion")
    assert await origin(seed.engine, stream) == "suggestion"
    assert (await pin_changes(seed.engine, stream))[1:] == [
        {"pin": "digest", "from": "digest", "by": "suggestion"}
    ]
    await stream_pin(seed.engine, stream, "digest", NOW + 3 * MIN, origin="suggestion")
    assert len(await pin_changes(seed.engine, stream)) == 2


async def test_clearing_a_pin_that_is_not_set_writes_nothing(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await stream_pin(seed.engine, stream, None)
    assert await pin_changes(seed.engine, stream) == []
    assert await origin(seed.engine, stream) is None


async def test_a_hand_pin_after_a_suggested_one_is_the_owners(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await stream_pin(seed.engine, stream, "digest", origin="suggestion")
    await stream_pin(seed.engine, stream, "digest", NOW + MIN)
    assert await origin(seed.engine, stream) == "owner"


async def test_a_pin_set_through_the_seed_is_the_owners(seed: Seed) -> None:
    source = await seed.source()
    assert await origin(seed.engine, await seed.stream(source, "a", pin="alert")) == "owner"
    assert await origin(seed.engine, await seed.stream(source, "b")) is None


async def test_a_restored_pin_is_the_owners(engine: AsyncEngine) -> None:
    fake = FakeDocker()
    fake.add(FakeContainer(id="1" * 12 + "0" * 52, name="app"))
    source = DockerSource(client_for(fake))
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "local", NOW - 10 * DAY, NOW - 7 * DAY)
        await store.add_pending_stream(conn, source_id, "app", "digest", [])
    try:
        await run_once(engine, {source_id: source}, now_ms=NOW, box=BOX)
    finally:
        await source.aclose()
    async with engine.connect() as conn:
        [stream] = list(await conn.execute(sa.select(schema.streams)))
    assert (stream.pin, stream.pin_origin) == ("digest", "owner")


async def test_pin_changes_are_not_told_to_the_model_nor_shown(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x")
    await stream_pin(seed.engine, stream, "digest", seed.now_ms - MIN)
    await seed.insert(
        schema.stream_changes,
        stream_id=stream,
        at_ms=seed.now_ms - 2 * MIN,
        kind="created",
        detail={},
    )
    async with seed.engine.connect() as conn:
        told = await recent_changes(conn, [stream], 10)
        detail = await issue_detail(conn, issue, now_ms=seed.now_ms)
        dashboard = await read_dashboard(
            conn, now_ms=seed.now_ms, day_start_ms=seed.now_ms - DAY, interval_seconds=300
        )
    assert [c.kind for c in told[stream]] == ["created"]
    assert detail is not None
    assert [c.kind for c in detail.changes] == ["created"]
    assert [a.text for a in dashboard.activity if a.kind == "change"] == [
        "app was started as a new container"
    ]


async def test_a_stream_pin_takes_the_write_lock_before_it_reads(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        statements.append(statement.split()[0].upper())

    # A read before the first write fails at once, not after a wait, if another connection
    # commits in between.
    sa.event.listen(seed.engine.sync_engine, "before_cursor_execute", record)
    try:
        await stream_pin(seed.engine, stream, "digest")
    finally:
        sa.event.remove(seed.engine.sync_engine, "before_cursor_execute", record)
    assert statements[0] == "UPDATE"
    assert statements.index("UPDATE") < statements.index("SELECT")


async def test_pinning_a_stream_that_is_not_there_is_refused(seed: Seed) -> None:
    async with seed.engine.begin() as conn:
        assert not await actions.set_stream_pin(conn, 999, "digest", NOW)
    assert await pin_changes(seed.engine, 999) == []
