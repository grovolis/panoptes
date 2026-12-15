"""The four reads, over rows written straight into the database, reached through the SDK's own
client: what each says, how it pages, what it hides and what it records."""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from mcp.client import Client
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from fakes.mcp_client import connect
from panoptes.auth.grants import Privacy, Scope
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.doctor import PROBE_EVERY_MS, Check, DoctorSnapshot
from panoptes.mcp.present import (
    DOCTOR_BYTES,
    ERROR_BYTES,
    GET_BYTES,
    LIST_BYTES,
    OVERVIEW_BYTES,
    size_of,
)
from panoptes.store.grants import create_token_grant
from panoptes.store.model import set_model_settings
from panoptes.store.notify import set_notification_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import get_pipeline_settings
from panoptes.store.views import read_attention, read_needs
from seed import DAY, MIN, H, Seed

BUDGETS = {
    "overview": OVERVIEW_BYTES,
    "list_issues": LIST_BYTES,
    "get": GET_BYTES,
    "doctor": DOCTOR_BYTES,
    "list": LIST_BYTES,
    "stats": LIST_BYTES,
}

HOST = "zqhost"
STREAM = "zqstream"
ADDRESS = "192.0.2.77"
HELD = "zqheldsecret0123456789"
PROSE = "zqprose"
# Every sentinel at once, as a text column of the hub may hold them.
TEXT = f"{PROSE} on {HOST}/{STREAM} at {ADDRESS} said {HELD}"
NAMES = (HOST, STREAM, ADDRESS)


async def token_for(
    engine: AsyncEngine, clock: Clock, *scopes: Scope, privacy: Privacy = "standard"
) -> str:
    async with engine.begin() as conn:
        _, token = await create_token_grant(
            conn,
            name="Laptop agent",
            scopes=frozenset({Scope.READ, *scopes}),
            privacy=privacy,
            audience="lan",
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )
    return token


class Reader:
    """A program with a `read` grant, connecting for each call: a client held open by a fixture
    would be closed in another task than the one that opened it."""

    def __init__(self, app: FastAPI, token: str) -> None:
        self.app = app
        self.token = token

    async def call_tool(self, tool: str, arguments: dict[str, Any]) -> CallToolResult:
        async with connect(self.app, self.token) as client:
            try:
                return await client.call_tool(tool, arguments)
            except MCPError as error:
                # Raised again outside the client, which would wrap it in a group of its own.
                refused = error
        raise refused


@pytest.fixture
async def reader(mcp_app: FastAPI, engine: AsyncEngine, clock: Clock) -> Reader:
    return Reader(mcp_app, await token_for(engine, clock))


def parts(result: CallToolResult) -> tuple[dict[str, Any], str]:
    assert result.structured_content is not None
    (text,) = result.content
    assert isinstance(text, TextContent)
    return result.structured_content, text.text


async def answer(
    client: Client | Reader, tool: str, **arguments: Any
) -> tuple[dict[str, Any], str]:
    result = await client.call_tool(tool, arguments)
    structured, summary = parts(result)
    assert size_of(structured, summary) <= (ERROR_BYTES if result.is_error else BUDGETS[tool])
    assert len(summary) < 300
    return structured, summary


async def refused(
    client: Reader, tool: str, arguments: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    structured, summary = parts(result)
    assert size_of(structured, summary) <= ERROR_BYTES
    return structured, summary


async def issues_in_bulk(engine: AsyncEngine, rows: list[dict[str, Any]]) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(schema.issues), rows)


def issue_row(
    now_ms: int, source_id: int, stream_id: int | None, n: int, **values: Any
) -> dict[str, Any]:
    seen = values.pop("last_seen_ms", now_ms - 5 * MIN)
    row: dict[str, Any] = {
        "source_id": source_id,
        "stream_id": stream_id,
        "kind": "log",
        "key": f"log:pattern {n}",
        "title": f"pattern {n}",
        "level": 40,
        "status": "open",
        "first_seen_ms": seen - H,
        "last_seen_ms": seen,
        "count": 1,
        "episode_started_ms": seen - H,
        "returns": [],
        # Every row of a bulk insert names the same columns.
        "hard_rule": False,
        "severity": None,
    }
    return row | values


# --- overview ----------------------------------------------------------------------------------


