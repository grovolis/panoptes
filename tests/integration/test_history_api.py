"""The routes over the hours the hub keeps, for the views longer than a day: an issue's hours over
days, where the trouble was over a month, a stream's and a host's volume, and the timeline and
the maintenance windows over a week."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed

WEEK = 7 * 24
MONTH = 30 * 24


@pytest.fixture
def clock(clock: Clock) -> Clock:
    # Half past the hour, so that the current hour has begun.
    clock.advance(30 * MIN)
    return clock


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


def current_hour(seed: Seed) -> int:
    return seed.now_ms - seed.now_ms % H


async def got(client: AsyncClient, url: str) -> dict[str, Any]:
    r = await client.get(url)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def seen_in(seed: Seed, issue_id: int, *hours_back: int, count: int = 3) -> None:
    current = current_hour(seed)
    for back in hours_back:
        await seed.insert(
            schema.issue_hours, issue_id=issue_id, hour_ms=current - back * H, count=count
        )


@pytest.mark.parametrize(
    "url",
    [
        "/api/issues/hours?ids=1",
        "/api/issues/trouble",
        "/api/sources/1/hours",
        "/api/timeline?hours=168",
    ],
)
async def test_each_needs_a_session(client: AsyncClient, url: str) -> None:
    assert (await client.get(url)).status_code == 401


# --- an issue's hours --------------------------------------------------------------------------


async def test_an_issues_hours_over_a_week_name_the_hours_it_was_seen_in(
    signed_in: AsyncClient, seed: Seed
) -> None:
    host = await seed.source()
    app = await seed.stream(host, "app")
    slow = await seed.issue(host, app, "slow queries")
    other = await seed.issue(host, app, "timeouts")
    # Before the week, then on three of its hours, the current one last.
    await seen_in(seed, slow, WEEK, WEEK - 1, 30, 0)
    await seen_in(seed, other, 2)

    body = await got(signed_in, f"/api/issues/hours?ids={slow},{other},99&hours={WEEK}")
    first = current_hour(seed) - (WEEK - 1) * H
    assert body["first_hour_ms"] == first
    assert body["hours"] == WEEK
    # Each as offsets from the first hour; an id that is no issue is left out.
    assert body["issues"] == [
        {"id": slow, "seen": [0, WEEK - 1 - 30, WEEK - 1]},
        {"id": other, "seen": [WEEK - 1 - 2]},
    ]


async def test_an_observations_hours_are_those_its_condition_held(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source()
    disk = await seed.observation(
        host,
        None,
        "disk",
        status="open",
        first_seen_ms=now - 3 * DAY,
        episode_started_ms=now - 2 * H,
        last_seen_ms=now,
    )
    for at_ms, kind in (
        (now - 3 * DAY, "created"),
        (now - 3 * DAY + 2 * H, "resolved"),
        (now - 2 * H, "returned"),
    ):
        await seed.insert(schema.issue_events, issue_id=disk, at_ms=at_ms, type=kind, detail={})

    body = await got(signed_in, f"/api/issues/hours?ids={disk}&hours={WEEK}")
    seen = body["issues"][0]["seen"]
    # Its first episode's three clock hours three days back, and the hours since it returned.
    assert len(seen) == 3 + 3
    assert seen[-3:] == [WEEK - 3, WEEK - 2, WEEK - 1]


async def test_a_day_is_the_default_and_a_month_the_most(
    signed_in: AsyncClient, seed: Seed
) -> None:
    host = await seed.source()
    issue = await seed.issue(host, None, "lag")
    await seen_in(seed, issue, MONTH - 1, 23, 24)
    assert (await got(signed_in, f"/api/issues/hours?ids={issue}"))["issues"] == [
        {"id": issue, "seen": [0]}
    ]
    month = await got(signed_in, f"/api/issues/hours?ids={issue}&hours={MONTH}")
    assert month["issues"][0]["seen"] == [0, MONTH - 25, MONTH - 24]


@pytest.mark.parametrize(
    "query",
    [
        "",
        "ids=",
        "ids=x",
        "ids=1,,2",
        "ids=0",
        "ids=" + ",".join(str(n) for n in range(1, 202)),
        "ids=1&hours=0",
        f"ids=1&hours={MONTH + 2}",
    ],
)
async def test_a_wrong_request_for_hours_is_refused(signed_in: AsyncClient, query: str) -> None:
    r = await signed_in.get(f"/api/issues/hours?{query}")
    assert r.status_code == 422, r.text


# --- where it hurts ----------------------------------------------------------------------------


async def test_where_it_hurts_holds_the_month_of_each_issue_not_set_aside(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    postgres = await seed.stream(host, "postgres")
    replica = await seed.stream(host, "replica")
    await seed.stream(host, "quiet")
    disk = await seed.observation(host, postgres, "disk", status="untriaged", last_seen_ms=now)
    slow = await seed.issue(
        host, postgres, "slow queries", status="open", severity="digest", level=30, topic="Slow"
    )
    await seen_in(seed, slow, 20 * 24, 2)
    cache = await seed.issue(
        host,
        replica,
        "lag",
        status="resolved",
        severity="digest",
        last_seen_ms=now - 10 * DAY,
        resolved_ms=now - 9 * DAY,
    )
    await seen_in(seed, cache, 10 * 24)
    # Set aside, resolved before the month, and explained by maintenance.
    await seed.issue(host, postgres, "chatter", status="open", severity="ignore")
    await seed.issue(
        host, postgres, "old", status="resolved", last_seen_ms=now - 40 * DAY, resolved_ms=now
    )
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 5 * DAY,
        end_ms=now - 5 * DAY + 30 * MIN,
        limit_ms=now - 5 * DAY + H,
        settled_ms=now - 5 * DAY + H,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=host,
        stream_id=postgres,
        kind="container_upgraded",
        at_ms=now - 5 * DAY + 2 * MIN,
        detected_ms=now - 5 * DAY + 3 * MIN,
        detail={"name": "postgres"},
    )
    for n in range(3):
        await seed.issue(
            host,
            replica,
            f"lost connection {n}",
            status="resolved",
            severity="digest",
            first_seen_ms=now - 5 * DAY + 3 * MIN,
            last_seen_ms=now - 5 * DAY + 9 * MIN,
            resolved_ms=now - 5 * DAY + H,
            maintenance_id=window,
        )

    body = await got(signed_in, "/api/issues/trouble")
    assert body["hours"] == MONTH
    assert body["first_hour_ms"] == current_hour(seed) - (MONTH - 1) * H
    assert body["services"] == 3
    assert body["more"] == 0
    by_id = {i["id"]: i for i in body["issues"]}
    assert set(by_id) == {disk, slow, cache}
    assert by_id[slow]["seen"] == [MONTH - 1 - 20 * 24, MONTH - 1 - 2]
    assert by_id[slow]["topic"] == "Slow"
    assert by_id[slow]["stream"] == {"id": postgres, "name": "postgres"}
    assert by_id[slow]["source"] == {"id": host, "name": "db-1"}
    assert by_id[slow]["level"] == 30 and by_id[slow]["kind"] == "log"
    assert by_id[slow]["bucket"] == "live"
    assert by_id[disk]["bucket"] == "needs"
    assert by_id[disk]["seen"][-1] == MONTH - 1
    assert by_id[cache]["bucket"] is None and by_id[cache]["status"] == "resolved"
    # How often it was seen in each of its hours, beside the hours.
    assert by_id[slow]["counts"] == [3, 3]
    assert by_id[disk]["counts"] == [1] * len(by_id[disk]["seen"])
    # The maintenance is one entry for each service its issues were on, over the hours they were.
    [explained] = body["maintenance"]
    assert explained["id"] == window
    assert explained["stream"] == {"id": replica, "name": "replica"}
    assert explained["issues"] == 3
    assert "postgres" in explained["words"]
    first = current_hour(seed) - (MONTH - 1) * H
    assert explained["seen"] == [(now - 5 * DAY + 3 * MIN - first) // H]


async def test_where_it_hurts_says_each_issues_usual_rate_and_since_when_it_needs_the_owner(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    postgres = await seed.stream(host, "postgres")
    usual = await seed.issue(
        host, postgres, "slow queries", status="open", severity="digest", baseline_per_hour=2.5
    )
    await seen_in(seed, usual, 3, count=9)
    await seen_in(seed, usual, 1, count=2)
    new = await seed.issue(host, postgres, "refused", status="new", episode_started_ms=now - 2 * H)
    worse = await seed.issue(
        host,
        postgres,
        "retries",
        status="worse",
        baseline_per_hour=4.0,
        episode_started_ms=now - 9 * DAY,
        escalated_ms=now - 3 * H,
    )
    back = await seed.issue(
        host,
        postgres,
        "timeouts",
        status="open",
        severity="alert",
        first_seen_ms=now - 20 * DAY,
        episode_started_ms=now - 5 * H,
    )
    done = await seed.issue(
        host, postgres, "gone", status="resolved", hard_rule=True, resolved_ms=now - MIN
    )
    down = await seed.source("far", unreachable_since_ms=now - 40 * MIN, last_error="Gone.")
    lost = await seed.observation(
        down, None, "unreachable", status="open", hard_rule=True, episode_started_ms=now - 30 * MIN
    )
    by_id = {i["id"]: i for i in (await got(signed_in, "/api/issues/trouble?hours=24"))["issues"]}
    assert set(by_id) == {usual, new, worse, back, done, lost}
    assert [by_id[i]["baseline_per_hour"] for i in (usual, new, worse)] == [2.5, None, 4.0]
    assert (by_id[usual]["seen"], by_id[usual]["counts"]) == ([20, 22], [9, 2])
    # Only what needs the owner now has a time it began to: its episode, or when it got worse.
    assert by_id[usual]["needs_from_ms"] is None and by_id[usual]["bucket"] == "live"
    assert by_id[done]["needs_from_ms"] is None
    assert by_id[new]["needs_from_ms"] == now - 2 * H
    assert by_id[worse]["needs_from_ms"] == now - 3 * H
    assert by_id[back]["needs_from_ms"] == now - 5 * H
    assert by_id[lost]["needs_from_ms"] == now - 30 * MIN


async def test_where_it_hurts_joins_the_hours_of_what_a_window_explained(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    first = current_hour(seed) - (MONTH - 1) * H
    host = await seed.source()
    other = await seed.source("other")
    replica = await seed.stream(host, "replica")
    window = await seed.insert(
        schema.maintenance_windows, start_ms=first - DAY, end_ms=now, limit_ms=now, settled_ms=now
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=host,
        stream_id=replica,
        kind="container_upgraded",
        at_ms=first - DAY,
        detected_ms=first - DAY,
        detail={"name": "replica"},
    )
    spans = [
        # From before the month into its third hour, twice, and then two hours later.
        (first - 3 * H, first + 2 * H + MIN, replica, host),
        (first - H, first + 2 * H + 2 * MIN, replica, host),
        (first + 4 * H + MIN, first + 4 * H + 2 * MIN, replica, host),
        # On no stream, of two hosts: the window's entry names the first one's.
        (first + 7 * H, first + 7 * H + MIN, None, other),
        (first + 9 * H, first + 9 * H + MIN, None, host),
    ]
    for n, (began, ended, stream, source) in enumerate(spans):
        await seed.issue(
            source,
            stream,
            f"fallout {n}",
            status="resolved",
            severity="digest",
            first_seen_ms=began,
            episode_started_ms=began,
            last_seen_ms=ended,
            resolved_ms=ended,
            maintenance_id=window,
        )
    plain = await seed.issue(host, replica, "plain", status="open", severity="digest")
    # Hours counted none, and hours after the current one, are not hours it was seen in.
    await seen_in(seed, plain, 5, 1)
    await seen_in(seed, plain, 3, count=0)
    await seen_in(seed, plain, -1)

    body = await got(signed_in, "/api/issues/trouble")
    entries = [
        (m["stream"], m["source"]["id"], m["issues"], m["seen"]) for m in body["maintenance"]
    ]
    assert entries == [
        (None, other, 2, [7, 9]),
        ({"id": replica, "name": "replica"}, host, 3, [0, 1, 2, 4]),
    ]
    [row] = body["issues"]
    assert row["seen"] == [MONTH - 1 - 5, MONTH - 1 - 1]


async def test_where_it_hurts_counts_what_it_does_not_hold(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("panoptes.store.history.MAX_TROUBLE", 2)
    host = await seed.source()
    for n in range(3):
        await seed.issue(host, None, f"issue {n}", status="open", severity="digest")
    body = await got(signed_in, "/api/issues/trouble")
    assert len(body["issues"]) == 2 and body["more"] == 1


async def test_where_it_hurts_takes_fewer_hours(signed_in: AsyncClient, seed: Seed) -> None:
    body = await got(signed_in, f"/api/issues/trouble?hours={WEEK}")
    assert body["hours"] == WEEK
    for wrong in ("0", str(MONTH + 2), "x"):
        assert (await signed_in.get(f"/api/issues/trouble?hours={wrong}")).status_code == 422


async def test_a_month_of_whole_days_may_hold_one_hour_more(
    signed_in: AsyncClient, seed: Seed
) -> None:
    # Counted from the page's midnight, a month holds 721 clock hours when the clocks go back in
    # it, or in a zone half an hour off the hour just before midnight.
    trouble = await got(signed_in, f"/api/issues/trouble?hours={MONTH + 1}")
    assert trouble["hours"] == MONTH + 1
    r = await signed_in.get(f"/api/issues/hours?ids=1&hours={MONTH + 1}")
    assert r.status_code == 200, r.text
    # Asked for nothing, it is still a month.
    assert (await got(signed_in, "/api/issues/trouble"))["hours"] == MONTH


# --- a stream's and a host's volume ------------------------------------------------------------


async def test_a_streams_hours_over_a_week(signed_in: AsyncClient, seed: Seed) -> None:
    current = current_hour(seed)
    host = await seed.source()
    app = await seed.stream(host, "app")
    await seed.hours(app, current - (WEEK - 1) * H, 9)
    found = (await got(signed_in, f"/api/streams/{app}/hours?hours={WEEK}"))["hours"]
    assert len(found) == WEEK
    assert found[0] == {
        "hour_ms": current - (WEEK - 1) * H,
        "events": 9,
        "read": False,
        "cap": None,
    }
    for wrong in ("0", str(WEEK + 1)):
        r = await signed_in.get(f"/api/streams/{app}/hours?hours={wrong}")
        assert r.status_code == 422


async def test_a_hosts_streams_hours_in_one_read(signed_in: AsyncClient, seed: Seed) -> None:
    current = current_hour(seed)
    host = await seed.source()
    elsewhere = await seed.source("other")
    app = await seed.stream(host, "app")
    db = await seed.stream(host, "db")
    theirs = await seed.stream(elsewhere, "app")
    await seed.hours(app, current, 40)
    await seed.hours(app, current - (WEEK - 1) * H, 7)
    await seed.hours(app, current - WEEK * H, 999)
    await seed.hours(theirs, current, 5)

    body = await got(signed_in, f"/api/sources/{host}/hours?hours={WEEK}")
    assert body["first_hour_ms"] == current - (WEEK - 1) * H
    assert body["hours"] == WEEK
    streams = {s["id"]: s["events"] for s in body["streams"]}
    assert set(streams) == {app, db}
    assert len(streams[app]) == WEEK
    assert streams[app][0] == 7 and streams[app][-1] == 40 and sum(streams[app]) == 47
    assert streams[db] == [0] * WEEK


async def test_a_hosts_hours_default_to_a_day_and_need_a_host(
    signed_in: AsyncClient, seed: Seed
) -> None:
    host = await seed.source()
    assert (await got(signed_in, f"/api/sources/{host}/hours"))["hours"] == 24
    assert (await signed_in.get("/api/sources/99/hours")).status_code == 404
    assert (await got(signed_in, f"/api/sources/{host}/hours?hours={WEEK + 1}"))["hours"] == 169
    assert (await signed_in.get(f"/api/sources/{host}/hours?hours={WEEK + 2}")).status_code == 422


# --- the timeline and the maintenance over a week ----------------------------------------------


async def test_the_timeline_over_a_week_draws_what_was_alerted_in_it(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source(first_read_ms=now - 10 * DAY, first_look_ms=now - 10 * DAY)
    app = await seed.stream(host, "app")
    oom = await seed.issue(
        host,
        app,
        "out of memory",
        status="resolved",
        severity="alert",
        first_seen_ms=now - 3 * DAY,
        episode_started_ms=now - 3 * DAY,
        last_seen_ms=now - 3 * DAY + 30 * MIN,
        resolved_ms=now - 3 * DAY + 30 * MIN,
    )
    await seed.insert(
        schema.issue_events, issue_id=oom, at_ms=now - 3 * DAY, type="alert_sent", detail={}
    )
    await seen_in(seed, oom, 3 * 24)

    day = await got(signed_in, "/api/timeline")
    assert day["issues"] == []
    body = await got(signed_in, f"/api/timeline?hours={WEEK - 1}")
    assert body["hours"] == WEEK - 1
    assert body["first_hour_ms"] == current_hour(seed) - (WEEK - 2) * H
    [drawn] = body["issues"]
    assert drawn["id"] == oom
    assert len(drawn["last_day"]) == WEEK - 1
    assert drawn["last_day"][WEEK - 2 - 3 * 24] == 3
    for wrong in ("0", str(WEEK + 2)):
        assert (await signed_in.get(f"/api/timeline?hours={wrong}")).status_code == 422
    # A week of whole days counted from the page's midnight may hold one hour more.
    assert (await got(signed_in, f"/api/timeline?hours={WEEK + 1}"))["hours"] == WEEK + 1


async def test_the_timeline_gives_the_lines_read_and_sent_each_hour(
    signed_in: AsyncClient, seed: Seed
) -> None:
    current = current_hour(seed)
    host = await seed.source()
    other = await seed.source("other")
    app = await seed.stream(host, "app")
    db = await seed.stream(host, "db")
    theirs = await seed.stream(other, "app")
    await seed.hours(app, current, 40)
    await seed.hours(db, current, 2)
    await seed.hours(theirs, current - 23 * H, 5)
    await seed.hours(theirs, current - 24 * H, 999)
    # Two passes in the current hour, one in the first, one before and one still running.
    await seed.run(current + MIN, triaged=3)
    await seed.run(current + 6 * MIN, triaged=4)
    await seed.run(current - 23 * H + MIN, triaged=1)
    await seed.run(current - 24 * H + MIN, triaged=50)
    await seed.run(current + 11 * MIN, triaged=9, finished_ms=None)

    body = await got(signed_in, "/api/timeline")
    volume = {v["source_id"]: v["events"] for v in body["volume"]}
    assert volume[host][-1] == 42 and sum(volume[host]) == 42
    assert volume[other][0] == 5 and sum(volume[other]) == 5
    assert len(body["sent"]) == 24
    assert body["sent"][-1] == 7 and body["sent"][0] == 1 and sum(body["sent"]) == 8


async def test_the_maintenance_windows_of_a_week(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    host = await seed.source()
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 4 * DAY,
        end_ms=now - 4 * DAY + 20 * MIN,
        limit_ms=now - 4 * DAY + H,
        settled_ms=now - 4 * DAY + H,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=host,
        stream_id=None,
        kind="docker_upgraded",
        at_ms=now - 4 * DAY + MIN,
        detected_ms=now - 4 * DAY + 2 * MIN,
        detail={"from": "27.2", "to": "27.3"},
    )
    await seed.issue(host, None, "fallout", status="resolved", maintenance_id=window)
    week = await got(signed_in, f"/api/maintenance?hours={WEEK}")
    assert [w["id"] for w in week["windows"]] == [window]
    assert (await signed_in.get(f"/api/maintenance?hours={WEEK + 1}")).status_code == 422
