"""Housekeeping deletes resolved noise the owner never touched, once it has been quiet long
enough, and keeps every issue the owner had a hand in."""

import logging
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store.housekeeping import NOISE_QUIET_DAYS, housekeep
from panoptes.store.settings import set_pipeline_settings
from seed import DAY, Seed

NOW = int(datetime(2026, 3, 15, 12, tzinfo=UTC).timestamp() * 1000)
OLD = NOW - (NOISE_QUIET_DAYS + 1) * DAY


async def issue_ids(engine: AsyncEngine) -> list[int]:
    async with engine.connect() as conn:
        return list((await conn.scalars(sa.select(schema.issues.c.id).order_by("id"))).all())


async def noise(seed: Seed, source: int, stream: int, title: str, **values: Any) -> int:
    row: dict[str, Any] = {
        "status": "resolved",
        "severity": "ignore",
        "last_seen_ms": OLD,
        "resolved_ms": OLD,
    }
    issue_id = await seed.issue(source, stream, title, **(row | values))
    await seed.insert(
        schema.issue_samples, issue_id=issue_id, at_ms=OLD, slot="first", text="WARN noise"
    )
    await seed.insert(
        schema.issue_events,
        issue_id=issue_id,
        at_ms=OLD,
        type="resolved",
        detail={"by": "routine"},
    )
    await seed.put(schema.issue_hours, issue_id=issue_id, hour_ms=OLD, count=3)
    return issue_id


async def test_quiet_untouched_noise_goes_with_its_detail(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    gone = await noise(seed, source, stream, "WARN gone")
    recent = await noise(
        seed, source, stream, "WARN recent", last_seen_ms=NOW - DAY, resolved_ms=NOW - DAY
    )
    digest = await noise(seed, source, stream, "WARN digest", severity="digest")
    still_open = await noise(seed, source, stream, "WARN open", status="open", resolved_ms=None)

    pruned = await housekeep(engine, NOW)

    assert pruned.noise_issues == 1
    assert await issue_ids(engine) == [recent, digest, still_open]
    async with engine.connect() as conn:
        for table in (schema.issue_samples, schema.issue_events, schema.issue_hours):
            left = await conn.scalar(
                sa.select(sa.func.count()).select_from(table).where(table.c.issue_id == gone)
            )
            assert left == 0, table.name


async def test_noise_the_owner_had_a_hand_in_stays(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    pinned = await noise(seed, source, stream, "WARN pinned", pin="ignore")
    muted = await noise(seed, source, stream, "WARN muted", muted_until_ms=NOW + DAY)
    acted = []
    for kind, detail in (
        ("muted", {"by": "owner"}),
        ("reopened", {"by": "owner"}),
        ("resolved", {"by": "owner"}),
        ("noted", {"by": "assistant"}),
        ("acknowledged", {"by": "assistant"}),
    ):
        issue_id = await noise(seed, source, stream, f"WARN event {kind}")
        await seed.insert(
            schema.issue_events, issue_id=issue_id, at_ms=OLD, type=kind, detail=detail
        )
        acted.append(issue_id)
    talked = await noise(seed, source, stream, "WARN talked")
    await seed.insert(
        schema.conversations,
        issue_id=talked,
        member_ids=[talked],
        data="",
        privacy="standard",
        hidden={},
        model="test-model",
        created_ms=OLD,
        updated_ms=OLD,
    )
    in_group = await noise(seed, source, stream, "WARN in a group thread")
    await seed.insert(
        schema.conversations,
        source_id=source,
        topic_key="disk",
        member_ids=[in_group],
        data="",
        privacy="standard",
        hidden={},
        model="test-model",
        created_ms=OLD,
        updated_ms=OLD,
    )
    ruled = await noise(seed, source, stream, "WARN ruled")
    await seed.insert(
        schema.ignore_rules,
        kind="fingerprint",
        stream_id=stream,
        value="log:WARN ruled",
        created_ms=OLD,
    )
    checked = await noise(seed, source, stream, "WARN checked")
    await seed.insert(
        schema.spot_checks,
        week="2026-W09",
        issue_id=checked,
        created_ms=OLD,
        answer="right",
        answered_ms=OLD,
    )
    alerted = await noise(seed, source, stream, "WARN alerted")
    notice = await seed.notification("alert", OLD)
    await seed.put(
        schema.notification_issues, notification_id=notice, issue_id=alerted, role="sent"
    )
    accepted = await noise(seed, source, stream, "WARN accepted")
    await seed.suggestion(issue_id=accepted, status="accepted")
    # A story still open speaks of its members, so none of them goes from under it.
    in_story = await noise(seed, source, stream, "WARN in a story")
    story = await seed.insert(schema.stories, began_ms=OLD, created_ms=OLD)
    await seed.put(
        schema.story_members, story_id=story, issue_id=in_story, onset_ms=OLD, joined_by="together"
    )

    fixed = await noise(seed, source, stream, "WARN fixed")
    await seed.insert(schema.fixes, issue_id=fixed, resolved_ms=OLD, at_ms=OLD, text="New disk.")

    before = await issue_ids(engine)
    pruned = await housekeep(engine, NOW)

    assert pruned.noise_issues == 0
    assert await issue_ids(engine) == before
    assert {
        pinned,
        muted,
        talked,
        in_group,
        ruled,
        checked,
        alerted,
        accepted,
        in_story,
        fixed,
    } <= set(before)
    assert set(acted) <= set(before)


async def test_noise_whose_events_may_already_be_gone_stays(engine: AsyncEngine) -> None:
    # Resolved before an earlier night pruned its events: whether the owner acted on it can no
    # longer be told, so it keeps its row as before.
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 7})
    await housekeep(engine, NOW - 30 * DAY)
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    long_ago = NOW - 40 * DAY
    kept = await seed.issue(
        source,
        stream,
        "WARN long ago",
        status="resolved",
        severity="ignore",
        last_seen_ms=long_ago,
        resolved_ms=long_ago,
    )
    gone = await seed.issue(
        source,
        stream,
        "WARN lately",
        status="resolved",
        severity="ignore",
        last_seen_ms=NOW - 20 * DAY,
        resolved_ms=NOW - 20 * DAY,
    )

    pruned = await housekeep(engine, NOW)

    assert pruned.noise_issues == 1
    ids = await issue_ids(engine)
    assert kept in ids and gone not in ids


