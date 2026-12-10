from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store import quiet_hours as store
from panoptes.store.quiet_hours import ALL_DAYS, Open
from seed import Seed

LONDON = ZoneInfo("Europe/London")
NOW = int(datetime(2026, 12, 3, 12, tzinfo=UTC).timestamp() * 1000)


def _ms(hour: int, minute: int = 0) -> int:
    return int(datetime(2026, 12, 3, hour, minute, tzinfo=LONDON).timestamp() * 1000)


async def _issue(seed: Seed, source_id: int, **values: Any) -> int:
    row: dict[str, Any] = {
        "source_id": source_id,
        "kind": "observation",
        "key": "k",
        "title": "T",
        "status": "open",
        "first_seen_ms": NOW,
        "last_seen_ms": NOW,
        "count": 1,
        "episode_started_ms": NOW,
        "returns": [],
    }
    return await seed.insert(schema.issues, **(row | values))


@pytest.mark.parametrize(
    "values",
    [
        {"source_id": 1, "stream_id": 1},
        {},
        {"source_id": 1, "weekdays": 0},
        {"source_id": 1, "weekdays": 128},
        {"source_id": 1, "minutes": 14},
        {"source_id": 1, "minutes": 1441},
        {"source_id": 1, "start_minute": 1440},
        {"source_id": 1, "start_minute": -1},
    ],
)
async def test_add_refuses_what_cannot_be_hours(
    engine: AsyncEngine, values: dict[str, Any]
) -> None:
    seed = Seed(engine, NOW)
    await seed.source("alpha")
    arguments: dict[str, Any] = {
        "weekdays": ALL_DAYS,
        "start_minute": 120,
        "minutes": 90,
        "now_ms": NOW,
        "origin": "owner",
    } | values
    async with engine.begin() as conn:
        with pytest.raises(ValueError):
            await store.add(conn, **arguments)
    async with engine.connect() as conn:
        assert await store.listing(conn) == []


async def test_add_keeps_what_it_was_given_and_lists_in_order(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    stream_id = await seed.stream(source_id, "web")
    async with engine.begin() as conn:
        first = await store.add(
            conn,
            source_id=source_id,
            weekdays=0b0000011,
            start_minute=1439,
            minutes=1440,
            now_ms=NOW,
            origin="owner",
        )
        second = await store.add(
            conn,
            stream_id=stream_id,
            weekdays=ALL_DAYS,
            start_minute=0,
            minutes=15,
            now_ms=NOW + 1,
            origin="suggestion",
        )
        listed = await store.listing(conn)
    assert [row.id for row in listed] == [first, second]
    assert (listed[0].source_id, listed[0].stream_id) == (source_id, None)
    assert (listed[0].weekdays, listed[0].start_minute, listed[0].minutes) == (3, 1439, 1440)
    assert (listed[0].created_ms, listed[0].origin) == (NOW, "owner")
    assert (listed[1].source_id, listed[1].stream_id) == (None, stream_id)
    assert listed[1].origin == "suggestion"


async def test_the_database_refuses_hours_with_both_scopes_or_none(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    stream_id = await seed.stream(source_id, "web")
    row: dict[str, Any] = {
        "weekdays": ALL_DAYS,
        "start_minute": 0,
        "minutes": 60,
        "created_ms": NOW,
        "origin": "owner",
    }
    for scope in ({"source_id": source_id, "stream_id": stream_id}, {}):
        with pytest.raises(sa.exc.IntegrityError):
            await seed.insert(schema.quiet_hours, **(row | scope))


async def test_remove_frees_the_issues_it_held_and_deletes_the_row(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    async with engine.begin() as conn:
        hours_id = await store.add(
            conn,
            source_id=source_id,
            weekdays=ALL_DAYS,
            start_minute=0,
            minutes=60,
            now_ms=NOW,
            origin="owner",
        )
    held = await _issue(seed, source_id, key="held", quiet_hours_id=hours_id, quiet_until_ms=NOW)
    other = await _issue(seed, source_id, key="other")
    async with engine.begin() as conn:
        assert await store.remove(conn, hours_id) is True
        assert await store.remove(conn, hours_id) is False
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                sa.select(
                    schema.issues.c.id,
                    schema.issues.c.quiet_hours_id,
                    schema.issues.c.quiet_until_ms,
                ).order_by(schema.issues.c.id)
            )
        ).all()
        assert await store.listing(conn) == []
    assert [tuple(row) for row in rows] == [(held, None, None), (other, None, None)]


async def test_deleting_a_stream_or_a_source_takes_its_hours_with_it(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    stream_id = await seed.stream(source_id, "web")
    other = await seed.source("beta")
    async with engine.begin() as conn:
        for scope in ({"stream_id": stream_id}, {"source_id": other}):
            await store.add(
                conn,
                weekdays=ALL_DAYS,
                start_minute=0,
                minutes=60,
                now_ms=NOW,
                origin="owner",
                **scope,
            )
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == stream_id))
        assert [row.source_id for row in await store.listing(conn)] == [other]
        await conn.execute(sa.delete(schema.sources).where(schema.sources.c.id == other))
        assert await store.listing(conn) == []


