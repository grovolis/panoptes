"""Housekeeping forgets a stream whose container is gone: when, what holds it, what goes with it
and what still reads without it."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import AsyncClient
from mcp.types import CallToolResult
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from fakes.mcp_client import connect
from panoptes.auth.grants import Scope
from panoptes.db import schema
from panoptes.store import stories
from panoptes.store.grants import create_token_grant
from panoptes.store.housekeeping import housekeep
from panoptes.store.settings import set_pipeline_settings
from seed import DAY, MIN, H, Seed

NOW = 1_800_000_000_000

# What the owner keeps on a stream, each of which holds it; a stream that is forgotten has none.
OWNERS = frozenset({"facts", "ignore_rules", "quiet_hours", "routines", "watches"})


def _pointing_at(target: sa.Table) -> list[tuple[sa.Table, sa.Column[Any]]]:
    return sorted(
        (
            (table, key.parent)
            for table in schema.metadata.tables.values()
            for key in table.foreign_keys
            if key.column.table is target
        ),
        key=lambda found: found[0].name,
    )


# Every column that points at a stream or at an issue, read from the schema, so that a table
# added later is followed here without being named.
BY_STREAM = _pointing_at(schema.streams)
BY_ISSUE = _pointing_at(schema.issues)


async def hanging(engine: AsyncEngine, stream: int) -> dict[str, int]:
    """How many rows point at the stream or at one of its issues, for each column that can."""
    issues = sa.select(schema.issues.c.id).where(schema.issues.c.stream_id == stream)
    wanted = [(table, column, column == stream) for table, column in BY_STREAM]
    wanted += [(table, column, column.in_(issues)) for table, column in BY_ISSUE]
    found: dict[str, int] = {}
    async with engine.connect() as conn:
        for table, column, pointing in wanted:
            query = sa.select(sa.func.count()).select_from(table).where(pointing)
            found[f"{table.name}.{column.name}"] = int(await conn.scalar(query) or 0)
    return found


async def exists(engine: AsyncEngine, table: sa.Table, row_id: int) -> bool:
    async with engine.connect() as conn:
        return (await conn.scalar(sa.select(table.c.id).where(table.c.id == row_id))) is not None


async def gone(seed: Seed, source: int, name: str, days: float, **values: Any) -> int:
    row = {
        "gone": True,
        "status": "exited",
        "last_listed_ms": seed.now_ms - int(days * DAY),
        "last_event_ms": seed.now_ms - int(days * DAY),
    }
    return await seed.stream(source, name, **(row | values))


async def resolved(seed: Seed, source: int, stream: int | None, title: str, **values: Any) -> int:
    at = seed.now_ms - 9 * DAY
    row = {"status": "resolved", "resolved_ms": at, "last_seen_ms": at - DAY}
    return await seed.issue(source, stream, title, **(row | values))


async def story_of(seed: Seed, *issue_ids: int, **values: Any) -> int:
    story = await seed.insert(
        schema.stories, began_ms=seed.now_ms - 10 * DAY, created_ms=seed.now_ms - 10 * DAY, **values
    )
    async with seed.engine.connect() as conn:
        issues = schema.issues.c
        query = sa.select(issues.id, issues.onset_ms).where(issues.id.in_(issue_ids))
        onsets = (await conn.execute(query)).all()
    for issue, onset in onsets:
        await seed.put(
            schema.story_members,
            story_id=story,
            issue_id=issue,
            onset_ms=onset,
            joined_by="together",
        )
    return story


class Filled:
    """A stream with a row in every table that can point at it or at its one issue, and the rows
    that record the past and outlive it."""

    def __init__(self) -> None:
        self.stream = 0
        self.issue = 0
        self.story = 0
        self.digest = 0
        self.alert = 0
        self.call = 0
        self.audit = 0
        self.window = 0


async def fill(seed: Seed, source: int, stream: int, title: str) -> Filled:
    held = Filled()
    held.stream = stream
    hour = seed.now_ms - seed.now_ms % H - 9 * DAY
    held.issue = issue = await resolved(seed, source, stream, title)
    await seed.insert(schema.issue_samples, issue_id=issue, at_ms=hour, slot="first", text="a line")
    await seed.insert(
        schema.issue_windows,
        issue_id=issue,
        stream_id=stream,
        onset_ms=hour,
        lines=[[hour, "a line"]],
        before=0,
        after=0,
        last_ms=hour,
        created_ms=hour,
    )
    await seed.insert(schema.issue_events, issue_id=issue, at_ms=hour, type="resolved", detail={})
    await seed.spell(issue, hour, hour)
    await seed.put(schema.issue_hours, issue_id=issue, hour_ms=hour, count=3)
    await seed.put(schema.alert_queue, issue_id=issue, queued_ms=hour)
    held.story = await story_of(seed, issue, resolved_ms=seed.now_ms - 9 * DAY)
    await seed.suggestion("about_an_issue", f"issue:{issue}", source_id=source, issue_id=issue)
    await seed.insert(schema.spot_checks, week="2026-11-30", issue_id=issue, created_ms=hour)
    await seed.insert(schema.fixes, issue_id=issue, resolved_ms=hour, at_ms=hour, text="New disk.")
    # A watch made from the issue on a topic, which outlives it and holds no stream.
    await seed.insert(
        schema.watches,
        scope="topic",
        topic="Job failures",
        title="Job failures",
        loud="alert",
        cadence="once",
        origin="owner",
        from_issue_id=issue,
        created_ms=hour,
        changed_ms=hour,
    )
    await seed.insert(
        schema.conversations,
        issue_id=issue,
        member_ids=[issue],
        data="{}",
        privacy="standard",
        hidden={},
        model="synthetic-model",
        created_ms=hour,
        updated_ms=hour,
    )

    await seed.hours(stream, hour, 12, 2)
    await seed.put(schema.stream_read_hours, stream_id=stream, hour_ms=hour)
    await seed.insert(
        schema.stream_changes, stream_id=stream, at_ms=hour, kind="image_changed", detail={}
    )
    await seed.put(
        schema.patterns,
        stream_id=stream,
        fingerprint="f" * 32,
        count=4,
        first_seen_ms=hour,
        last_seen_ms=hour,
    )
    await seed.insert(
        schema.bursts, stream_id=stream, fingerprint="", start_ms=hour, end_ms=hour + MIN, lines=3
    )
    await seed.insert(
        schema.spikes,
        stream_id=stream,
        start_ms=hour,
        last_ms=hour,
        lines=900,
        usual=10,
        times_usual=90,
        top=[],
        created_ms=hour,
    )
    held.window = await seed.insert(
        schema.maintenance_windows,
        start_ms=hour,
        end_ms=hour + 15 * MIN,
        limit_ms=hour + H,
        settled_ms=hour + H,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=held.window,
        source_id=source,
        stream_id=stream,
        kind="container_restarted",
        at_ms=hour,
        detected_ms=hour,
    )
    await seed.suggestion("about_a_stream", f"stream:{stream}", source_id=source, stream_id=stream)
    await seed.suggestion(
        "about_a_stream",
        f"stream:{stream}:decided",
        source_id=source,
        stream_id=stream,
        status="dismissed",
        decided_ms=seed.now_ms - DAY,
    )

    held.alert = await seed.notification("alert", seed.now_ms - 9 * DAY, stream_id=stream)
    await seed.put(
        schema.notification_issues, notification_id=held.alert, issue_id=issue, role="sent"
    )
    await seed.delivery(held.alert, "sent", sent_ms=seed.now_ms - 9 * DAY)
    held.call = await seed.call(seed.now_ms - 9 * DAY, None, "list")
    await seed.update(schema.model_calls, held.call, stream_id=stream)
    held.audit = await seed.insert(
        schema.mcp_audit, tool="get", target=f"issue:{issue}", outcome="ok", at_ms=seed.now_ms - DAY
    )
    held.digest = await seed.insert(
        schema.digests,
        period_start_ms=seed.now_ms - 10 * DAY,
        period_end_ms=seed.now_ms - 9 * DAY - stream,
        created_ms=seed.now_ms - 9 * DAY,
        kind="list",
        items=[
            {
                "issue_id": issue,
                "title": title,
                "source": "nas",
                "stream": "job",
                "category": "new",
                "severity": "digest",
                "count": 3,
                "summary": "It failed once.",
            }
        ],
        counts={},
    )
    return held


async def test_a_stream_gone_for_longer_than_the_period_is_forgotten_with_all_that_hangs_from_it(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    old = await fill(seed, source, await gone(seed, source, "job-old", 8), "old failed")
    recent = await fill(seed, source, await gone(seed, source, "job-recent", 6), "recent failed")
    live = await fill(seed, source, await seed.stream(source, "app"), "app failed")
    seeded = await hanging(engine, old.stream)
    # Every column that can point at a stream or an issue does, but for what would hold it.
    assert {name for name, rows in seeded.items() if not rows} == {
        f"{table}.stream_id" for table in OWNERS
    }
    before = {kept.stream: await hanging(engine, kept.stream) for kept in (recent, live)}

    pruned = await housekeep(engine, NOW)

    assert pruned.gone_streams == 1
    assert not await exists(engine, schema.streams, old.stream)
    assert not await exists(engine, schema.issues, old.issue)
    assert not any((await hanging(engine, old.stream)).values())
    for kept in (recent, live):
        assert await exists(engine, schema.streams, kept.stream)
        assert await hanging(engine, kept.stream) == before[kept.stream]
    # What records the past stays, no longer naming the stream.
    for table, row_id in (
        (schema.digests, old.digest),
        (schema.notifications, old.alert),
        (schema.model_calls, old.call),
        (schema.mcp_audit, old.audit),
        (schema.maintenance_windows, old.window),
        (schema.stories, old.story),
    ):
        assert await exists(engine, table, row_id), table.name
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(schema.deliveries)) == 3
        # Nothing is left pointing at a row that is not there.
        assert (await conn.exec_driver_sql("PRAGMA foreign_key_check")).all() == []


@pytest.mark.parametrize(
    ("days", "values"),
    [
        (6, {}),
        # Seven days to the millisecond is not yet more than seven.
        (7, {}),
        # A stream that is still listed, though its host has not been read for a month.
        (30, {"gone": False}),
    ],
)
async def test_a_stream_gone_for_less_or_not_gone_stays(
    engine: AsyncEngine, days: int, values: dict[str, Any]
) -> None:
    seed = Seed(engine, NOW)
    stream = await gone(seed, await seed.source(), "job", days, **values)
    assert (await housekeep(engine, NOW)).gone_streams == 0
    assert await exists(engine, schema.streams, stream)


async def test_the_nights_log_counts_the_streams_forgotten(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    for name in ("one", "two"):
        await gone(seed, source, name, 8)
    with caplog.at_level(logging.INFO, logger="panoptes.store.housekeeping"):
        await housekeep(engine, NOW)
    (record,) = [r for r in caplog.records if r.name == "panoptes.store.housekeeping"]
    assert record.getMessage().endswith(
        "2 streams whose container had gone and 0 resolved issues of noise nobody touched."
    )


async def test_the_period_is_the_owners_setting(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    two, four = await gone(seed, source, "two", 2), await gone(seed, source, "four", 4)
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_gone_days": 3})
    assert (await housekeep(engine, NOW)).gone_streams == 1
    assert await exists(engine, schema.streams, two)
    assert not await exists(engine, schema.streams, four)


type Hold = Callable[[Seed, int, int], Awaitable[Callable[[], Awaitable[None]]]]


def _row(table: sa.Table, *, of_source: bool = False, **values: Any) -> Hold:
    """A hold that is a row of the owner's, let go by deleting it."""

    async def hold(seed: Seed, source: int, stream: int) -> Callable[[], Awaitable[None]]:
        named = {"source_id": source} if of_source else {}
        row_id = await seed.insert(table, stream_id=stream, **named, **values)

        async def release() -> None:
            async with seed.engine.begin() as conn:
                await conn.execute(sa.delete(table).where(table.c.id == row_id))

        return release

    return hold


