"""`list` of the timeline's events, around an issue or a time or back from now, and of the owner's
watches, whose reasons stay theirs."""

import json
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from test_read_tools import Reader, answer, issue_row, issues_in_bulk, parts, refused, token_for

from accounts import Clock
from panoptes.auth.grants import Scope
from panoptes.db import schema
from panoptes.store import watches
from panoptes.store.events import kept_since
from panoptes.store.grants import create_token_grant
from seed import DAY, MIN, H, Seed

AGO = 6 * H


@pytest.fixture
async def reader(mcp_app: FastAPI, engine: AsyncEngine, clock: Clock) -> Reader:
    return Reader(mcp_app, await token_for(engine, clock))


async def strict(app: FastAPI, engine: AsyncEngine, clock: Clock) -> Reader:
    async with engine.begin() as conn:
        _, token = await create_token_grant(
            conn,
            name="Strict",
            scopes=frozenset({Scope.READ}),
            privacy="strict",
            audience="lan",
            expires_ms=clock.now_ms + DAY,
            now_ms=clock.now_ms,
        )
    return Reader(app, token)


async def began(
    seed: Seed, source: int, stream: int | None, title: str, at_ms: int, **values: Any
) -> int:
    issue = await seed.issue(
        source,
        stream,
        title,
        **{
            "status": "open",
            "first_seen_ms": at_ms,
            "episode_started_ms": at_ms,
            "onset_ms": at_ms,
            "last_seen_ms": at_ms + MIN,
        }
        | values,
    )
    await seed.insert(schema.issue_events, issue_id=issue, at_ms=at_ms, type="created", detail={})
    return issue


async def a_night(seed: Seed) -> dict[str, int]:
    """An issue on `nas` six hours ago, with what else happened near it and long before it."""
    nas, pi = await seed.source("nas"), await seed.source("pi")
    app, dns = await seed.stream(nas, "app"), await seed.stream(pi, "dns")
    now = seed.now_ms
    return {
        "nas": nas,
        "pi": pi,
        "app": app,
        "dns": dns,
        "issue": await began(seed, nas, app, "ERROR upstream gone", now - AGO),
        "near": await began(seed, pi, dns, "ERROR no route", now - AGO - 50 * MIN),
        "after": await began(seed, pi, dns, "ERROR retry", now - AGO + 50 * MIN),
        "before": await began(seed, pi, dns, "ERROR long before", now - AGO - 70 * MIN),
        "late": await began(seed, pi, dns, "ERROR much later", now - AGO + 70 * MIN),
    }


def ids(structured: dict[str, Any]) -> list[int]:
    return [row["issue_id"] for row in structured["events"] if row["kind"] == "issue_new"]


