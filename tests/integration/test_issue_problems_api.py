"""The Issues table's read: one row for each problem, sorted, paged and counted by the hub."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.store import problems
from seed import DAY, MIN, H, Seed

PROBLEMS = "/api/issues/problems"
TABS = ("needs", "ongoing", "quiet", "aside", "resolved")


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


async def page(client: AsyncClient, **query: str | int) -> dict[str, Any]:
    r = await client.get(PROBLEMS, params=query)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def leads(body: dict[str, Any]) -> list[int]:
    return [problem["lead"]["id"] for problem in body["problems"]]


async def all_leads(client: AsyncClient, size: int, **query: str | int) -> list[int]:
    """Every problem's lead, read a page at a time."""
    found: list[int] = []
    while True:
        body = await page(client, **query, offset=len(found), limit=size)
        found += leads(body)
        if len(found) >= body["total"]:
            return found


QUIET = {"status": "open", "severity": "digest"}


async def a_hub(seed: Seed) -> dict[str, int]:
    """A problem of three patterns on one host, its topic on another host, and one issue under
    each of the other tabs."""
    db = await seed.source("db-1")
    web = await seed.source("web-1")
    pg = await seed.stream(db, "postgres")
    replica = await seed.stream(db, "replica")
    app = await seed.stream(web, "app")
    now = seed.now_ms
    found = {
        "slow": await seed.issue(
            db,
            pg,
            "WARNING slow query",
            **QUIET,
            topic="Slow queries",
            count=40,
            baseline_per_hour=2.0,
            first_seen_ms=now - 6 * DAY,
            last_seen_ms=now - 20 * MIN,
        ),
        # The same topic in another case, an hour and a half ago: still Ongoing.
        "slower": await seed.issue(
            db,
            replica,
            "ERROR statement timeout",
            **QUIET,
            topic="slow QUERIES",
            count=7,
            baseline_per_hour=0.5,
            first_seen_ms=now - 2 * DAY,
            last_seen_ms=now - 90 * MIN,
        ),
        "slowest": await seed.issue(
            db,
            pg,
            "WARNING checkpoint slow",
            **QUIET,
            topic="Slow queries",
            level=30,
            count=3,
            first_seen_ms=now - 9 * DAY,
            last_seen_ms=now - 5 * H,
        ),
        # Its topic again, on another host: another problem.
        "elsewhere": await seed.issue(
            web, app, "WARNING slow page", **QUIET, topic="Slow queries", count=2
        ),
        # Its topic again, gone quiet: under another tab, so another problem.
        "was_slow": await seed.issue(
            db,
            pg,
            "WARNING slow vacuum",
            **QUIET,
            topic="Slow queries",
            level=30,
            count=5,
            last_seen_ms=now - 2 * DAY,
        ),
        "need": await seed.issue(
            db, pg, "ERROR disk full", status="open", hard_rule=True, count=4, topic=""
        ),
        "aside": await seed.issue(
            web, app, "INFO chatter", status="open", severity="ignore", count=500
        ),
        "done": await seed.issue(
            web, app, "ERROR export", status="resolved", severity="digest", resolved_ms=now - H
        ),
    }
    hour = now - now % H
    for key, back, count in (("slow", 0, 6), ("slow", 3, 2), ("slower", 1, 4), ("slowest", 3, 1)):
        await seed.insert(
            schema.issue_hours, issue_id=found[key], hour_ms=hour - back * H, count=count
        )
    return found


