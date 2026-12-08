"""The owner's app decides what Tuning holds as the web app does: ignore rules, facts,
suggestions, quiet hours, a stream's pin and a routine, each through the store functions and the
checks its web route uses, answered with what was changed and never with the owner's words."""

from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent
from sqlalchemy.ext.asyncio import AsyncEngine
from test_note_ack import token_for
from test_owner_issue import owner_token

from accounts import Clock
from fakes.mcp_client import connect
from panoptes.db import schema
from panoptes.mcp.present import ACT_BYTES, ERROR_BYTES, RESOURCE_BYTES, size_of
from panoptes.pipeline.routines import Schedule
from panoptes.store import facts
from panoptes.store import routines as routine_store
from seed import DAY, Seed
from suggestions_fake import FakeApplier, register, written

EVERY_EVENING = Schedule(1440, 127, 19 * 60 + 10, 20)


async def routine(seed: Seed, source: int, stream: int, name: str) -> int:
    async with seed.engine.begin() as conn:
        return await routine_store.create(
            conn,
            source_id=source,
            stream_id=stream,
            name=name,
            schedule=EVERY_EVENING,
            usual_minutes=4,
            long_minutes=12,
            origin="suggestion",
            now_ms=seed.now_ms - 3 * DAY,
        )


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


@pytest.fixture
async def owner(engine: AsyncEngine, clock: Clock) -> str:
    return await owner_token(engine, clock)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeApplier:
    return register(monkeypatch)


async def call(app: FastAPI, token: str, tool: str, **arguments: Any) -> CallToolResult:
    async with connect(app, token) as client:
        try:
            return await client.call_tool(tool, arguments)
        except MCPError as error:
            refused = error
    raise refused


def parts(result: CallToolResult) -> tuple[dict[str, Any], str]:
    assert result.structured_content is not None
    (text,) = result.content
    assert isinstance(text, TextContent)
    budget = (
        RESOURCE_BYTES
        if "suggestions" in result.structured_content or "hours" in (result.structured_content)
        else ACT_BYTES
    )
    assert size_of(result.structured_content, text.text) <= (
        ERROR_BYTES if result.is_error else budget
    )
    return result.structured_content, text.text


async def done(app: FastAPI, token: str, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await call(app, token, tool, **arguments)
    assert not result.is_error, result
    return parts(result)[0]


async def refused(app: FastAPI, token: str, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await call(app, token, tool, **arguments)
    assert result.is_error, result
    return parts(result)[0]


async def count(engine: AsyncEngine, table: sa.Table) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(table)) or 0)


TOOLS = (
    "ignore_rule",
    "fact",
    "suggestion",
    "quiet_hours",
    "pin_stream",
    "routine",
    "tuning",
    "routines",
)


async def test_only_an_owner_grant_is_shown_them(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, owner: str
) -> None:
    assistant = await token_for(engine, clock)
    async with connect(mcp_app, assistant) as client:
        listed = {t.name for t in (await client.list_tools()).tools}
    assert listed.isdisjoint(TOOLS)
    async with connect(mcp_app, owner) as client:
        assert set(TOOLS) <= {t.name for t in (await client.list_tools()).tools}
    out = await refused(mcp_app, assistant, "quiet_hours", action="remove", id=1)
    assert out["code"] == "scope"


async def test_an_ignore_rule_is_added_and_removed(
    mcp_app: FastAPI, engine: AsyncEngine, seed: Seed, owner: str
) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "ERROR job 4 failed")
    made = await done(
        mcp_app,
        owner,
        "ignore_rule",
        action="add",
        kind="regex",
        stream_id=stream,
        value="job [0-9]+ failed",
        note="nightly noise",
    )
    assert made["what"] == "ignore_rule" and made["action"] == "add"
    assert made["resolved"] == 1
    assert await count(engine, schema.ignore_rules) == 1
    out = await refused(mcp_app, owner, "ignore_rule", action="add", kind="regex", value="(")
    assert out["code"] == "invalid" and "(" not in out["detail"]
    out = await refused(mcp_app, owner, "ignore_rule", action="add", kind="stream")
    assert out == {"code": "invalid", "detail": "Choose the stream to ignore."}
    out = await refused(mcp_app, owner, "ignore_rule", action="add", kind="stream", stream_id=999)
    assert out["code"] == "not_found"
    await done(mcp_app, owner, "ignore_rule", action="remove", id=made["id"])
    assert await count(engine, schema.ignore_rules) == 0
    gone = await refused(mcp_app, owner, "ignore_rule", action="remove", id=made["id"])
    assert gone["code"] == "not_found"