async def test_for_scope_gives_those_of_the_stream_and_of_its_source(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    beta = await seed.source("beta")
    web = await seed.stream(alpha, "web")
    db = await seed.stream(alpha, "db")
    elsewhere = await seed.stream(beta, "web")
    ids: dict[str, int] = {}
    async with engine.begin() as conn:
        for name, scope in (
            ("alpha", {"source_id": alpha}),
            ("beta", {"source_id": beta}),
            ("web", {"stream_id": web}),
            ("db", {"stream_id": db}),
            ("elsewhere", {"stream_id": elsewhere}),
        ):
            ids[name] = await store.add(
                conn,
                weekdays=ALL_DAYS,
                start_minute=0,
                minutes=60,
                now_ms=NOW,
                origin="owner",
                **scope,
            )
    async with engine.connect() as conn:
        for_web = await store.for_scope(conn, alpha, web)
        for_source = await store.for_scope(conn, alpha, None)
    assert [row.id for row in for_web] == [ids["alpha"], ids["web"]]
    assert [row.id for row in for_source] == [ids["alpha"]]


async def test_open_now_gives_only_the_hours_that_are_open_with_their_end(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    stream_id = await seed.stream(source_id, "web")
    async with engine.begin() as conn:
        by_source = await store.add(
            conn,
            source_id=source_id,
            weekdays=ALL_DAYS,
            start_minute=11 * 60 + 30,
            minutes=90,
            now_ms=NOW,
            origin="owner",
        )
        await store.add(
            conn,
            source_id=source_id,
            weekdays=ALL_DAYS,
            start_minute=2 * 60,
            minutes=60,
            now_ms=NOW,
            origin="owner",
        )
        by_stream = await store.add(
            conn,
            stream_id=stream_id,
            weekdays=ALL_DAYS,
            start_minute=11 * 60 + 59,
            minutes=30,
            now_ms=NOW,
            origin="suggestion",
        )
        opened = await store.open_now(conn, _ms(12, 0), LONDON)
    assert opened == [
        Open(by_source, source_id, None, _ms(13, 0), "owner"),
        Open(by_stream, None, stream_id, _ms(12, 29), "suggestion"),
    ]


async def _linked(engine: AsyncEngine, issue_id: int) -> tuple[int | None, int | None]:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                sa.select(schema.issues.c.quiet_hours_id, schema.issues.c.quiet_until_ms).where(
                    schema.issues.c.id == issue_id
                )
            )
        ).one()
    return row.quiet_hours_id, row.quiet_until_ms


async def _hours(engine: AsyncEngine, **scope: int) -> int:
    async with engine.begin() as conn:
        return await store.add(
            conn,
            **scope,
            weekdays=ALL_DAYS,
            start_minute=120,
            minutes=60,
            now_ms=NOW,
            origin="suggestion",
        )