async def test_overview_counts_a_busy_hub_as_the_dashboard_does(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas, pi = await seed.source("nas"), await seed.source("pi")
    web = await seed.stream(nas, "web")
    severities = ["alert", "digest", "ignore", None]
    statuses = ["open", "untriaged", "worse", "returned", "new"]
    rows = [
        issue_row(
            clock.now_ms,
            nas if n % 3 else pi,
            web if n % 3 else None,
            n,
            severity=severities[n % 4],
            status=statuses[n % 5],
            hard_rule=n % 50 == 0,
            last_seen_ms=clock.now_ms - n * MIN,
        )
        for n in range(500)
    ]
    resolved = [issue_row(clock.now_ms, nas, web, 1000 + n, status="resolved") for n in range(20)]
    await issues_in_bulk(engine, rows + resolved)
    await seed.run(clock.now_ms - 10 * MIN)
    await seed.insert(
        schema.maintenance_windows,
        start_ms=clock.now_ms - H,
        end_ms=clock.now_ms - MIN,
        limit_ms=clock.now_ms + H,
    )

    structured, summary = await answer(reader, "overview")

    async with engine.connect() as conn:
        interval = (await get_pipeline_settings(conn)).interval_seconds
        attention = await read_attention(conn, now_ms=clock.now_ms, interval_seconds=interval)
        needs, _ = await read_needs(conn, now_ms=clock.now_ms, limit=3)
    assert structured["open"] == 500
    assert structured["by_severity"] == {
        "alert": 125,
        "digest": 125,
        "ignore": 125,
        "unjudged": 125,
    }
    assert structured["needs"] == attention.needs
    assert [line.get("issue_id") for line in structured["top"]] == [n.issue_id for n in needs]
    assert len(structured["top"]) == 3
    assert structured["state"] == "attention"
    assert [host["id"] for host in structured["hosts"]] == [nas, pi]
    assert sum(host["open"] for host in structured["hosts"]) == 500
    assert structured["maintenance"] == 1
    assert f"{attention.needs} things need attention" in summary
    assert "1 maintenance window under way" in summary


async def test_overview_for_one_host_counts_only_it(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas, pi = await seed.source("nas"), await seed.source("pi")
    for n in range(4):
        await seed.issue(nas, None, f"nas trouble {n}", status="new", severity="alert")
    await seed.issue(pi, None, "pi trouble", status="new", severity="digest")
    structured, _ = await answer(reader, "overview", host=pi)
    assert structured["open"] == 1
    assert structured["by_severity"]["digest"] == 1
    assert structured["needs"] == 1
    assert [line["host_id"] for line in structured["top"]] == [pi]
    assert [host["id"] for host in structured["hosts"]] == [pi]
    refused = await reader.call_tool("overview", {"host": 999})
    assert refused.is_error
    assert parts(refused)[0]["code"] == "not_found"


async def test_overview_of_an_empty_hub_says_so(reader: Reader) -> None:
    structured, summary = await answer(reader, "overview")
    assert structured["state"] == "empty"
    assert structured["hosts"] == []
    assert summary == "No host is watched yet."


async def test_overview_names_hosts_down_first_and_cuts_hosts_within_its_budget(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    for n in range(60):
        await seed.source(f"host-{n:03d}-" + "x" * 80)
    down = await seed.source("down", unreachable_since_ms=clock.now_ms - H)
    structured, _ = await answer(reader, "overview")
    assert structured["hosts"][0]["id"] == down
    assert structured["hosts"][0]["state"] == "unreachable"
    assert structured["omitted"] == 61 - len(structured["hosts"])
    assert structured["omitted"] > 0


# --- list_issues -------------------------------------------------------------------------------


async def test_list_issues_gives_ten_by_default_and_twenty_five_at_most(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    nas = await Seed(engine, clock.now_ms).source("nas")
    await issues_in_bulk(engine, [issue_row(clock.now_ms, nas, None, n) for n in range(40)])
    structured, summary = await answer(reader, "list_issues")
    assert len(structured["issues"]) == 10
    assert structured["omitted"] == 30
    assert structured["cursor"] == str(structured["issues"][-1]["id"])
    assert "30 more" in summary
    structured, _ = await answer(reader, "list_issues", limit=25)
    assert len(structured["issues"]) == 25
    for wrong, named in (
        ({"limit": 26}, "limit"),
        ({"limit": 0}, "limit"),
        ({"cursor": "abc"}, "cursor"),
        ({"cursor": "-1"}, "cursor"),
        ({"host": "1"}, "host"),
    ):
        structured, summary = await refused(reader, "list_issues", wrong)
        assert structured["code"] == "invalid"
        assert (
            summary
            == f"For list_issues, {named} is not valid. Its input schema says what it takes."
        )


async def test_list_issues_pages_across_a_budget_cut_without_skipping_a_row(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas, pi = await seed.source("nas"), await seed.source("pi")
    long = "w" * 700
    wanted = [issue_row(clock.now_ms, nas, None, n, title=f"{n} {long}") for n in range(60)]
    others = [issue_row(clock.now_ms, pi, None, 100 + n) for n in range(5)] + [
        issue_row(clock.now_ms, nas, None, 200 + n, status="resolved") for n in range(5)
    ]
    await issues_in_bulk(engine, wanted + others)
    async with engine.connect() as conn:
        expected = list(
            (
                await conn.execute(
                    sa.select(schema.issues.c.id)
                    .where(schema.issues.c.source_id == nas, schema.issues.c.status == "open")
                    .order_by(schema.issues.c.id.desc())
                )
            ).scalars()
        )
    seen: list[int] = []
    cursor: str | None = None
    pages = 0
    while True:
        arguments: dict[str, Any] = {"host": nas, "limit": 25}
        if cursor is not None:
            arguments["cursor"] = cursor
        structured, _ = await answer(reader, "list_issues", **arguments)
        page = [row["id"] for row in structured["issues"]]
        # Cut by the budget, well short of the limit.
        assert 0 < len(page) < 25
        assert structured["omitted"] == len(expected) - len(seen) - len(page)
        seen += page
        pages += 1
        cursor = structured.get("cursor")
        if cursor is None:
            break
    assert seen == expected
    assert pages > 3


async def test_list_issues_filters_each_row(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas, pi = await seed.source("nas"), await seed.source("pi")
    web = await seed.stream(nas, "web")
    old = await seed.issue(nas, web, "old", last_seen_ms=clock.now_ms - 5 * H, severity="alert")
    recent = await seed.issue(nas, web, "recent", last_seen_ms=clock.now_ms - H, severity="digest")
    elsewhere = await seed.observation(pi, None, "silent", severity="alert")
    gone = await seed.issue(nas, None, "gone", status="resolved")

    async def ids(**arguments: Any) -> list[int]:
        structured, _ = await answer(reader, "list_issues", **arguments)
        return [row["id"] for row in structured["issues"]]

    assert await ids() == [elsewhere, recent, old]
    assert await ids(host=pi) == [elsewhere]
    assert await ids(stream=web) == [recent, old]
    assert await ids(severity="alert") == [elsewhere, old]
    assert await ids(kind="observation") == [elsewhere]
    assert await ids(status="resolved") == [gone]
    assert await ids(status="all") == [gone, elsewhere, recent, old]
    # A row predicate: the old issue is neither listed nor counted.
    structured, _ = await answer(reader, "list_issues", since=clock.now_ms - 2 * H)
    assert [row["id"] for row in structured["issues"]] == [elsewhere, recent]
    assert structured["omitted"] == 0
    row = structured["issues"][1]
    # The same time in the hub's zone, whatever it is.
    assert datetime.fromisoformat(row.pop("last_seen_at")).timestamp() * 1000 == clock.now_ms - H
    assert row == {
        "id": recent,
        "host_id": nas,
        "stream_id": web,
        "kind": "log",
        "severity": "digest",
        "status": "untriaged",
        "first_seen_ms": clock.now_ms - 2 * H,
        "last_seen_ms": clock.now_ms - H,
        "count": 1,
        "untrusted": {"title": "recent", "host": "nas", "stream": "web"},
    }


# --- get ---------------------------------------------------------------------------------------


async def an_issue_with_history(seed: Seed, source_id: int, stream_id: int | None) -> int:
    verdict = {
        "summary": "The disk is filling.",
        "cause": "Logs are not rotated.",
        "action": "resolve",
        "action_reason": "It stopped.",
        "by": "model",
    }
    issue = await seed.issue(
        source_id, stream_id, "disk full", status="open", severity="alert", verdict=verdict
    )
    for n in range(3):
        await seed.insert(
            schema.issue_samples,
            issue_id=issue,
            at_ms=seed.now_ms - (3 - n) * MIN,
            slot=f"s{n}",
            text=f"sample line {n}",
        )
    for n in range(25):
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=seed.now_ms - n * MIN,
            type="escalated",
            detail={},
        )
    await seed.insert(
        schema.issue_events, issue_id=issue, at_ms=seed.now_ms - DAY, type="zq-made-up", detail={}
    )
    return issue


async def test_get_gives_an_issue_with_its_history_and_samples_only_with_logs(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    issue = await an_issue_with_history(seed, nas, web)
    async with connect(mcp_app, await token_for(engine, clock)) as client:
        structured, summary = await answer(client, "get", kind="issue", id=issue)
    assert structured["kind"] == "issue"
    assert (structured["id"], structured["host_id"], structured["stream_id"]) == (issue, nas, web)
    assert structured["severity"] == "alert"
    assert structured["action"] == "resolve"
    assert len(structured["events"]) == 20
    assert {event["type"] for event in structured["events"]} == {"escalated"}
    assert len(structured["last_day"]) == 24
    assert "samples" not in structured
    assert structured["untrusted"]["summary"] == "The disk is filling."
    assert structured["untrusted"]["cause"] == "Logs are not rotated."
    assert summary.startswith(f"Issue {issue}: open, alert")
    async with connect(mcp_app, await token_for(engine, clock, Scope.LOGS)) as client:
        structured, _ = await answer(client, "get", kind="issue", id=issue)
    assert [s["untrusted"]["text"] for s in structured["samples"]] == [
        "sample line 1",
        "sample line 2",
    ]
    assert all(s["untrusted"]["origin"] == "log" for s in structured["samples"])


async def test_get_gives_an_observation_s_episodes_and_how_often_it_came_back(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    house = await seed.source("house")
    now = clock.now_ms
    flapping = await seed.observation(house, None, "device_offline:d1", status="open", count=4)
    for hours_ago in (6, 4, 2):
        await seed.spell(flapping, now - hours_ago * H, now - hours_ago * H + 30 * MIN)
    await seed.spell(flapping, now - 10 * MIN, now, open=True)
    steady = await seed.observation(house, None, "unreachable", status="open")
    await seed.spell(steady, now - 5 * H, now, open=True)
    async with connect(mcp_app, await token_for(engine, clock)) as client:
        structured, summary = await answer(client, "get", kind="issue", id=flapping)
        quiet, quiet_summary = await answer(client, "get", kind="issue", id=steady)
    assert structured["count"] == 4
    assert structured["episodes"] == (
        "Went offline 4 times in the last 24 hours, the longest for 30 minutes, "
        "1 hour 40 minutes in all."
    )
    assert "4 episodes" in summary and "seen" not in summary
    assert "episodes" not in quiet
    assert "1 episode," in quiet_summary


async def test_get_gives_the_newest_window_around_its_trigger_only_with_logs(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    issue = await an_issue_with_history(seed, nas, web)
    for onset, word in ((clock.now_ms - DAY, "older"), (clock.now_ms - H, "newer")):
        lines = [[onset + n, f"{word} line {n}"] for n in range(30)]
        await seed.insert(
            schema.issue_windows,
            issue_id=issue,
            stream_id=web,
            onset_ms=onset,
            lines=lines,
            before=20,
            after=9,
            last_ms=onset + 29,
            created_ms=onset,
        )
    async with connect(mcp_app, await token_for(engine, clock)) as client:
        structured, _ = await answer(client, "get", kind="issue", id=issue)
    assert "window" not in structured

    async with connect(mcp_app, await token_for(engine, clock, Scope.LOGS)) as client:
        structured, _ = await answer(client, "get", kind="issue", id=issue)

    window = structured["window"]
    assert window["onset_ms"] == clock.now_ms - H
    texts = [line["untrusted"]["text"] for line in window["lines"]]
    assert texts == [f"newer line {n}" for n in range(15, 26)]
    assert texts[window["trigger"]] == "newer line 20"
    assert all(line["untrusted"]["origin"] == "log" for line in window["lines"])


async def test_get_gives_the_changes_linked_to_when_an_issue_began(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    db = await seed.stream(nas, "db")
    onset = clock.now_ms - H
    issue = await seed.issue(nas, web, "disk full", onset_ms=onset)
    await seed.insert(
        schema.stream_changes,
        stream_id=db,
        at_ms=onset - 5 * MIN,
        kind="image_changed",
        detail={"image": "example/db:2"},
    )

    async with connect(mcp_app, await token_for(engine, clock)) as client:
        structured, _ = await answer(client, "get", kind="issue", id=issue)

    assert structured["changes"] == [
        {
            "at_ms": onset - 5 * MIN,
            "kind": "image_changed",
            "relation": "host",
            "untrusted": {
                "origin": "source",
                "host": "nas",
                "stream": "db",
                "detail": "image: example/db:2",
            },
        }
    ]


async def test_get_says_an_issue_began_during_a_spike_in_numbers(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    issue = await seed.issue(nas, web, "disk full", onset_ms=clock.now_ms - H)
    await seed.insert(
        schema.spikes,
        stream_id=web,
        start_ms=clock.now_ms - 2 * H,
        last_ms=clock.now_ms,
        lines=4_000,
        usual=40,
        times_usual=100,
        top=[{"fingerprint": "f", "count": 9, "times_usual": None, "example": "a line"}],
        created_ms=clock.now_ms - 2 * H,
    )

    async with connect(mcp_app, await token_for(engine, clock)) as client:
        structured, _ = await answer(client, "get", kind="issue", id=issue)

    assert structured["spike"] == {
        "start_ms": clock.now_ms - 2 * H,
        "lines": 4_000,
        "usual": 40,
        "times_usual": 100,
    }


async def test_get_refuses_what_is_not_there_and_ids_that_do_not_fit(reader: Reader) -> None:
    for kind, wanted in (("issue", 9999), ("story", 9999), ("digest", 9999), ("digest", "latest")):
        result = await reader.call_tool("get", {"kind": kind, "id": wanted})
        assert result.is_error
        assert parts(result)[0]["code"] == "not_found"
    for wrong, named in (
        ({"kind": "issue", "id": "latest"}, "id"),
        ({"kind": "issue", "id": 0}, "id"),
        ({"kind": "digest", "id": "2027-02-30"}, "id"),
        ({"kind": "digest", "id": "yesterday"}, "id"),
        # Digits of another script are not a date, though Python reads them as digits.
        ({"kind": "digest", "id": "\u0662\u0660\u0662\u0667-\u0660\u0661-\u0661\u0665"}, "id"),
        ({"kind": "host", "id": 1}, "kind"),
        ({"kind": "host", "id": "latest"}, "id, kind"),
        ({"kind": "issue"}, "id"),
    ):
        structured, summary = await refused(reader, "get", wrong)
        assert structured["code"] == "invalid"
        verb = "are" if "," in named else "is"
        assert summary == f"For get, {named} {verb} not valid. Its input schema says what it takes."
    # A day at the edge of the calendar is a day no digest ends on.
    far = await reader.call_tool("get", {"kind": "digest", "id": "9999-12-31"})
    assert parts(far)[0]["code"] == "not_found"


async def a_story(seed: Seed, members: list[int], **values: Any) -> int:
    story = await seed.insert(
        schema.stories, began_ms=seed.now_ms - H, created_ms=seed.now_ms - H, **values
    )
    async with seed.engine.begin() as conn:
        onsets = dict(
            (
                await conn.execute(
                    sa.select(schema.issues.c.id, schema.issues.c.onset_ms).where(
                        schema.issues.c.id.in_(members)
                    )
                )
            ).all()
        )
    for issue in members:
        await seed.put(
            schema.story_members,
            story_id=story,
            issue_id=issue,
            onset_ms=onsets[issue],
            joined_by="together",
        )
    return story


async def test_get_gives_a_story_with_its_members(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas, pi = await seed.source("nas"), await seed.source("pi")
    one = await seed.issue(nas, None, "nas went quiet", status="new")
    two = await seed.issue(pi, None, "pi went quiet", status="new")
    story = await a_story(seed, [one, two], title="Both hosts lost power", related=True)
    structured, summary = await answer(reader, "get", kind="story", id=story)
    assert structured["kind"] == "story"
    assert [m["issue_id"] for m in structured["members"]] == [one, two]
    assert [m["host_id"] for m in structured["members"]] == [nas, pi]
    assert structured["untrusted"]["title"] == "Both hosts lost power"
    assert structured["untrusted"]["hosts"] == ["nas", "pi"]
    assert summary == f"Story {story}, going on: 2 issues that began together."
    # Neither went down, depends, is named or changed, so the first to begin is where to look.
    assert (structured["cause_issue_id"], structured["cause_by"]) == (one, "first")
    # Begun at the same time and nothing more, so no cause is claimed.
    assert structured["link"] == "related" and "evidence" not in structured


async def test_get_finds_a_digest_by_id_latest_and_its_day_in_the_hub_s_zone(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "Pacific/Auckland"})
    # 09:00 on 15 January in Auckland, which is still the 14th in UTC.
    end = int(datetime(2027, 1, 14, 20, 0, tzinfo=UTC).timestamp() * 1000)
    item = {
        "issue_id": 5,
        "title": "disk full",
        "source": "nas",
        "stream": None,
        "category": "new",
        "severity": "alert",
        "count": 3,
        "summary": "It filled.",
    }
    dated = await seed.insert(
        schema.digests,
        period_start_ms=end - DAY,
        period_end_ms=end,
        created_ms=end,
        kind="summary",
        summary={"broke": "The disk filled.", "still_broken": "", "can_wait": ""},
        items=[item, {"issue_id": "not one"}],
        counts={},
    )
    newer = await seed.digest(end + DAY)
    structured, summary = await answer(reader, "get", kind="digest", id="2027-01-15")
    assert structured["id"] == dated
    assert structured["items"][0]["untrusted"]["title"] == "disk full"
    assert structured["untrusted"] == {"origin": "model", "broke": "The disk filled."}
    # The entry that does not read as one is left out before the items are paged, so that a
    # cursor counts only what can be shown.
    assert structured["omitted"] == 0
    assert structured["created_at"] == "2027-01-15T09:00:00+13:00"
    assert summary == f"Digest {dated} (summary, none): 1 item."
    missing = await reader.call_tool("get", {"kind": "digest", "id": "2027-01-14"})
    assert parts(missing)[0]["code"] == "not_found"
    assert (await answer(reader, "get", kind="digest", id="latest"))[0]["id"] == newer
    assert (await answer(reader, "get", kind="digest", id=dated))[0]["id"] == dated


async def test_get_holds_an_issue_of_huge_texts_to_its_budget(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    big = "x" * 16 * 1024
    verdict = {"summary": big, "cause": big, "by": "model"}
    issue = await seed.issue(nas, None, big, topic=big, verdict=verdict)
    for n in range(2):
        await seed.insert(
            schema.issue_samples, issue_id=issue, at_ms=clock.now_ms - n, slot="s", text=big
        )
    async with connect(mcp_app, await token_for(engine, clock, Scope.LOGS)) as client:
        structured, _ = await answer(client, "get", kind="issue", id=issue)
    assert structured["truncated"] is True


# --- doctor ------------------------------------------------------------------------------------


class Probe:
    def __init__(self, checks: list[Check]) -> None:
        self.checks = checks
        self.runs = 0

    async def __call__(self, _now_ms: int) -> list[Check]:
        self.runs += 1
        # Long enough for every caller to arrive while the first is still probing.
        await asyncio.sleep(0.05)
        return self.checks


async def test_doctor_probes_once_for_callers_at_once_and_then_every_five_minutes(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    probe = Probe([Check("database", "ok", "At schema revision 0028."), Check("key", "fail", "x")])
    mcp_app.state.doctor = DoctorSnapshot(probe)
    token = await token_for(engine, clock)
    async with connect(mcp_app, token) as one, connect(mcp_app, token) as other:
        found = await asyncio.gather(
            *[client.call_tool("doctor", {}) for _ in range(5) for client in (one, other)]
        )
        assert probe.runs == 1
        structured, summary = parts(found[0])
        assert structured["ok"] is False
        assert structured["checked_ms"] == clock.now_ms
        # Failures first.
        assert [check["status"] for check in structured["checks"]] == ["fail", "ok"]
        assert summary == "1 failed and 0 warned of 2 checks."
        assert (structured["failed"], structured["warned"]) == (1, 0)
        clock.now_ms += PROBE_EVERY_MS - 1
        await one.call_tool("doctor", {})
        assert probe.runs == 1
        clock.now_ms += 1
        await one.call_tool("doctor", {})
        assert probe.runs == 2


async def test_doctor_cuts_many_checks_within_its_budget(mcp_app: FastAPI, reader: Reader) -> None:
    checks = [
        Check(f"source {n}", "ok" if n % 2 else "fail", "s" * 200, "f" * 100) for n in range(40)
    ]
    mcp_app.state.doctor = DoctorSnapshot(Probe([*checks, Check("database", "fail", "broken")]))
    structured, summary = await answer(reader, "doctor")
    assert structured["checks"][0]["status"] == "fail"
    assert structured["omitted"] > 0
    # Counted over every check, those cut included.
    assert (structured["failed"], structured["warned"]) == (21, 0)
    assert summary == "21 failed and 0 warned of 41 checks."


async def test_doctor_runs_the_hub_s_own_checks(reader: Reader) -> None:
    structured, _ = await answer(reader, "doctor")
    names = [check["untrusted"]["name"] for check in structured["checks"]]
    assert "database" in names and "data directory" in names


# --- the record --------------------------------------------------------------------------------


async def test_each_read_is_recorded_with_its_target(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    nas = await Seed(engine, clock.now_ms).source("nas")
    await reader.call_tool("overview", {"host": nas})
    await reader.call_tool("list_issues", {})
    await reader.call_tool("get", {"kind": "issue", "id": 4})
    await reader.call_tool("get", {"kind": "digest", "id": "2027-01-15"})
    async with engine.connect() as conn:
        rows = list(await conn.execute(sa.select(schema.mcp_audit).order_by(schema.mcp_audit.c.id)))
    assert [(r.tool, r.target, r.outcome, r.error_code) for r in rows] == [
        ("overview", f"host:{nas}", "ok", None),
        ("list_issues", None, "ok", None),
        ("get", "issue:4", "refused", "not_found"),
        ("get", "digest:2027-01-15", "refused", "not_found"),
    ]
    assert all(r.result_bytes > 0 for r in rows)


# --- what is hidden ----------------------------------------------------------------------------


async def seed_sentinels(engine: AsyncEngine, box: SecretBox, clock: Clock) -> dict[str, Any]:
    """Every text column the seed can write holds every sentinel; the names are a host's and a
    stream's, and the held literal is a secret of the hub."""
    seed = Seed(engine, clock.now_ms)
    async with engine.begin() as conn:
        await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
    host = await seed.source(HOST, last_error=TEXT, network=TEXT)
    other = await seed.source(f"{HOST}two", unreachable_since_ms=clock.now_ms - H, last_error=TEXT)
    stream = await seed.stream(host, STREAM, image=TEXT, last_error=TEXT)
    verdict = {"summary": TEXT, "cause": TEXT, "action": "resolve", "action_reason": TEXT}
    issue = await seed.issue(
        host, stream, TEXT, topic=TEXT, verdict=verdict, status="new", severity="alert"
    )
    second = await seed.issue(other, None, TEXT, topic=TEXT, status="new")
    await seed.insert(
        schema.issue_samples, issue_id=issue, at_ms=clock.now_ms - MIN, slot=TEXT, text=TEXT
    )
    for event_type in (ADDRESS, HOST, HELD, "created"):
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=clock.now_ms - MIN,
            type=event_type,
            detail={"note": TEXT},
        )
    story = await a_story(seed, [issue, second], title=TEXT, cause=TEXT, related=True)
    item = {
        "issue_id": issue,
        "title": TEXT,
        "source": HOST,
        "stream": STREAM,
        "category": "new",
        "severity": "alert",
        "count": 1,
        "summary": TEXT,
        "topic": TEXT,
    }
    digest = await seed.insert(
        schema.digests,
        period_start_ms=clock.now_ms - DAY,
        period_end_ms=clock.now_ms,
        created_ms=clock.now_ms,
        kind="summary",
        reason=TEXT,
        summary={"broke": TEXT, "still_broken": TEXT, "can_wait": TEXT},
        items=[item],
        counts={"sources": {TEXT: 1}},
    )
    await seed.run(clock.now_ms - MIN)
    return {"host": host, "stream": stream, "issue": issue, "story": story, "digest": digest}


def outside_untrusted(value: Any) -> str:
    def without(item: Any) -> Any:
        if isinstance(item, dict):
            return {k: without(v) for k, v in item.items() if k != "untrusted"}
        if isinstance(item, list):
            return [without(v) for v in item]
        return item

    return json.dumps(without(value))


CALLS = [
    ("overview", lambda ids: {}),
    ("overview", lambda ids: {"host": ids["host"]}),
    ("list_issues", lambda ids: {"status": "all"}),
    ("get", lambda ids: {"kind": "issue", "id": ids["issue"]}),
    ("get", lambda ids: {"kind": "story", "id": ids["story"]}),
    ("get", lambda ids: {"kind": "digest", "id": ids["digest"]}),
    ("doctor", lambda ids: {}),
    ("list_issues", lambda ids: {"status": "all", "q": "on"}),
    ("list", lambda ids: {"kind": "streams"}),
    ("list", lambda ids: {"kind": "stories"}),
    ("list", lambda ids: {"kind": "digests"}),
    ("stats", lambda ids: {}),
]


@pytest.mark.parametrize(
    ("tool", "arguments"), CALLS, ids=[f"{t}-{n}" for n, (t, _) in enumerate(CALLS)]
)
@pytest.mark.parametrize("level", ["standard", "strict-grant", "strict-hub"])
async def test_no_sentinel_leaves_untrusted_and_strict_hides_every_name(
    mcp_app: FastAPI,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    tool: str,
    arguments: Any,
    level: str,
) -> None:
    ids = await seed_sentinels(engine, box, clock)
    mcp_app.state.doctor = DoctorSnapshot(
        Probe([Check(f"source {HOST}", "fail", TEXT, TEXT), Check(TEXT, "ok", TEXT)])
    )
    if level == "strict-hub":
        async with engine.begin() as conn:
            await set_model_settings(conn, {"privacy": "strict"}, box=box)
    privacy: Privacy = "strict" if level == "strict-grant" else "standard"
    async with connect(mcp_app, await token_for(engine, clock, Scope.LOGS, privacy=privacy)) as c:
        structured, summary = await answer(c, tool, **arguments(ids))
    whole = json.dumps(structured) + summary
    # A digest's row holds no text at all, and a stream's and the figures only names.
    kind = arguments(ids).get("kind")
    texts = tool != "list" or kind != "digests"
    prose = texts and tool != "stats" and kind != "streams"
    assert ("untrusted" in whole) == texts
    assert HELD not in whole
    for sentinel in (*NAMES, PROSE):
        assert sentinel not in outside_untrusted(structured)
        assert sentinel not in summary
    if level == "standard":
        assert (PROSE in whole) == prose
    else:
        for name in NAMES:
            assert name not in whole


# --- after review ------------------------------------------------------------------------------


@pytest.mark.parametrize("level", ["strict-grant", "strict-hub"])
async def test_a_digest_s_stored_names_are_hidden_though_no_source_holds_them(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, level: str
) -> None:
    gone, old, unread, past = "goneboxzq", "oldstreamzq", "unparsedzq", "pastthecutzq"
    told = f"{gone}/{old} broke; {unread} and {past} too"
    item = {
        "issue_id": 1,
        "title": told,
        "source": gone,
        "stream": old,
        "category": "new",
        "count": 1,
        "summary": told,
    }
    filler = [{**item, "source": "filler", "stream": None}] * 200
    await Seed(engine, clock.now_ms).insert(
        schema.digests,
        period_start_ms=clock.now_ms - DAY,
        period_end_ms=clock.now_ms,
        created_ms=clock.now_ms,
        kind="summary",
        summary={"broke": told, "still_broken": "", "can_wait": ""},
        items=[item, {"source": unread}, *filler, {**item, "source": past}],
        counts={},
    )
    if level == "strict-hub":
        async with engine.begin() as conn:
            await set_model_settings(conn, {"privacy": "strict"}, box=box)
    privacy: Privacy = "strict" if level == "strict-grant" else "standard"
    async with connect(mcp_app, await token_for(engine, clock, privacy=privacy)) as client:
        structured, summary = await answer(client, "get", kind="digest", id="latest")
    whole = json.dumps(structured) + summary
    for name in (gone, old, unread, past):
        assert name not in whole
    entry = structured["items"][0]["untrusted"]
    # One alias for each name, in its own field and in the text alike.
    assert entry["title"].startswith(f"{entry['host']}/{entry['stream']} broke")
    assert structured["untrusted"]["broke"] == entry["title"]


async def test_a_digest_s_stored_stream_name_is_hidden_only_as_a_word_of_its_own(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    # A stream no source holds now, so that only the digest's own items name it.
    told = "The application in app broke"
    item = {
        "issue_id": 1,
        "title": told,
        "source": "goneboxzq",
        "stream": "app",
        "category": "new",
        "count": 1,
        "summary": told,
    }
    await Seed(engine, clock.now_ms).insert(
        schema.digests,
        period_start_ms=clock.now_ms - DAY,
        period_end_ms=clock.now_ms,
        created_ms=clock.now_ms,
        kind="summary",
        summary={"broke": told, "still_broken": "", "can_wait": ""},
        items=[item],
        counts={},
    )
    async with connect(mcp_app, await token_for(engine, clock, privacy="strict")) as client:
        structured, _ = await answer(client, "get", kind="digest", id="latest")
    said = structured["untrusted"]["broke"]
    assert said.startswith("The application in ") and " app " not in said


async def test_every_stream_s_name_is_hidden_however_many_the_hub_has(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    template = await seed.stream(nas, "aaa-first")
    async with engine.connect() as conn:
        row = dict(
            (await conn.execute(sa.select(schema.streams).where(schema.streams.c.id == template)))
            .mappings()
            .one()
        )
    row.pop("id")
    names = [f"svc{n:04d}" for n in range(1_001)] + ["zzlastzq"]
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.streams), [{**row, "key": f"name:{n}", "name": n} for n in names]
        )
    await seed.issue(nas, None, "zzlastzq stopped after svc0007 did")
    token = await token_for(engine, clock, privacy="strict")
    async with connect(mcp_app, token) as client:
        structured, _ = await answer(client, "list_issues")
    title = structured["issues"][0]["untrusted"]["title"]
    assert "zzlastzq" not in title and "svc0007" not in title
    assert title.endswith(" did")


async def test_a_doctor_probe_that_fails_is_told_and_kept_for_its_while(
    mcp_app: FastAPI, reader: Reader, clock: Clock
) -> None:
    runs = []

    async def failing(_now_ms: int) -> list[Check]:
        runs.append(1)
        raise RuntimeError("zq could not list")

    mcp_app.state.doctor = DoctorSnapshot(failing)
    structured, _ = await answer(reader, "doctor")
    assert structured["ok"] is False
    assert [c["untrusted"]["name"] for c in structured["checks"]] == ["doctor"]
    assert "zq" not in json.dumps(structured)
    clock.now_ms += PROBE_EVERY_MS - 1
    await answer(reader, "doctor")
    assert len(runs) == 1


async def test_a_caller_that_goes_away_leaves_the_checks_to_finish_for_the_next() -> None:
    probe = Probe([Check("database", "ok", "Fine.")])
    snapshot = DoctorSnapshot(probe)
    first = asyncio.create_task(snapshot.checks(1_000))
    await asyncio.sleep(0.01)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    checks, made_ms = await snapshot.checks(2_000)
    assert probe.runs == 1
    assert made_ms == 1_000
    assert [check.name for check in checks] == ["database"]


async def test_overview_words_one_need_and_a_host_switched_off(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    off = await seed.source("off", enabled=False)
    await seed.issue(nas, None, "one", status="new", severity="alert")
    await seed.run(clock.now_ms - MIN)
    _, summary = await answer(reader, "overview")
    assert summary.startswith("1 thing needs attention; 1 issue open.")
    _, summary = await answer(reader, "overview", host=off)
    assert summary == "The host is switched off, so nothing on it is watched."


async def test_a_row_stored_with_a_state_this_version_does_not_know_is_left_out(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    known = await seed.issue(nas, None, "known")
    await seed.issue(nas, None, "from the future", status="snoozed")
    structured, _ = await answer(reader, "list_issues", status="all")
    assert [row["id"] for row in structured["issues"]] == [known]
    assert structured["omitted"] == 1


async def test_a_filtered_list_is_recorded_with_what_it_was_narrowed_to(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    web = await seed.stream(nas, "web")
    await reader.call_tool("list_issues", {"host": nas, "stream": web, "status": "all"})
    await reader.call_tool("list_issues", {"stream": web})
    async with engine.connect() as conn:
        targets = list(
            (
                await conn.execute(
                    sa.select(schema.mcp_audit.c.target).order_by(schema.mcp_audit.c.id)
                )
            ).scalars()
        )
    assert targets == [f"host:{nas}+stream:{web}", f"stream:{web}"]