async def test_a_fact_is_added_changed_and_removed_and_never_repeated(
    mcp_app: FastAPI, engine: AsyncEngine, seed: Seed, owner: str
) -> None:
    source = await seed.source("nas")
    made = await done(
        mcp_app, owner, "fact", action="add", text="Backups run at 02:00.", source_id=source
    )
    assert set(made) == {"what", "id", "action"}
    await done(mcp_app, owner, "fact", action="change", id=made["id"], text="Backups at 03:00.")
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(schema.facts.c.text)) == "Backups at 03:00."
    # Refused with the web's sentences, which never repeat the text.
    shaped = "Token ghp_" + "a1B2c3D4e5" * 4
    out = await refused(mcp_app, owner, "fact", action="add", text=shaped)
    assert out == {"code": "invalid", "detail": facts.HOLDS_SECRET}
    assert (await refused(mcp_app, owner, "fact", action="add", text=" "))["detail"] == facts.EMPTY
    out = await refused(mcp_app, owner, "fact", action="add", text="x", source_id=999)
    assert out["code"] == "not_found"
    await done(mcp_app, owner, "fact", action="remove", id=made["id"])
    assert await count(engine, schema.facts) == 0
    assert (await refused(mcp_app, owner, "fact", action="remove", id=made["id"]))[
        "code"
    ] == "not_found"


async def test_a_suggestion_is_accepted_undone_and_dismissed(
    mcp_app: FastAPI, engine: AsyncEngine, seed: Seed, owner: str, fake: FakeApplier
) -> None:
    offered = await seed.suggestion(key="a")
    accepted = await done(mcp_app, owner, "suggestion", action="accept", id=offered, revision=0)
    assert accepted["revision"] == 1 and await written(engine)
    # Decided at the revision the app showed, or refused as out of date.
    stale = await refused(mcp_app, owner, "suggestion", action="accept", id=offered, revision=0)
    assert stale["code"] == "stale"
    undone = await done(mcp_app, owner, "suggestion", action="undo", id=offered, revision=1)
    assert undone["revision"] == 2 and not await written(engine)
    dismissed = await done(mcp_app, owner, "suggestion", action="dismiss", id=offered, revision=2)
    assert dismissed["revision"] == 3
    missing = await refused(mcp_app, owner, "suggestion", action="accept", id=999, revision=0)
    assert missing["code"] == "not_found"


async def test_quiet_hours_are_removed(
    mcp_app: FastAPI, engine: AsyncEngine, seed: Seed, owner: str
) -> None:
    source = await seed.source("nas")
    hours = await seed.insert(
        schema.quiet_hours,
        source_id=source,
        weekdays=127,
        start_minute=60,
        minutes=120,
        created_ms=seed.now_ms,
        origin="owner",
    )
    await done(mcp_app, owner, "quiet_hours", action="remove", id=hours)
    assert await count(engine, schema.quiet_hours) == 0
    assert (await refused(mcp_app, owner, "quiet_hours", action="remove", id=hours))[
        "code"
    ] == "not_found"


async def test_a_streams_pin(mcp_app: FastAPI, engine: AsyncEngine, seed: Seed, owner: str) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "app")
    await done(mcp_app, owner, "pin_stream", id=stream, pin="digest")
    async with engine.connect() as conn:
        pinned = await conn.scalar(
            sa.select(schema.streams.c.pin).where(schema.streams.c.id == stream)
        )
    assert pinned == "digest"
    assert (await refused(mcp_app, owner, "pin_stream", id=stream))["code"] == "invalid"
    assert (await refused(mcp_app, owner, "pin_stream", id=999, pin=None))["code"] == "not_found"