async def test_link_quiet_takes_the_matching_hours_that_end_latest(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    beta = await seed.source("beta")
    web = await seed.stream(alpha, "web")
    db = await seed.stream(alpha, "db")
    issue = await _issue(seed, alpha, stream_id=web)
    on_web = await _hours(engine, stream_id=web)
    on_alpha = await _hours(engine, source_id=alpha)
    on_db = await _hours(engine, stream_id=db)
    on_beta = await _hours(engine, source_id=beta)
    opened = [
        Open(on_web, None, web, NOW + 10),
        Open(on_alpha, alpha, None, NOW + 20),
        Open(on_db, None, db, NOW + 30),
        Open(on_beta, beta, None, NOW + 40),
    ]
    async with engine.begin() as conn:
        assert await store.link_quiet(conn, issue, alpha, web, opened, hard_rule=False) == on_alpha
    assert await _linked(engine, issue) == (on_alpha, NOW + 20)

    async with engine.begin() as conn:
        assert await store.link_quiet(conn, issue, alpha, web, opened[:1], hard_rule=False) == (
            on_web
        )
    assert await _linked(engine, issue) == (on_web, NOW + 10)

    # None open for it: the link ends.
    async with engine.begin() as conn:
        assert await store.link_quiet(conn, issue, alpha, web, opened[2:], hard_rule=False) is None
    assert await _linked(engine, issue) == (None, None)


async def test_link_quiet_never_links_a_hard_rule(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    issue = await _issue(seed, alpha, hard_rule=True)
    hours = await _hours(engine, source_id=alpha)
    opened = [Open(hours, alpha, None, NOW + 10)]
    async with engine.begin() as conn:
        assert await store.link_quiet(conn, issue, alpha, None, opened, hard_rule=True) is None
    assert await _linked(engine, issue) == (None, None)


async def test_link_quiet_skips_hours_removed_since_they_were_read(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    issue = await _issue(seed, alpha)
    hours = await _hours(engine, source_id=alpha)
    opened = [Open(hours, alpha, None, NOW + 10)]
    async with engine.begin() as conn:
        assert await store.remove(conn, hours)
    async with engine.begin() as conn:
        assert await store.link_quiet(conn, issue, alpha, None, opened, hard_rule=False) is None
    assert await _linked(engine, issue) == (None, None)


async def test_hours_on_trial_hold_an_issue_until_it_gets_worse(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    web = await seed.stream(alpha, "web")
    issue = await _issue(seed, alpha, stream_id=web)
    hours = await _hours(engine, stream_id=web)
    opened = [Open(hours, None, web, NOW + 10, "trial")]
    async with engine.begin() as conn:
        assert await store.link_quiet(conn, issue, alpha, web, opened, hard_rule=False) == hours
    assert await _linked(engine, issue) == (hours, NOW + 10)
    # It got worse: hours Panoptes set alone let go of it, so its alert goes out now.
    async with engine.begin() as conn:
        held = await store.link_quiet(
            conn, issue, alpha, web, opened, hard_rule=False, escalated=True
        )
    assert held is None
    assert await _linked(engine, issue) == (None, None)


@pytest.mark.parametrize("origin", ["owner", "suggestion"])
async def test_hours_that_are_no_trial_hold_an_issue_that_got_worse_too(
    engine: AsyncEngine, origin: str
) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    issue = await _issue(seed, alpha)
    hours = await _hours(engine, source_id=alpha)
    opened = [Open(hours, alpha, None, NOW + 10, origin)]
    async with engine.begin() as conn:
        held = await store.link_quiet(
            conn, issue, alpha, None, opened, hard_rule=False, escalated=True
        )
    assert held == hours


async def test_an_issue_that_got_worse_falls_back_to_other_hours_that_are_no_trial(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    web = await seed.stream(alpha, "web")
    issue = await _issue(seed, alpha, stream_id=web)
    trial = await _hours(engine, stream_id=web)
    own = await _hours(engine, source_id=alpha)
    opened = [Open(trial, None, web, NOW + 50, "trial"), Open(own, alpha, None, NOW + 10, "owner")]
    async with engine.begin() as conn:
        held = await store.link_quiet(
            conn, issue, alpha, web, opened, hard_rule=False, escalated=True
        )
    assert held == own


async def test_each_beginning_the_hours_hold_is_counted_on_them(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    first = await _issue(seed, alpha)
    second = await _issue(seed, alpha, key="another")
    hard = await _issue(seed, alpha, key="hard", hard_rule=True)
    hours = await _hours(engine, source_id=alpha)
    other = await _hours(engine, source_id=alpha)
    opened = [Open(hours, alpha, None, NOW + 20), Open(other, alpha, None, NOW + 10)]
    async with engine.begin() as conn:
        for issue in (first, second, first):
            assert await store.link_quiet(conn, issue, alpha, None, opened, hard_rule=False)
        assert await store.link_quiet(conn, hard, alpha, None, opened, hard_rule=True) is None
        await store.count_stopped(conn, hours)
        held = {h.id: (h.held, h.stopped) for h in await store.listing(conn)}
    # Only the hours that hold it count it, and a hard rule is never held.
    assert held == {hours: (3, 1), other: (0, 0)}