async def test_events_around_an_issue_are_every_host_s_within_the_hour_either_side(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    night = await a_night(Seed(engine, clock.now_ms))
    structured, summary = await answer(reader, "list", kind="events", issue=night["issue"])
    assert ids(structured) == [night["after"], night["issue"], night["near"]]
    at = clock.now_ms - AGO
    assert (structured["from_ms"], structured["to_ms"]) == (at - H, at + H)
    row = next(r for r in structured["events"] if r.get("issue_id") == night["near"])
    assert (row["at_ms"], row["host_id"], row["stream_id"]) == (
        at - 50 * MIN,
        night["pi"],
        night["dns"],
    )
    assert row["untrusted"] == {"host": "pi", "stream": "dns", "title": "ERROR no route"}
    assert "listed" in summary and "ERROR" not in summary
    # The same hour by its time, and of one host.
    by_time, _ = await answer(reader, "list", kind="events", at=at)
    assert by_time["events"] == structured["events"]
    one, _ = await answer(reader, "list", kind="events", issue=night["issue"], host=night["pi"])
    assert ids(one) == [night["after"], night["near"]]


async def test_events_with_neither_are_the_newest_back_from_now(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    night = await a_night(seed)
    await began(seed, night["nas"], night["app"], "ERROR last week", clock.now_ms - 8 * DAY)
    structured, _ = await answer(reader, "list", kind="events")
    assert ids(structured) == [night[n] for n in ("late", "after", "issue", "near", "before")]
    assert structured["to_ms"] == clock.now_ms


async def test_events_page_by_a_cursor_that_keeps_its_window(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    at = clock.now_ms - AGO
    # Several in each millisecond, so that a time alone could not say where a page ended.
    issues = [await began(seed, nas, None, f"E{n}", at + (n // 5) * MIN) for n in range(23)]
    seen: list[int] = []
    arguments: dict[str, Any] = {"kind": "events", "issue": issues[0], "limit": 7}
    pages = 0
    while True:
        structured, summary = await answer(reader, "list", **arguments)
        assert (structured["from_ms"], structured["to_ms"]) == (at - H, at + H)
        seen += ids(structured)
        pages += 1
        if pages == 1:
            # The issue returns between two pages, which must not move the window.
            await seed.update(schema.issues, issues[0], episode_started_ms=clock.now_ms)
        if (cursor := structured.get("cursor")) is None:
            break
        assert f"cursor {cursor}" in summary
        arguments["cursor"] = cursor
    assert pages == 4
    assert sorted(seen) == sorted(issues)


async def test_events_resume_after_a_budget_cut_without_skipping_a_row(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    at = clock.now_ms - AGO
    issues = [await began(seed, nas, None, f"E{n} " + "long " * 60, at) for n in range(50)]
    seen: list[int] = []
    arguments: dict[str, Any] = {"kind": "events", "at": at, "limit": 50}
    pages = 0
    while True:
        structured, _ = await answer(reader, "list", **arguments)
        seen += ids(structured)
        pages += 1
        if (cursor := structured.get("cursor")) is None:
            break
        arguments["cursor"] = cursor
    assert pages > 1
    assert sorted(seen) == sorted(issues)


async def test_each_kind_of_event_says_what_it_can_and_never_a_channel(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    night = await a_night(seed)
    at = clock.now_ms - AGO
    await seed.insert(
        schema.spikes,
        stream_id=night["app"],
        start_ms=at,
        end_ms=at + H,
        last_ms=at,
        lines=900,
        usual=30,
        times_usual=30,
        top=[],
        created_ms=at,
    )
    channel = await seed.insert(
        schema.channels,
        kind="ntfy",
        name="zq-phone",
        alerts=True,
        digest=False,
        notices=False,
        created_ms=0,
    )
    alert = await seed.notification("alert", at + MIN)
    await seed.put(
        schema.notification_issues, notification_id=alert, issue_id=night["issue"], role="lead"
    )
    await seed.delivery(alert, "sent", channel_id=channel, sent_ms=at + MIN)
    structured, summary = await answer(reader, "list", kind="events", issue=night["issue"])
    rows = {row["kind"]: row for row in structured["events"]}
    assert rows["spike"]["times_usual"] == 30
    assert rows["spike"]["until_ms"] == at + H
    assert rows["alert_sent"]["issue_id"] == night["issue"]
    assert "zq-phone" not in json.dumps(structured) + summary


async def test_what_does_not_fit_a_kind_is_refused(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    night = await a_night(Seed(engine, clock.now_ms))
    for wrong, named in (
        ({"kind": "events", "issue": night["issue"], "at": clock.now_ms}, "at"),
        ({"kind": "events", "at": -1}, "at"),
        ({"kind": "events", "cursor": "12"}, "cursor"),
        ({"kind": "events", "cursor": "9.3.5.1"}, "cursor"),
        ({"kind": "events", "cursor": "3.9.12.1"}, "cursor"),
        ({"kind": "streams", "issue": night["issue"]}, "issue"),
        ({"kind": "watches", "at": 5}, "at"),
        ({"kind": "stories", "host": night["nas"]}, "host"),
    ):
        structured, summary = await refused(reader, "list", wrong)
        assert structured["code"] == "invalid"
        assert named in summary
    structured, _ = await refused(reader, "list", {"kind": "events", "issue": 999})
    assert structured["code"] == "not_found"


async def test_an_issue_long_forgotten_and_a_time_to_come_have_no_events(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    await a_night(Seed(engine, clock.now_ms))
    ahead, summary = await answer(reader, "list", kind="events", at=clock.now_ms + 3 * DAY)
    assert ahead["events"] == []
    assert "cursor" not in ahead and "kept_from_ms" not in ahead
    assert summary == "Nothing happened in this window."
    # Forgotten is not quiet: what the hub no longer keeps is never told as nothing.
    past, summary = await answer(reader, "list", kind="events", at=0)
    assert past["events"] == []
    assert past["kept_from_ms"] > past["to_ms"]
    assert "Nothing happened" not in summary
    assert f"keeps nothing from before {past['kept_from_at']}" in summary


async def test_a_window_partly_forgotten_says_from_when_it_is_kept(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    async with engine.connect() as conn:
        kept = await kept_since(conn, clock.now_ms)
    issue = await began(seed, nas, None, "ERROR long open", kept + 10 * MIN)
    structured, summary = await answer(reader, "list", kind="events", issue=issue)
    assert ids(structured) == [issue]
    assert structured["kept_from_ms"] == kept
    assert "keeps nothing from before" in summary


async def test_events_that_change_between_two_pages_hide_no_other(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    at = clock.now_ms - AGO
    issues = [await began(seed, nas, None, f"E{n}", at - n * MIN) for n in range(9)]
    first, _ = await answer(reader, "list", kind="events", at=at, limit=4)
    assert ids(first) == issues[:4]
    # Two rows already given are gone before the next page is asked for.
    async with engine.begin() as conn:
        await conn.execute(schema.issues.delete().where(schema.issues.c.id.in_(issues[:2])))
    rest, _ = await answer(reader, "list", kind="events", at=at, cursor=first["cursor"])
    assert ids(rest) == issues[4:]


async def watch(
    engine: AsyncEngine, issue: int, scope: str, now_ms: int, **choice: Any
) -> watches.Watch:
    values = {"loud": "alert", "cadence": "once"} | choice
    async with engine.begin() as conn:
        made = await watches.make(conn, issue, scope, watches.Choice(**values), now_ms)
    assert made is not None
    return made


async def test_watches_are_listed_with_what_they_caught_and_never_the_reason(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas, pi = await seed.source("nas"), await seed.source("pi")
    app = await seed.stream(nas, "app")
    issue = await seed.issue(
        nas, app, "ERROR disk full", status="open", topic="Disk", verdict={"base": "alert"}
    )
    now = clock.now_ms
    one = await watch(engine, issue, "issue", now, reason="Zq my private reason")
    topic = await watch(engine, issue, "topic", now, loud="digest")
    whole = await watch(
        engine, issue, "stream", now, cadence="escalate", every_minutes=120, through_quiet=True
    )
    structured, summary = await answer(reader, "list", kind="watches")
    assert [row["id"] for row in structured["watches"]] == [whole.id, topic.id, one.id]
    rows = {row["id"]: row for row in structured["watches"]}
    assert rows[whole.id] == {
        "id": whole.id,
        "scope": "stream",
        "host_id": nas,
        "stream_id": app,
        "loud": "alert",
        "cadence": "escalate",
        "every_minutes": 120,
        "through_quiet": True,
        "created_ms": now,
        "matched": 1,
        "alerted_anyway": 1,
        "untrusted": {"host": "nas", "stream": "app"},
    }
    assert rows[topic.id]["untrusted"] == {"title": "Disk"}
    assert "host_id" not in rows[topic.id]
    assert "Zq" not in json.dumps(structured) + summary
    # A topic's watch covers every host, so it is among those of any.
    of_pi, _ = await answer(reader, "list", kind="watches", host=pi)
    assert [row["id"] for row in of_pi["watches"]] == [topic.id]
    first, said = await answer(reader, "list", kind="watches", limit=2)
    assert first["omitted"] == 1
    assert f"cursor {topic.id}" in said and "watch" in said
    rest, _ = await answer(reader, "list", kind="watches", cursor=first["cursor"])
    assert [row["id"] for row in rest["watches"]] == [one.id]


async def test_under_strict_neither_list_names_a_host_or_a_stream(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    host = await seed.source("zqhost")
    stream = await seed.stream(host, "zqstream")
    at = clock.now_ms - AGO
    issue = await began(seed, host, stream, "ERROR zqstream on zqhost failed", at, topic="Disk")
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=at,
        end_ms=at + MIN,
        limit_ms=at + H,
        settled_ms=at + MIN,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=host,
        stream_id=stream,
        kind="image_changed",
        at_ms=at,
        detected_ms=at,
        detail={},
    )
    await seed.update(schema.issues, issue, maintenance_id=window)
    await watch(engine, issue, "stream", clock.now_ms)
    await watch(engine, issue, "issue", clock.now_ms)
    reader = await strict(mcp_app, engine, clock)
    for arguments in ({"kind": "events", "issue": issue}, {"kind": "watches"}):
        result = await reader.call_tool("list", arguments)
        structured, summary = parts(result)
        assert not result.is_error, structured
        said = json.dumps(structured) + summary
        assert "zqhost" not in said and "zqstream" not in said
        assert "host-" in said


async def test_a_call_s_record_names_the_issue_it_was_about(
    reader: Reader, engine: AsyncEngine, clock: Clock
) -> None:
    night = await a_night(Seed(engine, clock.now_ms))
    await issues_in_bulk(engine, [issue_row(clock.now_ms, night["nas"], None, 1)])
    await answer(reader, "list", kind="events", issue=night["issue"])
    async with engine.connect() as conn:
        rows = await conn.execute(schema.mcp_audit.select())
        assert [row.target for row in rows] == [f"events+issue:{night['issue']}"]