def _open_issue(status: str) -> Hold:
    async def hold(seed: Seed, source: int, stream: int) -> Callable[[], Awaitable[None]]:
        issue = await seed.issue(source, stream, "still failing", status=status)

        async def release() -> None:
            await seed.update(schema.issues, issue, status="resolved", resolved_ms=seed.now_ms)

        return release

    return hold


HOLDS: dict[str, Hold] = {
    "an issue not looked at": _open_issue("untriaged"),
    "an open issue": _open_issue("open"),
    "a muted issue": _open_issue("muted"),
    "a fact": _row(
        schema.facts,
        of_source=True,
        text="The job warns on purpose.",
        created_ms=NOW - 40 * DAY,
        origin="owner",
        counted_from_ms=NOW - 40 * DAY,
    ),
    "an ignore rule": _row(schema.ignore_rules, kind="stream", value="", created_ms=NOW - 40 * DAY),
    "quiet hours": _row(
        schema.quiet_hours,
        weekdays=127,
        start_minute=120,
        minutes=60,
        created_ms=NOW - 40 * DAY,
        origin="owner",
    ),
    "a watch": _row(
        schema.watches,
        of_source=True,
        scope="stream",
        title="job",
        loud="alert",
        cadence="once",
        origin="owner",
        created_ms=NOW - 40 * DAY,
        changed_ms=NOW - 40 * DAY,
    ),
    "a routine": _row(
        schema.routines,
        of_source=True,
        fingerprint="",
        members=[],
        name="Backup",
        period_minutes=1440,
        weekdays=127,
        phase_minute=0,
        tolerance_minutes=5,
        usual_minutes=10,
        long_minutes=12,
        on_miss="digest",
        origin="suggestion",
        created_ms=NOW - 40 * DAY,
    ),
}


