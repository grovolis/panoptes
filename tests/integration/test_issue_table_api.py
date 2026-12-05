from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from seed import DAY, MIN, H, Seed

TABLE = "/api/issues/table"


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def page(client: AsyncClient, **query: str | int) -> dict[str, Any]:
    r = await client.get(TABLE, params=query)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def a_hub(seed: Seed) -> dict[str, int]:
    """One issue in each group, and one set aside, on two hosts."""
    db = await seed.source("db-1")
    web = await seed.source("web-1")
    pg = await seed.stream(db, "postgres")
    app = await seed.stream(web, "app")
    now = seed.now_ms
    quiet = {"status": "open", "severity": "digest"}
    return {
        "need": await seed.issue(
            db, pg, "ERROR disk", status="open", hard_rule=True, count=4, first_seen_ms=now - DAY
        ),
        "live": await seed.issue(
            web, app, "ERROR timeouts", **quiet, count=90, first_seen_ms=now - 3 * DAY
        ),
        "wait": await seed.issue(
            db,
            pg,
            "WARNING slow",
            **quiet,
            topic="Queries slower than 2 s",
            count=12,
            last_seen_ms=now - 3 * H,
            first_seen_ms=now - 4 * H,
        ),
        "stopped": await seed.issue(
            web, app, "ERROR export", **quiet, count=2, last_seen_ms=now - 2 * DAY
        ),
        "aside": await seed.issue(
            web, app, "INFO chatter", status="open", severity="ignore", count=500
        ),
    }


async def all_ids(client: AsyncClient, size: int, **query: str | int) -> list[int]:
    """Every row of the table, read a page at a time."""
    found: list[int] = []
    while True:
        body = await page(client, **query, offset=len(found), limit=size)
        found += [row["id"] for row in body["issues"]]
        if len(found) >= body["total"]:
            return found


async def test_the_table_sorts_every_row_and_pages_through_them(
    signed_in: AsyncClient, seed: Seed
) -> None:
    ids = await a_hub(seed)
    shown = ["need", "live", "wait", "stopped"]
    body = await page(signed_in, sort="seen", dir="desc", limit=2)
    assert body["total"] == 4
    assert body["offset"] == 0
    assert [row["id"] for row in body["issues"]] == [ids["live"], ids["wait"]]
    by_seen = await all_ids(signed_in, 2, sort="seen", dir="desc")
    assert by_seen == [ids[k] for k in ("live", "wait", "need", "stopped")]
    assert await all_ids(signed_in, 3, sort="seen", dir="asc") == list(reversed(by_seen))
    # What to do first, as the groups are ordered; set aside is not in the table.
    assert await all_ids(signed_in, 1, sort="state", dir="asc") == [ids[k] for k in shown]
    # The topic names an issue that has one, as the table does.
    assert await all_ids(signed_in, 2, sort="issue", dir="asc") == [
        ids[k] for k in ("need", "stopped", "live", "wait")
    ]
    assert await all_ids(signed_in, 4, sort="host", dir="asc") == [
        ids[k] for k in ("need", "wait", "live", "stopped")
    ]


async def test_the_table_groups_first_and_counts_each_group_over_every_page(
    signed_in: AsyncClient, seed: Seed
) -> None:
    ids = await a_hub(seed)
    body = await page(signed_in, sort="seen", dir="desc", group="host", limit=1)
    assert body["groups"] == [{"key": "db-1", "count": 2}, {"key": "web-1", "count": 2}]
    assert await all_ids(signed_in, 1, sort="seen", dir="desc", group="host") == [
        ids[k] for k in ("wait", "need", "live", "stopped")
    ]
    todo = await page(signed_in, sort="seen", dir="desc", group="todo")
    assert todo["groups"] == [
        {"key": "needs", "count": 1},
        {"key": "live", "count": 1},
        {"key": "wait", "count": 1},
        {"key": "stopped", "count": 1},
    ]
    assert [row["id"] for row in todo["issues"]] == [
        ids[k] for k in ("need", "live", "wait", "stopped")
    ]
    assert (await page(signed_in, group="none"))["groups"] == []


async def test_the_table_reads_the_whole_list_under_other_filters(
    signed_in: AsyncClient, seed: Seed
) -> None:
    ids = await a_hub(seed)
    db = await seed.source("db-9")
    done = await seed.issue(db, None, "ERROR done", status="resolved", count=1)
    every = await all_ids(signed_in, 10, status="all", sort="seen", dir="desc")
    assert set(every) == {*ids.values(), done}
    body = await page(signed_in, status="all", group="todo", sort="seen", dir="desc")
    assert {"key": "resolved", "count": 1} in body["groups"]
    assert (await page(signed_in, status="resolved"))["total"] == 1
    narrowed = await page(signed_in, q="export", sort="seen", dir="desc")
    assert [row["id"] for row in narrowed["issues"]] == [ids["stopped"]]
    one_host = await page(signed_in, source_id=db, status="all")
    assert [row["id"] for row in one_host["issues"]] == [done]


async def test_a_table_row_carries_what_a_list_row_does(signed_in: AsyncClient, seed: Seed) -> None:
    ids = await a_hub(seed)
    body = await page(signed_in, sort="state", dir="asc", limit=1)
    [row] = body["issues"]
    listed = (await signed_in.get(f"/api/issues/{ids['need']}")).json()
    for key in ("id", "title", "bucket", "source", "stream", "count", "first_seen_ms"):
        assert row[key] == listed[key]
    assert len(row["last_day"]) == 24
    assert body["now_ms"] == seed.now_ms


async def test_the_table_ties_by_id_so_that_pages_never_repeat_a_row(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    same = [
        await seed.issue(
            source, app, f"ERROR {n}", status="open", count=3, last_seen_ms=seed.now_ms - MIN
        )
        for n in range(5)
    ]
    assert await all_ids(signed_in, 2, sort="seen", dir="desc") == sorted(same, reverse=True)
    assert await all_ids(signed_in, 2, sort="seen", dir="asc") == sorted(same)


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ({"sort": "colour"}, "sort must be issue, host, svc, state, began, last or seen."),
        ({"dir": "up"}, "dir must be asc or desc."),
        ({"group": "kind"}, "group must be none, todo or host."),
        ({"offset": "-1"}, "offset must be a whole number from 0 to 1000000."),
        ({"limit": "201"}, "limit must be a whole number from 1 to 200."),
        ({"bucket": "live"}, "bucket is not taken by the table."),
    ],
)
async def test_the_tables_parameters_are_refused_plainly(
    signed_in: AsyncClient, query: dict[str, str], detail: str
) -> None:
    r = await signed_in.get(TABLE, params=query)
    assert (r.status_code, r.json()) == (422, {"detail": detail})


async def test_the_table_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get(TABLE)).status_code == 401
