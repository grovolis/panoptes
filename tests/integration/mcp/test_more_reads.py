"""The reads an assistant asked for after a week on a real hub: list_issues narrowed by severity,
topic, story and text and sorted by count or last sighting; the streams, stories and digests
listed with their ids; the hub's figures over days; paging a story's members and a digest's items;
what each verdict said; times in the hub's zone; and why a quiet hub has so many issues open."""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from test_read_tools import Reader, a_story, answer, issue_row, issues_in_bulk, refused, token_for

from accounts import Clock
from panoptes.db import schema
from panoptes.store.notify import set_notification_settings
from seed import MIN, H, Seed

ZONE = "Pacific/Auckland"


@pytest.fixture
async def reader(mcp_app: FastAPI, engine: AsyncEngine, clock: Clock) -> Reader:
    return Reader(mcp_app, await token_for(engine, clock))


async def in_zone(engine: AsyncEngine) -> ZoneInfo:
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": ZONE})
    return ZoneInfo(ZONE)


def at(ms: int, zone: ZoneInfo) -> str:
    return datetime.fromtimestamp(ms / 1000, zone).isoformat(timespec="seconds")


# --- list_issues -------------------------------------------------------------------------------


async def test_list_issues_rows_carry_topic_story_and_a_time_in_the_hub_s_zone(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    zone = await in_zone(engine)
    seed = Seed(engine, clock.now_ms)
    nas, pi = await seed.source("nas"), await seed.source("pi")
    one = await seed.issue(nas, None, "nas went quiet", status="new", topic="Power cut")
    two = await seed.issue(pi, None, "pi went quiet", status="new")
    story = await a_story(seed, [one, two], title="Both hosts lost power", related=True)
    structured, _ = await answer(reader, "list_issues")
    rows = {row["id"]: row for row in structured["issues"]}
    assert rows[one]["untrusted"]["topic"] == "Power cut"
    assert "topic" not in rows[two]["untrusted"]
    assert rows[one]["story_id"] == rows[two]["story_id"] == story
    assert rows[one]["last_seen_at"] == at(rows[one]["last_seen_ms"], zone)
    assert rows[one]["last_seen_at"].endswith("+13:00")


async def test_list_issues_narrows_by_min_severity_topic_story_and_text(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    alert = await seed.issue(nas, None, "disk full on sda", severity="alert", topic="Disk")
    digest = await seed.issue(nas, None, "slow query", severity="digest", topic="disk")
    harmless = await seed.issue(nas, None, "healthcheck ok", severity="ignore", topic="Noise")
    unjudged = await seed.issue(nas, None, "new thing", status="new")
    other = await seed.issue(nas, None, "other thing", status="new")
    story = await a_story(seed, [digest, unjudged], title="Together", related=True)

    async def ids(**arguments: Any) -> set[int]:
        structured, _ = await answer(reader, "list_issues", **arguments)
        return {row["id"] for row in structured["issues"]}

    # Below the severity asked for is left out; what is not judged yet is kept.
    assert await ids(min_severity="digest") == {alert, digest, unjudged, other}
    assert await ids(min_severity="alert") == {alert, unjudged, other}
    assert harmless in await ids()
    # A topic matches whole, whatever its case.
    assert await ids(topic="DISK") == {alert, digest}
    assert await ids(story=story) == {digest, unjudged}
    # Text matches the title or the topic, its wildcards as typed.
    assert await ids(q="SDA") == {alert}
    assert await ids(q="nois") == {harmless}
    assert await ids(q="%") == set()
    for wrong, named in (
        ({"min_severity": "ignore"}, "min_severity"),
        ({"q": ""}, "q"),
        ({"q": "x" * 201}, "q"),
        ({"topic": "x" * 201}, "topic"),
        ({"story": 0}, "story"),
        ({"sort": "random"}, "sort"),
        ({"sort": "count", "cursor": "12"}, "cursor"),
        ({"cursor": "3.12"}, "cursor"),
    ):
        structured, summary = await refused(reader, "list_issues", wrong)
        assert structured["code"] == "invalid"
        assert named in summary


async def test_list_issues_sorts_by_count_and_last_seen_and_pages_each_way(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    nas = await Seed(engine, clock.now_ms).source("nas")
    rows = [
        # Ties of count and of last sighting, so that the cursor must carry the id too.
        issue_row(clock.now_ms, nas, None, n, count=n % 7, last_seen_ms=clock.now_ms - (n % 5) * H)
        for n in range(40)
    ]
    await issues_in_bulk(engine, rows)
    for sort, key in (("count", "count"), ("last_seen", "last_seen_ms")):
        seen: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            arguments: dict[str, Any] = {"sort": sort, "limit": 7}
            if cursor is not None:
                arguments["cursor"] = cursor
            structured, summary = await answer(reader, "list_issues", **arguments)
            assert structured["sort"] == sort
            seen += structured["issues"]
            assert structured["omitted"] == 40 - len(seen)
            cursor = structured.get("cursor")
            if cursor is None:
                break
            assert f"cursor {cursor}" in summary
        assert len({row["id"] for row in seen}) == 40
        assert [(row[key], row["id"]) for row in seen] == sorted(
            ((row[key], row["id"]) for row in seen), reverse=True
        )


async def test_list_issues_counts_a_story_s_members_however_far_back_they_began(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    members = [await seed.issue(nas, None, f"member {n}", status="new") for n in range(3)]
    story = await a_story(seed, members, title="Three", related=True)
    structured, _ = await answer(reader, "list_issues", story=story, status="all", limit=2)
    assert structured["omitted"] == 1
    assert {row["story_id"] for row in structured["issues"]} == {story}
    assert len(structured["issues"]) == 2
    # Not a story's member in its present beginning: it began again since.
    async with engine.begin() as conn:
        await conn.execute(
            schema.issues.update()
            .where(schema.issues.c.id == members[0])
            .values(onset_ms=clock.now_ms + MIN)
        )
    structured, _ = await answer(reader, "list_issues", story=story)
    assert members[0] not in {row["id"] for row in structured["issues"]}


# --- get: pages and history --------------------------------------------------------------------


async def test_get_pages_a_story_s_members_and_a_digest_s_items_with_a_cursor(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    rows = [
        issue_row(clock.now_ms, nas, None, n, status="new", onset_ms=clock.now_ms)
        for n in range(60)
    ]
    await issues_in_bulk(engine, rows)
    async with engine.connect() as conn:
        members = list(
            await conn.scalars(sa.select(schema.issues.c.id).order_by(schema.issues.c.id))
        )
    story = await a_story(seed, members, title="Sixty", related=True)
    seen: list[int] = []
    cursor: str | None = None
    while True:
        arguments: dict[str, Any] = {"kind": "story", "id": story}
        if cursor is not None:
            arguments["cursor"] = cursor
        structured, summary = await answer(reader, "get", **arguments)
        seen += [member["issue_id"] for member in structured["members"]]
        assert structured.get("start", 0) + len(structured["members"]) + structured["omitted"] == 60
        assert "60 issues" in summary
        cursor = structured.get("cursor")
        if cursor is None:
            break
        assert f"cursor {cursor}" in summary
    assert sorted(seen) == members

    item = {"issue_id": 1, "title": "x" * 300, "source": "nas", "category": "open", "count": 1}
    digest = await seed.insert(
        schema.digests,
        period_start_ms=clock.now_ms - 24 * H,
        period_end_ms=clock.now_ms,
        created_ms=clock.now_ms,
        kind="list",
        items=[{**item, "issue_id": n} for n in range(1, 101)],
        counts={},
    )
    items: list[int] = []
    cursor = None
    while True:
        arguments = {"kind": "digest", "id": digest}
        if cursor is not None:
            arguments["cursor"] = cursor
        structured, _ = await answer(reader, "get", **arguments)
        items += [entry["issue_id"] for entry in structured["items"]]
        cursor = structured.get("cursor")
        if cursor is None:
            break
    assert items == list(range(1, 101))
    structured, _ = await refused(reader, "get", {"kind": "story", "id": story, "cursor": "x"})
    assert structured["code"] == "invalid"


async def test_get_tells_each_verdict_s_model_severities_and_words(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    zone = await in_zone(engine)
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    issue = await seed.issue(nas, None, "disk <n>% full", severity="alert")
    verdict = {
        "severity": "alert",
        "before": "digest",
        "by": "model",
        "reason": "worse",
        "model": "example-model",
        "said": "The disk is filling.",
    }
    for at_ms, type_, detail in (
        (clock.now_ms - 2 * H, "verdict", {"severity": "digest", "by": "template"}),
        (clock.now_ms - H, "verdict", verdict),
        (clock.now_ms - MIN, "resolved", {"by": "owner", "reason": "the owner's own words"}),
    ):
        await seed.insert(
            schema.issue_events, issue_id=issue, at_ms=at_ms, type=type_, detail=detail
        )
    structured, _ = await answer(reader, "get", kind="issue", id=issue)
    resolved, judged, first = structured["events"]
    assert judged == {
        "at_ms": clock.now_ms - H,
        "at": at(clock.now_ms - H, zone),
        "type": "verdict",
        "severity": "alert",
        "before": "digest",
        "by": "model",
        "untrusted": {"model": "example-model", "reason": "The disk is filling."},
    }
    assert first["severity"] == "digest" and "untrusted" not in first
    # The owner's reasons are not an assistant's to read.
    assert resolved["by"] == "owner" and "untrusted" not in resolved
    assert structured["first_seen_at"] == at(structured["first_seen_ms"], zone)
    assert structured["untrusted"]["title"] == "disk <n>% full"


# --- overview ----------------------------------------------------------------------------------


async def test_a_quiet_overview_with_many_issues_open_says_where_they_are(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    web, db = await seed.stream(nas, "web"), await seed.stream(nas, "db")
    await seed.run(clock.now_ms - 10 * MIN)
    rows = [issue_row(clock.now_ms, nas, web, n, severity="ignore", count=n) for n in range(12)] + [
        issue_row(clock.now_ms, nas, db, 100 + n, severity="digest") for n in range(3)
    ]
    await issues_in_bulk(engine, rows)
    structured, summary = await answer(reader, "overview")
    assert structured["state"] == "quiet"
    first, second = structured["noisy"][:2]
    assert (first["stream_id"], first["open"], first["ignore"]) == (web, 12, 12)
    assert first["untrusted"]["title"] == "pattern 11"
    assert (second["stream_id"], second["open"]) == (db, 3)
    assert f"12 are on stream {web}, 12 judged harmless" in summary
    assert structured["last_run_at"]


async def test_an_overview_that_needs_the_owner_or_has_few_open_names_no_noise(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    await seed.run(clock.now_ms - 10 * MIN)
    await issues_in_bulk(
        engine, [issue_row(clock.now_ms, nas, None, n, severity="ignore") for n in range(3)]
    )
    structured, _ = await answer(reader, "overview")
    assert structured["state"] == "quiet" and "noisy" not in structured