async def test_a_shorter_resolved_period_shortens_the_wait(engine: AsyncEngine) -> None:
    # The owner's events of a resolved issue go after `keep_resolved_days`; noise must be judged
    # while they are still there, so it never waits longer than that.
    assert NOISE_QUIET_DAYS > 7
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 7})
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    eight = NOW - 8 * DAY
    await noise(seed, source, stream, "WARN eight days", last_seen_ms=eight, resolved_ms=eight)
    assert (await housekeep(engine, NOW)).noise_issues == 1


async def test_the_nights_log_counts_the_noise_forgotten(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await noise(seed, source, stream, "WARN gone")
    with caplog.at_level(logging.INFO, logger="panoptes.store.housekeeping"):
        await housekeep(engine, NOW)
    (record,) = [r for r in caplog.records if r.name == "panoptes.store.housekeeping"]
    assert record.getMessage().endswith("1 resolved issues of noise nobody touched.")


async def test_noise_a_suggestion_still_waits_on_stays_with_its_card(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    waited_on = await noise(seed, source, stream, "WARN waited on")
    dismissed = await noise(seed, source, stream, "WARN dismissed")
    card = await seed.suggestion("mcp_watch", "w1", issue_id=waited_on)
    await seed.suggestion("mcp_watch", "w2", issue_id=dismissed, status="dismissed")
    await housekeep(engine, NOW)
    async with engine.connect() as conn:
        kept = list(await conn.scalars(sa.select(schema.issues.c.id)))
        cards = list(await conn.scalars(sa.select(schema.suggestions.c.id)))
    assert kept == [waited_on]
    assert card in cards