@pytest.mark.parametrize("name", list(HOLDS))
async def test_what_the_owner_keeps_on_a_stream_holds_it_until_it_is_let_go(
    engine: AsyncEngine, name: str
) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    held = await fill(seed, source, await gone(seed, source, "job", 40), "job failed")
    release = await HOLDS[name](seed, source, held.stream)
    before = await hanging(engine, held.stream)

    assert (await housekeep(engine, NOW)).gone_streams == 0
    # Held whole: nothing of it went.
    assert await hanging(engine, held.stream) == before

    await release()
    assert (await housekeep(engine, NOW + DAY)).gone_streams == 1
    assert not await exists(engine, schema.streams, held.stream)
    assert not any((await hanging(engine, held.stream)).values())


@pytest.mark.parametrize("origin", ["owner", "suggestion"])
async def test_a_pin_does_not_hold_a_stream_and_goes_with_it(
    engine: AsyncEngine, origin: str
) -> None:
    # Tuning lists no pin of a gone stream, so one that held could never be let go.
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await gone(seed, source, "job", 8, pin="alert", pin_origin=origin)
    pinned = await fill(seed, source, stream, "job failed")
    await seed.insert(
        schema.stream_changes,
        stream_id=stream,
        at_ms=NOW - 20 * DAY,
        kind="pinned",
        detail={"pin": "alert", "from": None, "by": origin},
    )
    assert (await housekeep(engine, NOW)).gone_streams == 1
    assert not await exists(engine, schema.streams, pinned.stream)
    assert not any((await hanging(engine, pinned.stream)).values())


