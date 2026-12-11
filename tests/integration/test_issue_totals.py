"""The Issues page's counts of where each open issue is shown, taken in one statement: the same
answers as the statements they replaced, over the made-up hub and over rows that reach every rule
of placement, and the placement read once, with no probe for each row."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import and_, case, event, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from accounts import Clock
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.db.schema import issue_events, issues
from panoptes.store import buckets, views
from panoptes.store.buckets import BUCKETS, STOPPED_MS, placed_subquery, source_wide
from panoptes.store.views import _list_filters, _suggested, list_issues
from scene import build_scene
from seed import DAY, MIN, H, Seed

NOW = 1_796_338_020_000

_RESOLVED = "resolved"


def _old_shares_topic(table: Any) -> Any:
    """The rule as it was, an `EXISTS` for each row: the reference the new one must agree with."""
    t = table.c
    other = issues.alias("same_topic").c
    sibling = (
        select(1)
        .where(
            func.lower(other.topic) == func.lower(t.topic),
            other.status != _RESOLVED,
            other.id != t.id,
            not_(source_wide(other)),
        )
        .exists()
    )
    return and_(
        t.topic.is_not(None), t.topic != "", t.status != _RESOLVED, not_(source_wide(t)), sibling
    )


async def _old_counts(
    conn: AsyncConnection, filters: list[Any], now_ms: int, since_ms: int | None
) -> dict[str, Any]:
    """The four statements the totals took before, each placing every open issue again."""
    c = issues.c

    def placed() -> Any:
        return placed_subquery(filters, now_ms)

    q = placed()
    counted = dict.fromkeys(BUCKETS, 0)
    for name, n in await conn.execute(select(q.c.placed, func.count()).group_by(q.c.placed)):
        counted[name] = n
    p = placed()
    suggestions = (
        await conn.execute(
            select(func.count())
            .select_from(issues.join(p, p.c.id == c.id))
            .where(p.c.placed != "aside", _suggested(now_ms))
        )
    ).scalar_one()
    p = placed()
    ignores = (
        await conn.execute(
            select(func.count())
            .select_from(issues.join(p, p.c.id == c.id))
            .where(
                p.c.placed == "aside",
                c.kind == "log",
                c.stream_id.is_not(None),
                c.hard_rule.is_(False),
                func.json_extract(c.verdict, "$.action") == "ignore_pattern",
            )
        )
    ).scalar_one()
    since = None
    if since_ms is not None:
        p = placed()
        news = (
            select(1)
            .where(
                issue_events.c.issue_id == c.id,
                issue_events.c.type.in_(("escalated", "returned", "alert_sent")),
                issue_events.c.at_ms > since_ms,
            )
            .exists()
        )
        kind = case(
            (and_(p.c.placed == "needs", or_(c.first_seen_ms > since_ms, news)), "needs"),
            (and_(p.c.placed != "aside", c.first_seen_ms > since_ms), "new"),
            (and_(p.c.placed == "stopped", c.last_seen_ms + STOPPED_MS > since_ms), "stopped"),
            else_=None,
        )
        since = dict.fromkeys(("needs", "new", "stopped"), 0)
        for name, n in await conn.execute(
            select(kind, func.count()).select_from(issues.join(p, p.c.id == c.id)).group_by(kind)
        ):
            if name is not None:
                since[name] = n
    return {
        "buckets": counted,
        "suggestions": suggestions,
        "suggested_ignores": ignores,
        "since": since,
    }


def _new_of(totals: views.Totals) -> dict[str, Any]:
    return {
        "buckets": totals.buckets,
        "suggestions": totals.suggestions,
        "suggested_ignores": totals.suggested_ignores,
        "since": totals.since,
    }


async def _placements(conn: AsyncConnection, filters: list[Any], now_ms: int) -> set[Any]:
    q = placed_subquery(filters, now_ms)
    rows = await conn.execute(select(q.c.id, q.c.bucket, q.c.placed, q.c.set_key, q.c.set_seen))
    return {tuple(row) for row in rows}


# The filters a list may take, each with the keyword arguments `list_issues` takes for it.
_LISTS: list[dict[str, Any]] = [
    {},
    {"status": "all"},
    {"kind": "log"},
    {"severity": "ignore"},
    {"q": "disk"},
    {"min_level": 50},
    {"topic": "Disk"},
]


async def _assert_same(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, now_ms: int, extra: list[dict[str, Any]]
) -> int:
    """Old and new agree under every list's filters and with and without `since`; the number of
    comparisons made, so that a test cannot pass by comparing nothing."""
    compared = 0
    for kw in [*_LISTS, *extra]:
        for since in (None, now_ms - H, now_ms - DAY):
            args = {"status": "open"} | kw
            filters = _list_filters(
                **{
                    "status": args["status"],
                    "source_id": args.get("source_id"),
                    "stream_id": args.get("stream_id"),
                    "q": args.get("q"),
                    "min_level": args.get("min_level"),
                    "kind": args.get("kind"),
                    "severity": args.get("severity"),
                    "topic": args.get("topic"),
                }
            )
            async with engine.connect() as conn:
                page = await list_issues(conn, now_ms=now_ms, since=since, limit=1, **args)
                assert page.totals is not None
                new = _new_of(page.totals)
                new_placed = await _placements(conn, filters, now_ms)
                with monkeypatch.context() as m:
                    m.setattr(buckets, "shares_topic", _old_shares_topic)
                    old = await _old_counts(conn, filters, now_ms, since)
                    old_placed = await _placements(conn, filters, now_ms)
            assert new == old, (kw, since)
            assert new_placed == old_placed, (kw, since)
            compared += 1
    return compared


async def test_the_made_up_hub_counts_as_before(
    engine: AsyncEngine, box: SecretBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await build_scene(engine, box, NOW)
    async with engine.connect() as conn:
        open_ = (
            await conn.execute(select(func.count()).where(issues.c.status != _RESOLVED))
        ).scalar_one()
    assert open_ > 20
    hosts = [{"source_id": n} for n in range(1, 6)]
    assert await _assert_same(engine, monkeypatch, NOW, hosts) == 3 * (len(_LISTS) + 5)


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


def _verdict(action: str, **said: Any) -> dict[str, Any]:
    return {"action": action, "by": "model", "base": "digest"} | said


async def _every_case(seed: Seed) -> tuple[int, int]:
    """Rows reaching each rule of placement, each pin and mute, maintenance settled and not, and
    every suggestion the page counts."""
    now = seed.now_ms
    nas = await seed.source()
    box = await seed.source("box")
    off = await seed.source("off", enabled=False)
    down = await seed.source("down", unreachable_since_ms=now - H)
    app = await seed.stream(nas, "app")
    db = await seed.stream(nas, "db", pin="ignore")
    web = await seed.stream(box, "web")
    open_window = await seed.insert(
        schema.maintenance_windows, start_ms=now - H, end_ms=now, limit_ms=now + H
    )
    settled = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 3 * H,
        end_ms=now - 2 * H,
        limit_ms=now - H,
        settled_ms=now - 2 * H,
    )
    o: dict[str, Any] = {"status": "open"}
    made = [
        await seed.issue(nas, app, "hard", hard_rule=True, **o),
        await seed.issue(nas, app, "new"),
        await seed.issue(nas, app, "worse", status="worse"),
        await seed.issue(nas, app, "returned", status="returned", first_seen_ms=now - DAY),
        await seed.issue(
            nas,
            app,
            "urgent",
            severity="alert",
            verdict=_verdict("fix", base="alert"),
            **o,
        ),
        await seed.issue(
            nas,
            app,
            "escalated",
            severity="alert",
            escalated_ms=now,
            episode_started_ms=now - H,
            **o,
        ),
        await seed.issue(
            nas, app, "noise", severity="ignore", verdict=_verdict("ignore_pattern"), **o
        ),
        await seed.issue(
            nas,
            app,
            "noise hard",
            severity="ignore",
            hard_rule=True,
            verdict=_verdict("ignore_pattern"),
            **o,
        ),
        await seed.issue(
            nas, app, "muted", muted_until_ms=now + H, verdict=_verdict("mute_day"), **o
        ),
        await seed.issue(
            nas, app, "mute over", muted_until_ms=now - H, verdict=_verdict("mute_hour"), **o
        ),
        await seed.issue(nas, app, "pinned", pin="ignore", verdict=_verdict("pin_ignore"), **o),
        await seed.issue(nas, db, "stream pinned", verdict=_verdict("ignore_pattern"), **o),
        await seed.issue(nas, db, "own pin", pin="alert", severity="alert", **o),
        await seed.issue(off, None, "off host", **o),
        await seed.observation(down, None, "unreachable", **o),
        await seed.observation(box, None, "unreachable", **o),
        await seed.observation(nas, None, "disk:warn", topic="Disk", **o),
        await seed.observation(box, None, "disk:warn", topic="disk", **o),
        await seed.issue(nas, app, "held", maintenance_id=open_window, **o),
        await seed.issue(nas, app, "let out", maintenance_id=settled, **o),
        await seed.issue(
            nas, app, "live", last_seen_ms=now - 30 * MIN, verdict=_verdict("resolve"), **o
        ),
        await seed.issue(
            nas, app, "wait", last_seen_ms=now - 5 * H, verdict=_verdict("pin_digest"), **o
        ),
        await seed.issue(nas, app, "stopped", last_seen_ms=now - 13 * H, **o),
        await seed.issue(
            nas,
            app,
            "stopped lately",
            last_seen_ms=now - 13 * H,
            first_seen_ms=now - 2 * DAY,
            **o,
        ),
        # A topic two open issues share, one live, so that the other rises with it.
        await seed.issue(nas, app, "disk full", topic="Disk", last_seen_ms=now - 30 * MIN, **o),
        await seed.issue(box, web, "disk slow", topic="DISK", last_seen_ms=now - 13 * H, **o),
        # A topic one open issue has, the other of it resolved.
        await seed.issue(nas, app, "cert", topic="Certs", last_seen_ms=now - 5 * H, **o),
        await seed.issue(box, web, "cert old", topic="certs", status="resolved"),
        # A pattern on two hosts, and one on a single host twice over.
        await seed.issue(nas, app, "timeout", last_seen_ms=now - 13 * H, **o),
        await seed.issue(box, web, "timeout", last_seen_ms=now - 5 * H, **o),
        await seed.issue(box, web, "retry", topic="", last_seen_ms=now - 5 * H, **o),
        await seed.issue(nas, app, "gone", status="resolved", verdict=_verdict("resolve")),
        await seed.issue(nas, app, "bad action", verdict=_verdict("dance"), **o),
    ]
    await seed.insert(
        issue_events, issue_id=made[0], at_ms=now - 10 * MIN, type="alert_sent", detail={}
    )
    await seed.insert(
        issue_events, issue_id=made[3], at_ms=now - 2 * DAY, type="returned", detail={}
    )
    return nas, app


async def test_every_case_counts_as_before(
    engine: AsyncEngine, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    nas, app = await _every_case(seed)
    extra = [{"source_id": nas}, {"stream_id": app}]
    assert await _assert_same(engine, monkeypatch, seed.now_ms, extra) == 3 * (len(_LISTS) + 2)
    async with engine.connect() as conn:
        page = await list_issues(conn, now_ms=seed.now_ms, limit=1)
    assert page.totals is not None
    # Every group is reached, so that the comparison above is over each of them.
    assert all(page.totals.buckets[b] > 0 for b in BUCKETS), page.totals.buckets
    assert page.totals.suggestions > 0
    assert page.totals.suggested_ignores > 0


@contextmanager
def _statements(engine: AsyncEngine) -> Iterator[list[str]]:
    said: list[str] = []

    def before(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        said.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", before)
    try:
        yield said
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before)


async def test_the_totals_place_the_issues_once(engine: AsyncEngine, seed: Seed) -> None:
    await _every_case(seed)
    with _statements(engine) as said:
        async with engine.connect() as conn:
            await list_issues(conn, now_ms=seed.now_ms, since=seed.now_ms - H, with_totals=True)
    windowed = [s for s in said if "OVER (PARTITION BY" in s]
    # The page's own rows are read without placement; the totals place every open issue once.
    assert len(windowed) == 1, [re.sub(r"\s+", " ", s)[:80] for s in windowed]


async def test_placement_probes_no_row_by_row(engine: AsyncEngine, seed: Seed) -> None:
    """Whether an issue shares its topic is read from the topics' counts, made once for the
    statement, not by a search of every issue with that topic for each open row."""
    await _every_case(seed)
    q = placed_subquery([], seed.now_ms)
    async with engine.connect() as conn:
        text = str(q.select().compile(conn.sync_connection, compile_kwargs={"literal_binds": True}))
        plan = [str(row[-1]) for row in await conn.exec_driver_sql("EXPLAIN QUERY PLAN " + text)]
    assert not [step for step in plan if "CORRELATED" in step], plan