async def test_issues_of_one_host_that_share_a_topic_under_a_tab_are_one_problem(
    signed_in: AsyncClient, seed: Seed
) -> None:
    ids = await a_hub(seed)
    body = await page(signed_in, tab="ongoing", sort="seen", dir="desc")
    assert body["total"] == 2
    assert (body["tab"], body["offset"], body["now_ms"]) == ("ongoing", 0, seed.now_ms)
    assert leads(body) == [ids["slow"], ids["elsewhere"]]
    [problem, other] = body["problems"]
    # The lead is the one last seen, none being more urgent, and comes first among the ids.
    assert problem["ids"] == [ids["slow"], ids["slower"], ids["slowest"]]
    assert problem["members"] == 3
    assert problem["patterns"] == [
        {"id": ids["slow"], "title": "WARNING slow query", "count": 40, "level": 40},
        {"id": ids["slower"], "title": "ERROR statement timeout", "count": 7, "level": 40},
        {"id": ids["slowest"], "title": "WARNING checkpoint slow", "count": 3, "level": 30},
    ]
    assert problem["count"] == 50
    assert problem["baseline_per_hour"] == 2.5
    assert problem["first_seen_ms"] == seed.now_ms - 9 * DAY
    assert problem["last_seen_ms"] == seed.now_ms - 20 * MIN
    assert problem["last_day"] == [0] * 20 + [3, 0, 4, 6]
    assert (other["ids"], other["members"], other["count"]) == ([ids["elsewhere"]], 1, 2)
    assert other["baseline_per_hour"] is None
    assert [p["id"] for p in other["patterns"]] == [ids["elsewhere"]]


async def test_a_problems_lead_is_the_issues_own_row(signed_in: AsyncClient, seed: Seed) -> None:
    ids = await a_hub(seed)
    [lead] = [p["lead"] for p in (await page(signed_in, tab="needs"))["problems"]]
    row = (await signed_in.get("/api/issues/table", params={"q": "disk"})).json()["issues"][0]
    assert lead == row
    assert (lead["id"], lead["bucket"], lead["topic"]) == (ids["need"], "needs", "")
    slow = (await page(signed_in, tab="ongoing", q="slow query"))["problems"][0]
    assert slow["lead"]["last_day"] == [0] * 20 + [2, 0, 0, 6]
    assert slow["last_day"] == slow["lead"]["last_day"]


async def test_each_tab_counts_its_problems(signed_in: AsyncClient, seed: Seed) -> None:
    ids = await a_hub(seed)
    counted = {"needs": 1, "ongoing": 2, "quiet": 1, "aside": 1, "resolved": 1}
    shown = {
        "needs": [ids["need"]],
        "quiet": [ids["was_slow"]],
        "aside": [ids["aside"]],
        "resolved": [ids["done"]],
    }
    for tab, expected in shown.items():
        body = await page(signed_in, tab=tab)
        assert (leads(body), body["total"], body["tabs"]) == (expected, 1, counted)
    # Needs you is the tab unless another is asked for.
    assert (await page(signed_in))["tab"] == "needs"
    # The counts follow the filters, as the rows do.
    on_db = await page(signed_in, tab="ongoing", source_id=1)
    assert on_db["tabs"] == {"needs": 1, "ongoing": 1, "quiet": 1, "aside": 0, "resolved": 0}
    assert leads(on_db) == [ids["slow"]]


