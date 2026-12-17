"""The timed watches: again every N hours while a problem goes on, the digest then an alert once
it has been open N hours, and an alert only once it has lasted N minutes. Each is queued by the
sweep the alert planner runs first, and planned, held and capped as any alert is."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.notify.alerts import plan_alerts
from panoptes.notify.message import Message
from panoptes.store import actions, quiet_hours
from panoptes.store.notify import set_notification_settings
from seed import MIN, H, Seed

T = 1_800_000_000_000


class Hub:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.seed = Seed(engine, T)

    async def start(self) -> Hub:
        self.source = await self.seed.source("db-1")
        self.stream = await self.seed.stream(self.source, "backup")
        async with self.engine.begin() as conn:
            # One alert an hour would hold the repeats back; the cool-down would fold them.
            await set_notification_settings(conn, {"alerts_per_hour": 20, "cool_down_minutes": 0})
        return self

    async def issue(
        self, severity: str = "digest", title: str = "Skipped files", **values: Any
    ) -> int:
        row: dict[str, Any] = {
            "status": "open",
            "severity": severity,
            "verdict": {"base": severity, "summary": "Backup skipped files."},
            "episode_started_ms": T,
            "first_seen_ms": T,
            "last_seen_ms": T,
        }
        return await self.seed.issue(self.source, self.stream, title, **(row | values))

    async def watch(self, cadence: str, every: int, **values: Any) -> int:
        row: dict[str, Any] = {
            "scope": "stream",
            "source_id": self.source,
            "stream_id": self.stream,
            "title": "backup",
            "loud": "alert",
            "cadence": cadence,
            "every_minutes": every,
            "origin": "owner",
            "created_ms": T,
            "changed_ms": T,
        }
        return await self.seed.insert(schema.watches, **(row | values))

    async def seen(self, issue: int, at_ms: int) -> None:
        await self.seed.update(schema.issues, issue, last_seen_ms=at_ms)

    async def sent(self, issue: int, at_ms: int) -> None:
        """An alert about the issue, sent at `at_ms`."""
        notification = await self.seed.notification("alert", at_ms)
        await self.seed.put(
            schema.notification_issues, notification_id=notification, issue_id=issue, role="sent"
        )

    async def plan(self, now_ms: int) -> list[Message]:
        """The alert messages made at `now_ms`."""
        n = schema.notifications.c
        async with self.engine.connect() as conn:
            before = await conn.scalar(sa.select(sa.func.max(n.id))) or 0
        tally = await plan_alerts(self.engine, now_ms)
        assert tally.errors == ()
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                sa.select(n.message).where(n.kind == "alert", n.id > before).order_by(n.id)
            )
            return [Message.from_json(message) for (message,) in rows]


@pytest.fixture
async def hub(engine: AsyncEngine) -> Hub:
    return await Hub(engine).start()


def why(message: Message) -> str | None:
    return {s.label: s.text for s in message.sections}.get("Why again")


async def test_again_repeats_while_the_problem_goes_on(hub: Hub) -> None:
    issue = await hub.issue("alert")
    await hub.watch("again", 360)
    await hub.sent(issue, T)
    await hub.seen(issue, T + 5 * H)
    assert await hub.plan(T + 6 * H - MIN) == []
    [message] = await hub.plan(T + 6 * H)
    assert why(message) == "Still going after 6 hours. This is alert 2 about it."
    # Not seen since that alert: it has stopped, so nothing more.
    assert await hub.plan(T + 13 * H) == []
    await hub.seen(issue, T + 13 * H)
    [message] = await hub.plan(T + 13 * H)
    assert why(message) == "Still going after 13 hours. This is alert 3 about it."


async def test_again_needs_an_alert_first_and_an_alert_verdict(hub: Hub) -> None:
    await hub.issue("alert", last_seen_ms=T + 7 * H)
    digest = await hub.issue("digest", "Other")
    await hub.sent(digest, T)
    await hub.seen(digest, T + 7 * H)
    await hub.watch("again", 360)
    assert await hub.plan(T + 7 * H) == []


@pytest.mark.parametrize(
    "stop",
    ["resolved", "muted", "removed", "quieter", "baseline"],
)
async def test_nothing_repeats_once_it_is_let_go(hub: Hub, stop: str) -> None:
    issue = await hub.issue("alert", last_seen_ms=T + 7 * H)
    watch = await hub.watch("again", 360)
    await hub.sent(issue, T)
    if stop == "resolved":
        await hub.seed.update(schema.issues, issue, status="resolved", resolved_ms=T + H)
    elif stop == "muted":
        async with hub.engine.begin() as conn:
            assert await actions.set_mute(conn, issue, T + 24 * H, now_ms=T)
    elif stop == "removed":
        async with hub.engine.begin() as conn:
            await conn.execute(sa.delete(schema.watches).where(schema.watches.c.id == watch))
    elif stop == "quieter":
        await hub.seed.update(schema.watches, watch, loud="digest")
    else:
        await hub.seed.update(schema.issues, issue, baseline=True)
    assert await hub.plan(T + 7 * H) == []


async def test_a_watch_removed_after_the_sweep_lets_go_of_what_it_queued(hub: Hub) -> None:
    issue = await hub.issue("digest")
    watch = await hub.watch("escalate", 120)
    async with hub.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.alert_queue).values(issue_id=issue, queued_ms=T, why="escalate")
        )
        await conn.execute(sa.delete(schema.watches).where(schema.watches.c.id == watch))
    assert await hub.plan(T + 3 * H) == []
    async with hub.engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(schema.alert_queue)) == 0


async def test_escalate_alerts_a_digest_issue_once_an_episode(hub: Hub) -> None:
    issue = await hub.issue("digest")
    await hub.watch("escalate", 120)
    assert await hub.plan(T + 2 * H - MIN) == []
    [message] = await hub.plan(T + 2 * H)
    assert why(message) == "Not resolved after 2 hours, so it is now an alert."
    assert await hub.plan(T + 5 * H) == []
    # It comes back: a new episode, which may escalate again.
    await hub.seed.update(schema.issues, issue, episode_started_ms=T + 10 * H)
    assert await hub.plan(T + 11 * H) == []
    assert len(await hub.plan(T + 12 * H)) == 1


async def test_lasts_waits_for_a_problem_seen_that_long(hub: Hub) -> None:
    issue = await hub.issue("digest")
    await hub.watch("lasts", 30)
    # Open for an hour, but seen for only ten minutes of it: it stopped.
    await hub.seen(issue, T + 10 * MIN)
    assert await hub.plan(T + H) == []
    await hub.seen(issue, T + 30 * MIN)
    [message] = await hub.plan(T + H)
    assert why(message) == "It has gone on for 30 minutes."
    await hub.seen(issue, T + 2 * H)
    assert await hub.plan(T + 2 * H) == []


async def test_quiet_hours_hold_a_timed_alert_unless_the_watch_goes_through(hub: Hub) -> None:
    held = await hub.issue("digest")
    async with hub.engine.begin() as conn:
        hours = await quiet_hours.add(
            conn,
            source_id=hub.source,
            weekdays=quiet_hours.ALL_DAYS,
            start_minute=0,
            minutes=60,
            now_ms=T,
            origin="owner",
        )
    await hub.seed.update(schema.issues, held, quiet_hours_id=hours, quiet_until_ms=T + 9 * H)
    watch = await hub.watch("escalate", 120)
    assert await hub.plan(T + 3 * H) == []
    await hub.seed.update(schema.watches, watch, through_quiet=True)
    assert len(await hub.plan(T + 3 * H)) == 1


async def test_the_hourly_cap_holds_timed_alerts(hub: Hub) -> None:
    async with hub.engine.begin() as conn:
        await set_notification_settings(conn, {"alerts_per_hour": 1})
    await hub.issue("digest")
    await hub.watch("escalate", 120)
    other = await hub.seed.stream(hub.source, "db")
    await hub.seed.issue(
        hub.source,
        other,
        "Slow query",
        status="open",
        severity="digest",
        verdict={"base": "digest", "summary": "Queries are slow."},
        episode_started_ms=T,
        last_seen_ms=T,
    )
    await hub.watch("escalate", 120, stream_id=other, title="db")
    assert len(await hub.plan(T + 2 * H)) == 1
    async with hub.engine.connect() as conn:
        waiting = await conn.scalar(sa.select(sa.func.count()).select_from(schema.alert_queue))
    assert waiting == 1
