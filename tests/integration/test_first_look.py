"""The first look: the one message, made once a host's first read is judged, telling the owner
what was already wrong when Panoptes started watching it."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.notify.alerts import AlertTally, plan_alerts
from panoptes.notify.message import Message
from panoptes.store.first_look import WAIT_MS
from panoptes.store.notify import Assignment, add_channel, set_notification_settings
from seed import MIN, Seed

T = 1_800_000_000_000
TITLE = "What Panoptes found when it started watching nas"


def verdict(severity: str, summary: str = "") -> dict[str, Any]:
    return {"summary": summary, "by": "model", "base": severity}


async def plan(engine: AsyncEngine, now_ms: int) -> AlertTally:
    tally = await plan_alerts(engine, now_ms)
    assert tally.errors == ()
    return tally


async def rows(engine: AsyncEngine, table: sa.Table, *where: Any) -> list[Any]:
    async with engine.connect() as conn:
        return list(await conn.execute(sa.select(table).where(*where)))


async def looks(engine: AsyncEngine) -> list[Any]:
    n = schema.notifications.c
    return await rows(engine, schema.notifications, n.kind == "alert", n.title.like("What %"))


async def first_read(seed: Seed, read_ms: int = T - 10 * MIN, **values: Any) -> int:
    return await seed.source("nas", first_read_ms=read_ms, first_look_ms=None, **values)


@pytest.fixture(autouse=True)
async def phone(engine: AsyncEngine, box: SecretBox) -> int:
    """A channel that takes alerts, without which a first look waits."""
    async with engine.begin() as conn:
        added = await add_channel(
            conn,
            box,
            name="Phone",
            kind="apprise",
            assignment=Assignment(True, False, False),
            url="json://hooks.example.test/alerts",
            now_ms=T,
        )
    return added.id


async def baseline(seed: Seed, source: int, title: str, severity: str | None, **values: Any) -> int:
    stream = await seed.stream(source, title.split()[0].lower())
    judged = {} if severity is None else {"severity": severity, "verdict": verdict(severity)}
    return await seed.issue(
        source, stream, title, status="open", baseline=True, **(judged | values)
    )


async def test_once_its_baseline_is_judged_the_host_s_first_look_is_made_once(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, T)
    source = await first_read(seed)
    disk = await baseline(
        seed, source, "Disk ERROR no space left", "alert", verdict=verdict("alert", "Disk full.")
    )
    await baseline(seed, source, "Cron WARNING ran late", "digest")
    await baseline(seed, source, "Web INFO health check", "ignore")
    tally = await plan(engine, T)
    assert tally.messages == 1
    [made] = await looks(engine)
    assert (made.title, made.source_id) == (TITLE, source)
    message = Message.from_json(made.message)
    assert message.sections[0].text == "1 problem was already there and needs you."
    [(_, items)] = message.items
    assert [(item.title, item.where) for item in items] == [("Disk full.", "disk")]
    assert items[0].link is None or items[0].link.endswith(f"/issues/{disk}")
    # It names no issue as alerted, so that it holds back no alert by the cool-down and counts
    # as no delivered alert for learning.
    assert await rows(engine, schema.notification_issues) == []
    [row] = await rows(engine, schema.sources)
    assert row.first_look_ms == T
    # Made once, whatever is found later.
    await baseline(seed, source, "Queue ERROR backlog", "alert")
    assert (await plan(engine, T + MIN)).messages == 0
    assert len(await looks(engine)) == 1


async def test_it_waits_for_its_verdicts_for_up_to_an_hour(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    read_ms = T - 10 * MIN
    source = await first_read(seed, read_ms)
    await baseline(seed, source, "Disk ERROR no space left", None)
    assert (await plan(engine, T)).messages == 0
    assert (await plan(engine, read_ms + WAIT_MS - 1)).messages == 0
    assert (await plan(engine, read_ms + WAIT_MS)).messages == 1
    [made] = await looks(engine)
    texts = [s.text for s in Message.from_json(made.message).sections]
    assert "1 is still being judged, and will be in the digest." in texts


async def test_a_muted_baseline_issue_neither_holds_it_back_nor_is_told(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, T)
    source = await first_read(seed)
    await baseline(seed, source, "Disk ERROR no space left", None, muted_until_ms=T + MIN)
    await baseline(seed, source, "Web ERROR bad gateway", "alert", muted_until_ms=T + MIN)
    assert (await plan(engine, T)).messages == 1
    [made] = await looks(engine)
    message = Message.from_json(made.message)
    assert message.items == ()
    [section] = message.sections
    assert section.text.endswith("the host looked healthy.")


async def test_a_host_with_nothing_wrong_is_told_it_looked_healthy(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    await first_read(seed)
    assert (await plan(engine, T)).messages == 1
    [made] = await looks(engine)
    [section] = Message.from_json(made.message).sections
    assert section.text.endswith("the host looked healthy.")


async def told_in_alert(seed: Seed, issue: int, *, delivered: bool = True) -> None:
    told = await seed.insert(
        schema.notifications, kind="alert", created_ms=T - 5 * MIN, title="t", message={}
    )
    await seed.put(schema.notification_issues, notification_id=told, issue_id=issue, role="sent")
    if delivered:
        await seed.insert(schema.deliveries, notification_id=told, status="sent")


async def test_what_was_alerted_already_is_not_told_again(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    source = await first_read(seed)
    looped = await baseline(seed, source, "Worker obs restart loop", "alert", hard_rule=True)
    await told_in_alert(seed, looped)
    await plan(engine, T)
    [made] = await looks(engine)
    message = Message.from_json(made.message)
    assert message.items == ()
    # Nor does it say the host looked healthy.
    assert [s.text for s in message.sections] == [
        "Nothing more that was already there needs you now.",
        "1 was sent in an alert already, and not told again here.",
    ]


async def test_an_alert_that_went_to_no_channel_told_nothing(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    source = await first_read(seed)
    looped = await baseline(seed, source, "Worker obs restart loop", "alert", hard_rule=True)
    await told_in_alert(seed, looped, delivered=False)
    await plan(engine, T)
    [made] = await looks(engine)
    [(_, items)] = Message.from_json(made.message).items
    assert [item.title for item in items] == ["Worker obs restart loop"]


async def test_a_host_not_yet_read_or_turned_off_or_told_already_gets_none(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, T)
    await seed.source("unread", first_read_ms=None, first_look_ms=None)
    await seed.source("off", first_read_ms=T - MIN, first_look_ms=None, enabled=False)
    await seed.source("told", first_read_ms=T - MIN, first_look_ms=T - MIN)
    assert (await plan(engine, T)).messages == 0


async def test_the_hourly_cap_holds_it_back_and_it_counts_against_the_hour(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, T)
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"alerts_per_hour": 1})
    await seed.insert(
        schema.notifications, kind="alert", created_ms=T - 30 * MIN, title="t", message={}
    )
    await first_read(seed)
    await seed.source("pi", first_read_ms=T - 10 * MIN, first_look_ms=None)
    assert (await plan(engine, T)).messages == 0
    assert [row.first_look_ms for row in await rows(engine, schema.sources)] == [None, None]
    # One slot frees: one host's first look takes it, and the other's waits for the next.
    assert (await plan(engine, T + 31 * MIN)).messages == 1
    assert len(await looks(engine)) == 1


async def test_it_waits_for_a_channel_that_takes_alerts(engine: AsyncEngine, phone: int) -> None:
    seed = Seed(engine, T)
    await first_read(seed)
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.channels).where(schema.channels.c.id == phone).values(enabled=False)
        )
    assert (await plan(engine, T)).messages == 0
    [row] = await rows(engine, schema.sources)
    assert row.first_look_ms is None
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.channels).where(schema.channels.c.id == phone).values(enabled=True)
        )
    assert (await plan(engine, T + MIN)).messages == 1