async def test_a_suggestion_about_the_stream_goes_with_it_and_one_about_its_host_stays(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await gone(seed, source, "job", 8)
    about_stream = await seed.suggestion("pin", "a", source_id=source, stream_id=stream)
    about_host = await seed.suggestion("quiet", "b", source_id=source)
    await housekeep(engine, NOW)
    assert not await exists(engine, schema.suggestions, about_stream)
    assert await exists(engine, schema.suggestions, about_host)


async def test_a_story_that_loses_its_members_is_over_and_goes_as_any_story_does(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    one = await resolved(seed, source, await gone(seed, source, "one", 8), "one failed")
    two = await resolved(seed, source, await gone(seed, source, "two", 8), "two failed")
    stays = await resolved(seed, source, await seed.stream(source, "app"), "app failed")
    emptied = await story_of(seed, one, two)
    thinned = await story_of(seed, one, stays, resolved_ms=NOW - 9 * DAY)

    assert (await housekeep(engine, NOW)).gone_streams == 2

    async with engine.begin() as conn:
        members = schema.story_members.c
        left = (await conn.execute(sa.select(members.story_id, members.issue_id))).all()
        assert [tuple(row) for row in left] == [(thinned, stays)]
        assert await stories.list_stories(conn, now_ms=NOW) == []
        for story in (emptied, thinned):
            assert await stories.read_story(conn, story, now_ms=NOW) is not None
        await stories.settle(conn, now_ms=NOW)
    # Over from the pass after, and pruned as long after that as any story.
    assert (await housekeep(engine, NOW + 89 * DAY)).stories == 1
    assert await exists(engine, schema.stories, emptied)
    assert (await housekeep(engine, NOW + 91 * DAY)).stories == 1
    assert not await exists(engine, schema.stories, emptied)


async def test_an_interrupted_night_leaves_no_stream_half_forgotten(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    first = await fill(seed, source, await gone(seed, source, "first", 8), "first failed")
    second = await fill(seed, source, await gone(seed, source, "second", 8), "second failed")
    whole = await hanging(engine, second.stream)

    async def stop_after_the_first() -> None:
        if not await exists(engine, schema.streams, first.stream):
            raise RuntimeError("stopped")

    with pytest.raises(RuntimeError, match="stopped"):
        await housekeep(engine, NOW, between_chunks=stop_after_the_first)
    assert not any((await hanging(engine, first.stream)).values())
    assert await exists(engine, schema.streams, second.stream)
    assert await hanging(engine, second.stream) == whole

    assert (await housekeep(engine, NOW)).gone_streams == 1
    assert not any((await hanging(engine, second.stream)).values())


@pytest.mark.parametrize("what", ["listed again", "given a rule"])
async def test_a_stream_that_comes_back_or_is_held_while_the_night_runs_stays(
    engine: AsyncEngine, what: str
) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    first, second = await gone(seed, source, "first", 8), await gone(seed, source, "second", 8)
    done = False

    async def a_pass_between() -> None:
        nonlocal done
        if done or await exists(engine, schema.streams, first):
            return
        done = True
        if what == "listed again":
            await seed.update(schema.streams, second, gone=False, last_listed_ms=NOW)
        else:
            await HOLDS["an ignore rule"](seed, source, second)

    pruned = await housekeep(engine, NOW, between_chunks=a_pass_between)
    assert pruned.gone_streams == 1
    assert done and await exists(engine, schema.streams, second)


async def test_many_streams_are_forgotten_in_one_night(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("panoptes.store.housekeeping.CHUNK", 3)
    seed = Seed(engine, NOW)
    source = await seed.source()
    # A held one among them, which each read of the next few must step over.
    held = await gone(seed, source, "held", 8)
    await HOLDS["an ignore rule"](seed, source, held)
    for n in range(7):
        await gone(seed, source, f"job-{n}", 8)
    marks = 0

    async def between() -> None:
        nonlocal marks
        marks += 1

    assert (await housekeep(engine, NOW, between_chunks=between)).gone_streams == 7
    async with engine.connect() as conn:
        assert (await conn.scalars(sa.select(schema.streams.c.id))).all() == [held]
    # Room for a pass after each stream, beyond what a night with nothing to forget leaves.
    busy, marks = marks, 0
    assert (await housekeep(engine, NOW, between_chunks=between)).gone_streams == 0
    assert busy - marks == 7


# --- what still reads --------------------------------------------------------------------------

PAGES = (
    "/api/dashboard",
    "/api/attention",
    "/api/digests",
    "/api/handled",
    "/api/issues",
    "/api/issues/table",
    "/api/issues/problems",
    "/api/stories",
    "/api/suggestions",
    "/api/tuning",
    "/api/sources",
    "/api/sources/streams",
    "/api/sources/lanes",
    "/api/timeline",
    "/api/maintenance",
    "/api/diagnostics",
    "/api/settings/spend",
    "/api/settings/notifications/deliveries",
)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def test_the_pages_still_answer_and_a_forgotten_issue_is_a_missing_one(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    source = await seed.source()
    old = await fill(seed, source, await gone(seed, source, "job", 8), "job failed")
    await fill(seed, source, await seed.stream(source, "app"), "app failed")
    pages = (
        *PAGES,
        f"/api/digests/{old.digest}",
        f"/api/stories/{old.story}",
        f"/api/sources/{source}/changes",
        f"/api/changes?since_ms={clock.now_ms - 7 * DAY}",
        "/api/sources/reach",
    )
    before = {page: (await signed_in.get(page)).status_code for page in pages}
    assert {page for page, status in before.items() if status != 200} == set()
    assert (await signed_in.get(f"/api/issues/{old.issue}")).status_code == 200

    assert (await housekeep(engine, clock.now_ms)).gone_streams == 1

    assert {page: (await signed_in.get(page)).status_code for page in pages} == before
    digest = (await signed_in.get(f"/api/digests/{old.digest}")).json()
    assert [item["issue_id"] for item in digest["items"]] == [old.issue]
    forgotten = await signed_in.get(f"/api/issues/{old.issue}")
    never = await signed_in.get("/api/issues/999999")
    assert (forgotten.status_code, forgotten.json()) == (never.status_code, never.json())
    assert forgotten.status_code == 404
    for address in (f"/api/streams/{old.stream}/hours", f"/api/streams/{old.stream}/logs"):
        assert (await signed_in.get(address)).status_code == 404


async def test_the_tools_of_programs_still_answer(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    source = await seed.source()
    old = await fill(seed, source, await gone(seed, source, "job", 8), "job failed")
    live = await fill(seed, source, await seed.stream(source, "app"), "app failed")
    still = await seed.issue(source, live.stream, "app is failing", status="open")
    async with engine.begin() as conn:
        _, token = await create_token_grant(
            conn,
            name="Laptop agent",
            scopes=frozenset({Scope.READ}),
            privacy="standard",
            audience="lan",
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )

    async def call(tool: str, **arguments: Any) -> CallToolResult:
        async with connect(mcp_app, token) as client:
            return await client.call_tool(tool, arguments)

    assert not (await call("get", kind="issue", id=old.issue)).is_error

    assert (await housekeep(engine, clock.now_ms)).gone_streams == 1

    overview = await call("overview")
    assert not overview.is_error
    listed = await call("list_issues")
    assert not listed.is_error and listed.structured_content is not None
    assert [issue["id"] for issue in listed.structured_content["issues"]] == [still]
    forgotten = await call("get", kind="issue", id=old.issue)
    never = await call("get", kind="issue", id=999_999)
    assert forgotten.is_error and never.is_error
    assert forgotten.structured_content == {
        "code": "not_found",
        "detail": f"There is no issue {old.issue}.",
    }
    assert never.structured_content == {"code": "not_found", "detail": "There is no issue 999999."}
    digest = await call("get", kind="digest", id=old.digest)
    assert not digest.is_error and digest.structured_content is not None
    assert [item["issue_id"] for item in digest.structured_content["items"]] == [old.issue]
    assert not (await call("get", kind="story", id=old.story)).is_error
    assert not (await call("get", kind="issue", id=live.issue)).is_error