async def test_what_is_still_happening_and_what_can_wait_are_one_tab(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    live = await seed.issue(source, app, "ERROR now", **QUIET)
    wait = await seed.issue(source, app, "ERROR earlier", **QUIET, last_seen_ms=seed.now_ms - 3 * H)
    stopped = await seed.issue(
        source, app, "ERROR long ago", **QUIET, last_seen_ms=seed.now_ms - 13 * H
    )
    body = await page(signed_in, tab="ongoing", sort="last", dir="desc")
    assert leads(body) == [live, wait]
    assert [p["lead"]["bucket"] for p in body["problems"]] == ["live", "wait"]
    assert leads(await page(signed_in, tab="quiet")) == [stopped]


async def test_the_most_urgent_issue_leads_its_problem(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    new = await seed.issue(
        source, app, "ERROR refused", status="new", topic="Database", last_seen_ms=now - MIN
    )
    rule = await seed.issue(
        source,
        app,
        "FATAL out of memory",
        status="open",
        hard_rule=True,
        topic="database",
        last_seen_ms=now - 2 * H,
    )
    body = await page(signed_in, tab="needs")
    [problem] = body["problems"]
    assert (problem["lead"]["id"], problem["ids"]) == (rule, [rule, new])


async def test_a_problem_lists_its_twenty_most_seen_patterns_and_counts_them_all(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    members = [
        await seed.issue(source, app, f"ERROR variant {n}", **QUIET, topic="Variants", count=n + 1)
        for n in range(25)
    ]
    [problem] = (await page(signed_in, tab="ongoing"))["problems"]
    assert (problem["members"], problem["count"]) == (25, sum(range(1, 26)))
    assert sorted(problem["ids"]) == members
    assert [p["id"] for p in problem["patterns"]] == members[:4:-1]
    assert [p["count"] for p in problem["patterns"]] == list(range(25, 5, -1))


async def test_a_problem_carries_no_more_ids_than_an_action_reads(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(problems, "MAX_PROBLEM_IDS", 2)
    source = await seed.source()
    app = await seed.stream(source, "app")
    members = [
        await seed.issue(source, app, f"ERROR variant {n}", **QUIET, topic="Variants")
        for n in range(3)
    ]
    [problem] = (await page(signed_in, tab="ongoing"))["problems"]
    assert (problem["ids"], problem["members"]) == ([members[2], members[1]], 3)


async def test_the_filters_narrow_the_issues_before_they_are_grouped(
    signed_in: AsyncClient, seed: Seed
) -> None:
    ids = await a_hub(seed)
    by_stream = await page(signed_in, tab="ongoing", stream_id=1)
    [problem] = by_stream["problems"]
    assert (problem["ids"], problem["count"]) == ([ids["slow"], ids["slowest"]], 43)
    assert by_stream["tabs"] == {"needs": 1, "ongoing": 1, "quiet": 1, "aside": 0, "resolved": 0}
    by_text = await page(signed_in, tab="ongoing", q="TIMEOUT")
    assert [p["ids"] for p in by_text["problems"]] == [[ids["slower"]]]
    by_topic = await page(signed_in, tab="ongoing", topic="slow queries")
    assert by_topic["total"] == 2
    assert (await page(signed_in, tab="aside", severity="ignore"))["total"] == 1
    assert (await page(signed_in, tab="ongoing", severity="ignore"))["total"] == 0
    by_type = await page(signed_in, tab="ongoing", type="warning")
    assert [p["ids"] for p in by_type["problems"]] == [[ids["slowest"]]]
    assert by_type["tabs"] == {"needs": 0, "ongoing": 1, "quiet": 1, "aside": 0, "resolved": 0}


async def test_a_windows_issues_are_found_under_the_tabs_they_are_in(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 3 * H,
        end_ms=now - 2 * H,
        limit_ms=now - 2 * H,
        settled_ms=now - 2 * H,
    )
    explained = [
        await seed.issue(
            source,
            app,
            f"ERROR lost {n}",
            status="resolved",
            topic="Restart",
            maintenance_id=window,
            resolved_ms=now - H,
        )
        for n in range(2)
    ]
    still = await seed.issue(source, app, "ERROR stuck", **QUIET, maintenance_id=window)
    await seed.issue(source, app, "ERROR other", **QUIET)
    body = await page(signed_in, tab="resolved", maintenance=window)
    assert body["tabs"] == {"needs": 0, "ongoing": 1, "quiet": 0, "aside": 0, "resolved": 1}
    assert [sorted(p["ids"]) for p in body["problems"]] == [explained]
    assert leads(await page(signed_in, tab="ongoing", maintenance=window)) == [still]


async def test_problems_sort_over_every_match_and_page_through_them(
    signed_in: AsyncClient, seed: Seed
) -> None:
    db = await seed.source("db-1")
    web = await seed.source("Web-1")
    pg = await seed.stream(db, "postgres")
    app = await seed.stream(web, "app")
    now = seed.now_ms
    ids = {
        "a": await seed.issue(
            db, pg, "ERROR zebra", **QUIET, count=5, first_seen_ms=now - 3 * DAY, topic="Beta"
        ),
        "b": await seed.issue(
            db,
            pg,
            "ERROR yak",
            **QUIET,
            count=30,
            first_seen_ms=now - 5 * DAY,
            last_seen_ms=now - 2 * H,
            topic="beta",
        ),
        "c": await seed.issue(
            web,
            app,
            "ERROR alpha",
            **QUIET,
            count=20,
            first_seen_ms=now - DAY,
            last_seen_ms=now - 2 * H,
        ),
        "d": await seed.issue(
            db, None, "ERROR gamma", **QUIET, count=50, first_seen_ms=now - 2 * DAY
        ),
    }
    # Three problems: a with b (35 seen, began five days ago), c and d.
    assert (await page(signed_in, tab="ongoing", limit=2))["total"] == 3

    async def order(sort: str, direction: str = "asc") -> list[str]:
        found = await all_leads(signed_in, 2, tab="ongoing", sort=sort, dir=direction)
        return [next(k for k, v in ids.items() if v == lead) for lead in found]

    assert await order("seen", "desc") == ["d", "a", "c"]
    assert await order("seen") == ["c", "a", "d"]
    assert await order("began") == ["a", "d", "c"]
    assert await order("last", "desc") == ["d", "a", "c"]
    # By the topic where there is one, else the title, in any case.
    assert await order("issue") == ["a", "c", "d"]
    assert await order("host") == ["a", "d", "c"]
    assert await order("svc") == ["d", "c", "a"]
    # Still happening before what can wait, and within each the newest first.
    assert await order("state") == ["d", "a", "c"]
    assert await order("state", "desc") == ["c", "a", "d"]


async def test_the_needs_are_ordered_as_the_overview_ranks_them(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    new = await seed.issue(source, app, "ERROR new", status="new")
    worse = await seed.issue(source, app, "ERROR worse", status="worse")
    rule = await seed.issue(source, app, "FATAL rule", status="open", hard_rule=True)
    down = await seed.source("far", unreachable_since_ms=seed.now_ms - H, last_error="Gone.")
    lost = await seed.observation(down, None, "unreachable", status="open", hard_rule=True)
    assert leads(await page(signed_in, tab="needs")) == [lost, rule, worse, new]


async def test_problems_tie_by_id_so_that_pages_never_repeat_a_row(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    same = [
        await seed.issue(
            source, app, f"ERROR {n}", **QUIET, count=3, last_seen_ms=seed.now_ms - MIN
        )
        for n in range(5)
    ]
    assert await all_leads(signed_in, 2, tab="ongoing", sort="seen", dir="desc") == sorted(
        same, reverse=True
    )
    assert await all_leads(signed_in, 2, tab="ongoing", sort="seen") == sorted(same)


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ({"tab": "open"}, "tab must be needs, ongoing, quiet, aside or resolved."),
        ({"sort": "colour"}, "sort must be issue, host, svc, state, began, last or seen."),
        ({"dir": "up"}, "dir must be asc or desc."),
        ({"offset": "-1"}, "offset must be a whole number from 0 to 1000000."),
        ({"limit": "201"}, "limit must be a whole number from 1 to 200."),
        ({"status": "open"}, "status is not taken by the problems, which a tab holds."),
        ({"bucket": "live"}, "bucket is not taken by the problems, which a tab holds."),
        ({"severity": "loud"}, "severity must be alert, digest or ignore."),
    ],
)
async def test_the_problems_parameters_are_refused_plainly(
    signed_in: AsyncClient, query: dict[str, str], detail: str
) -> None:
    r = await signed_in.get(PROBLEMS, params=query)
    assert (r.status_code, r.json()) == (422, {"detail": detail})


async def test_an_empty_hub_has_no_problems(signed_in: AsyncClient) -> None:
    body = await page(signed_in)
    assert (body["problems"], body["total"]) == ([], 0)
    assert body["tabs"] == dict.fromkeys(TABS, 0)


async def test_the_problems_need_a_session(client: AsyncClient) -> None:
    assert (await client.get(PROBLEMS)).status_code == 401
