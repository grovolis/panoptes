"""The ledger: every standing change to how Panoptes judges, who made it and what it has done
since, read from what is stored."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.pipeline.routines import Schedule
from panoptes.store import routines as routine_store
from panoptes.store.ledger import Entry, read_ledger
from seed import DAY, H, Seed

EVERY_EVENING = Schedule(1440, 127, 19 * 60 + 10, 20)


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


@pytest.fixture
async def app(seed: Seed) -> tuple[int, int]:
    source = await seed.source("nas")
    return source, await seed.stream(source, "app")


async def ledger(engine: AsyncEngine, **how: Any) -> list[Entry]:
    async with engine.connect() as conn:
        return (await read_ledger(conn, **how)).entries


async def only(engine: AsyncEngine) -> Entry:
    [found] = await ledger(engine)
    return found


def place(entry: Entry) -> tuple[str | None, str | None]:
    return (
        None if entry.source is None else entry.source.name,
        None if entry.stream is None else entry.stream.name,
    )


async def decided(seed: Seed, kind: str, stream: int, by: str | None, at_ms: int) -> int:
    return await seed.suggestion(
        kind,
        f"stream:{stream}:{at_ms}",
        status="accepted",
        decided_ms=at_ms,
        decided_by=by,
        stream_id=stream,
    )


async def test_a_hub_nothing_has_been_changed_on_has_an_empty_ledger(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        found = await read_ledger(conn)
    assert (found.entries, found.total) == ([], 0)


async def test_an_ignore_rule_says_what_it_has_taken(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    await seed.insert(
        schema.ignore_rules,
        kind="regex",
        stream_id=app[1],
        value="cache (hit|miss)",
        note="Noisy by design",
        created_ms=now - 3 * DAY,
        matches=1204,
        last_matched_ms=now - H,
    )
    found = await only(engine)
    assert (found.kind, found.at_ms, found.by, place(found)) == (
        "rule",
        now - 3 * DAY,
        "owner",
        ("nas", "app"),
    )
    assert found.what == {"rule": "regex", "value": "cache (hit|miss)", "note": "Noisy by design"}
    assert found.since == {"matches": 1204, "last_matched_ms": now - H}


async def test_a_rule_for_the_whole_hub_names_no_place(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    await seed.insert(schema.ignore_rules, kind="regex", value="health", created_ms=now)
    found = await only(engine)
    assert place(found) == (None, None)
    assert found.since == {"matches": 0, "last_matched_ms": None}


@pytest.mark.parametrize(("origin", "by"), [("owner", "owner"), ("suggestion", "accepted")])
async def test_a_fact_says_how_often_it_was_sent_and_never_that_panoptes_made_it(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int], origin: str, by: str
) -> None:
    source, stream = app
    await seed.insert(
        schema.facts,
        source_id=source,
        stream_id=stream,
        text="Backups run nightly.",
        created_ms=now - DAY,
        origin=origin,
        counted_from_ms=now - DAY,
        uses=12,
        last_used_ms=now - H,
    )
    found = await only(engine)
    assert (found.kind, found.by, place(found)) == ("fact", by, ("nas", "app"))
    assert found.what == {"text": "Backups run nightly."}
    assert found.since == {"uses": 12, "last_used_ms": now - H}


async def hours(seed: Seed, origin: str, **scope: int) -> int:
    return await seed.insert(
        schema.quiet_hours,
        weekdays=0b1000001,
        start_minute=90,
        minutes=120,
        created_ms=seed.now_ms - 2 * DAY,
        origin=origin,
        held=6,
        stopped=4,
        **scope,
    )


async def test_quiet_hours_say_what_they_held_and_what_stopped(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    await hours(seed, "owner", source_id=app[0])
    found = await only(engine)
    assert (found.kind, found.by, found.at_ms, place(found)) == (
        "quiet_hours",
        "owner",
        now - 2 * DAY,
        ("nas", None),
    )
    assert found.what == {"days": ["mon", "sun"], "start": "01:30", "minutes": 120}
    assert found.since == {"held": 6, "stopped": 4}


@pytest.mark.parametrize(
    ("origin", "decider", "by"),
    [
        ("trial", "panoptes", "trial"),
        ("suggestion", "panoptes", "panoptes"),
        ("suggestion", "owner", "accepted"),
        ("suggestion", None, "accepted"),
        ("owner", "panoptes", "owner"),
    ],
)
async def test_quiet_hours_say_who_set_them(
    engine: AsyncEngine,
    seed: Seed,
    now: int,
    app: tuple[int, int],
    origin: str,
    decider: str | None,
    by: str,
) -> None:
    await hours(seed, origin, stream_id=app[1])
    await decided(seed, "quiet_hours", app[1], decider, now - 2 * DAY)
    [found] = [e for e in await ledger(engine) if e.kind == "quiet_hours"]
    assert (found.by, place(found)) == (by, ("nas", "app"))


async def test_hours_with_no_suggestion_kept_are_the_owners_acceptance(
    engine: AsyncEngine, seed: Seed, app: tuple[int, int]
) -> None:
    await hours(seed, "suggestion", stream_id=app[1])
    assert (await only(engine)).by == "accepted"


async def pinned(seed: Seed, source: int, name: str, pin: str, origin: str, at_ms: int) -> int:
    stream = await seed.stream(source, name, pin=pin, pin_origin=origin)
    await seed.insert(
        schema.stream_changes,
        stream_id=stream,
        at_ms=at_ms,
        kind="pinned",
        detail={"pin": pin, "from": None, "by": origin},
    )
    return stream


async def test_a_pin_to_the_digest_says_what_it_holds_and_what_got_worse_since(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source("nas")
    stream = await pinned(seed, source, "runner", "digest", "trial", now - 2 * DAY)
    held = [
        await seed.issue(source, stream, f"held {n}", severity="digest", verdict={"base": "alert"})
        for n in range(2)
    ]
    # Not held by the pin: judged for the digest anyway, pinned by itself, resolved, or alerting.
    await seed.issue(source, stream, "digest", severity="digest", verdict={"base": "digest"})
    await seed.issue(
        source, stream, "own", severity="digest", verdict={"base": "alert"}, pin="digest"
    )
    await seed.issue(
        source,
        stream,
        "over",
        severity="digest",
        verdict={"base": "alert"},
        status="resolved",
    )
    await seed.issue(source, stream, "let go", severity="alert", verdict={"base": "alert"})
    for issue, at_ms in ((held[0], now - DAY), (held[1], now - 3 * DAY)):
        await seed.insert(
            schema.issue_events, issue_id=issue, at_ms=at_ms, type="escalated", detail={}
        )
    found = await only(engine)
    assert (found.kind, found.by, found.at_ms, place(found)) == (
        "pin",
        "trial",
        now - 2 * DAY,
        ("nas", "runner"),
    )
    assert found.what == {"pin": "digest"}
    # Only what got worse since the pin was set.
    assert found.since == {"held": 2, "escalated": 1}


async def test_a_pin_to_noise_holds_what_was_judged_for_more(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source("nas")
    stream = await pinned(seed, source, "chatty", "ignore", "owner", now - DAY)
    await seed.issue(source, stream, "a", severity="ignore", verdict={"base": "digest"})
    await seed.issue(source, stream, "b", severity="ignore", verdict={"base": "alert"})
    await seed.issue(source, stream, "c", severity="ignore", verdict={"base": "ignore"})
    assert (await only(engine)).since == {"held": 2, "escalated": 0}


async def test_a_pin_to_alert_counts_nothing(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source("nas")
    await pinned(seed, source, "db", "alert", "owner", now - DAY)
    found = await only(engine)
    assert (found.what, found.since) == ({"pin": "alert"}, {})


@pytest.mark.parametrize(
    ("kind", "decider", "by"),
    [("calibration", "panoptes", "panoptes"), ("reflection", "owner", "accepted")],
)
async def test_a_suggested_pin_says_who_accepted_it(
    engine: AsyncEngine, seed: Seed, now: int, kind: str, decider: str, by: str
) -> None:
    source = await seed.source("nas")
    stream = await pinned(seed, source, "runner", "digest", "suggestion", now - DAY)
    # An earlier acceptance by the other is not the one that stands.
    other = "owner" if decider == "panoptes" else "panoptes"
    await decided(seed, "calibration", stream, other, now - 9 * DAY)
    await decided(seed, kind, stream, decider, now - DAY)
    [found] = [e for e in await ledger(engine) if e.kind == "pin"]
    assert found.by == by


async def test_a_pin_from_before_changes_were_recorded_and_one_of_a_gone_stream(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source("nas")
    await seed.stream(source, "old", pin="alert", first_seen_ms=now - 40 * DAY)
    await seed.stream(source, "gone", pin="alert", gone=True)
    found = await only(engine)
    assert (place(found), found.at_ms) == (("nas", "old"), now - 40 * DAY)


async def routine(seed: Seed, source: int, stream: int, origin: str, **values: Any) -> int:
    async with seed.engine.begin() as conn:
        return await routine_store.create(
            conn,
            source_id=source,
            stream_id=stream,
            name="Nightly backup",
            schedule=EVERY_EVENING,
            usual_minutes=4,
            long_minutes=12,
            origin=origin,
            now_ms=seed.now_ms - 3 * DAY,
            **values,
        )


async def test_a_routine_says_how_many_runs_did_not_come(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    routine_id = await routine(seed, source, stream, "owner")
    other = await routine(seed, source, await seed.stream(source, "db"), "owner")
    missed = await seed.observation(source, stream, f"routine_missed:{routine_id}")
    for kind in ("created", "resolved", "returned", "escalated"):
        await seed.insert(schema.issue_events, issue_id=missed, at_ms=now - H, type=kind, detail={})
    overran = await seed.observation(source, stream, f"routine_overran:{routine_id}")
    await seed.insert(
        schema.issue_events, issue_id=overran, at_ms=now - H, type="created", detail={}
    )
    found = {e.stream.name: e for e in await ledger(engine) if e.stream is not None}
    assert (found["app"].kind, found["app"].by, found["app"].what) == (
        "routine",
        "owner",
        {"name": "Nightly backup"},
    )
    assert found["app"].since == {"missed": 2}
    assert found["db"].since == {"missed": 0}
    assert other != routine_id


@pytest.mark.parametrize(("decider", "by"), [("panoptes", "panoptes"), ("owner", "accepted")])
async def test_a_learnt_routine_says_who_accepted_it(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int], decider: str, by: str
) -> None:
    source, stream = app
    suggestion = await decided(seed, "routine", stream, decider, now - 3 * DAY)
    await routine(seed, source, stream, "suggestion", suggestion_id=suggestion)
    [found] = [e for e in await ledger(engine) if e.kind == "routine"]
    assert found.by == by


@pytest.mark.parametrize(
    ("kind", "entry"), [("stale_rule", "rule_removed"), ("stale_fact", "fact_removed")]
)
async def test_what_a_suggestion_removed_is_listed_with_nothing_counted(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int], kind: str, entry: str
) -> None:
    source, stream = app
    await seed.suggestion(
        kind,
        "gone",
        title="Stop ignoring lines that match deprecated",
        status="accepted",
        decided_ms=now - DAY,
        decided_by="panoptes",
        source_id=source,
        stream_id=stream,
    )
    # One still open, dismissed or of another kind removed nothing.
    await seed.suggestion(kind, "open")
    await seed.suggestion(kind, "no", status="dismissed", decided_ms=now)
    await seed.suggestion("fact", "other", status="accepted", decided_ms=now)
    found = await only(engine)
    assert (found.kind, found.by, found.at_ms, place(found)) == (
        entry,
        "panoptes",
        now - DAY,
        ("nas", "app"),
    )
    assert found.what == {"title": "Stop ignoring lines that match deprecated"}
    assert found.since == {}


async def test_the_newest_change_comes_first_and_the_ledger_is_read_in_pages(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    for n in range(5):
        await seed.insert(
            schema.ignore_rules, kind="regex", value=f"rule {n}", created_ms=now - n * DAY
        )
    await seed.insert(
        schema.facts,
        text="A fact.",
        created_ms=now - 36 * H,
        origin="owner",
        counted_from_ms=now,
    )
    async with engine.connect() as conn:
        first = await read_ledger(conn, limit=3)
        rest = await read_ledger(conn, offset=3, limit=50)
        beyond = await read_ledger(conn, offset=10)
        capped = await read_ledger(conn, limit=10_000)
    said = [e.what.get("value") or e.what["text"] for e in first.entries + rest.entries]
    assert said == ["rule 0", "rule 1", "A fact.", "rule 2", "rule 3", "rule 4"]
    assert (first.total, rest.total, beyond.total) == (6, 6, 6)
    assert (len(first.entries), len(rest.entries), beyond.entries) == (3, 3, [])
    assert len(capped.entries) == 6


async def test_a_watch_says_what_it_watches_and_how_loud(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    await seed.insert(
        schema.watches,
        scope="stream",
        source_id=app[0],
        stream_id=app[1],
        title="app",
        loud="alert",
        cadence="back",
        reason="Not sent anywhere.",
        origin="owner",
        created_ms=now - DAY,
        changed_ms=now - DAY,
    )
    found = await only(engine)
    assert (found.kind, found.by, found.at_ms, place(found)) == (
        "watch",
        "owner",
        now - DAY,
        ("nas", "app"),
    )
    assert found.what == {"scope": "stream", "title": "app", "loud": "alert", "cadence": "back"}
    assert found.since == {}