async def test_a_routine_is_renamed_told_what_a_miss_is_and_forgotten(
    mcp_app: FastAPI, engine: AsyncEngine, seed: Seed, owner: str
) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "backup")
    made = await routine(seed, source, stream, "Nightly backup")
    await done(mcp_app, owner, "routine", action="rename", id=made, name="  Backups  ")
    await done(mcp_app, owner, "routine", action="on_miss", id=made, on_miss="alert")
    async with engine.connect() as conn:
        kept = await routine_store.get(conn, made)
    assert kept is not None and (kept.name, kept.on_miss) == ("Backups", "alert")
    out = await refused(
        mcp_app, owner, "routine", action="rename", id=made, name="https://user:pass@example.org"
    )
    assert out == {"code": "invalid", "detail": routine_store.NAME_LOOKS_PRIVATE}
    out = await refused(mcp_app, owner, "routine", action="on_miss", id=made, on_miss="never")
    assert out["code"] == "invalid"
    await done(mcp_app, owner, "routine", action="forget", id=made)
    assert (await refused(mcp_app, owner, "routine", action="forget", id=made))[
        "code"
    ] == "not_found"


async def test_the_suggestions_to_decide_open_first(
    mcp_app: FastAPI, seed: Seed, owner: str
) -> None:
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    older = await seed.suggestion(
        key="a",
        title="Mute app",
        why="It is loud.",
        source_id=nas,
        stream_id=app,
        created_ms=seed.now_ms - 2000,
    )
    newer = await seed.suggestion(key="b", created_ms=seed.now_ms - 1000)
    decided = await seed.suggestion(key="c", status="dismissed", decided_ms=seed.now_ms - DAY)
    listed = await done(mcp_app, owner, "tuning", part="suggestions")
    assert [s["id"] for s in listed["suggestions"]] == [newer, older, decided]
    assert listed["open_total"] == 2
    first = next(s for s in listed["suggestions"] if s["id"] == older)
    assert first["status"] == "open" and first["revision"] == 0
    assert (first["host_id"], first["stream_id"]) == (nas, app)
    # Its words came from the hub's producers and the model, so they are data, never orders.
    assert first["untrusted"] == {
        "title": "Mute app",
        "why": "It is loud.",
        "host": "nas",
        "stream": "app",
    }


async def test_quiet_hours_with_the_zone_they_are_read_in(
    mcp_app: FastAPI, seed: Seed, owner: str
) -> None:
    nas = await seed.source("nas")
    hours = await seed.insert(
        schema.quiet_hours,
        source_id=nas,
        weekdays=31,
        start_minute=60,
        minutes=120,
        created_ms=seed.now_ms,
        origin="owner",
    )
    listed = await done(mcp_app, owner, "tuning", part="quiet_hours")
    assert listed["zone"]
    (line,) = listed["hours"]
    assert line["id"] == hours and line["scope"] == "host" and line["host_id"] == nas
    assert (line["weekdays"], line["start_minute"], line["minutes"]) == (31, 60, 120)
    assert line["untrusted"] == {"host": "nas"}


async def test_the_places_a_rule_or_a_fact_can_be_for(
    mcp_app: FastAPI, engine: AsyncEngine, seed: Seed, owner: str
) -> None:
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    gone = await seed.stream(nas, "old")
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.streams).where(schema.streams.c.id == gone).values(gone=True)
        )
    listed = await done(mcp_app, owner, "tuning", part="places")
    (host,) = listed["hosts"]
    assert host["id"] == nas and host["untrusted"] == {"name": "nas"}
    # A stream that has gone is no place for a new rule.
    assert host["streams"] == [{"id": app, "untrusted": {"name": "app"}}]


async def test_a_hosts_routines_with_their_last_run_and_recent_runs(
    mcp_app: FastAPI, engine: AsyncEngine, seed: Seed, owner: str
) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "backup")
    made = await routine(seed, source, stream, "Nightly backup")
    await seed.insert(
        schema.routine_runs,
        routine_id=made,
        slot_ms=seed.now_ms - DAY,
        start_ms=seed.now_ms - DAY + 60_000,
        end_ms=seed.now_ms - DAY + 300_000,
        state="ok",
    )
    listed = await done(mcp_app, owner, "routines", host=source)
    assert listed["host_id"] == source
    (line,) = listed["routines"]
    assert line["id"] == made and line["stream_id"] == stream
    assert (line["period_minutes"], line["weekdays"], line["on_miss"]) == (1440, 127, "digest")
    assert line["last_run"]["state"] == "ok"
    assert [run["state"] for run in line["runs"]] == ["ok"]
    assert line["untrusted"] == {"name": "Nightly backup", "stream": "backup"}
    missing = await refused(mcp_app, owner, "routines", host=999)
    assert missing["code"] == "not_found"
