"""Planning alerts at the end of a pass: one message per stream, the cool-down, the hourly cap and
its roll-up, and the owner's changes between a verdict and its message."""

from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.notify import FakeSmtp, FakeWebhook
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.notify.alerts import AlertTally, plan_alerts
from panoptes.notify.courier import deliver_due
from panoptes.notify.message import Message
from panoptes.notify.send import SendResult
from panoptes.store import actions
from panoptes.store.model import set_model_settings
from panoptes.store.notify import (
    Assignment,
    add_channel,
    claim_due,
    record_attempt,
    set_notification_settings,
)
from panoptes.store.triage import Verdict, write_verdict
from panoptes.triage.severity import Severity
from seed import MIN, Seed

T = 1_800_000_000_000
H = 60 * MIN
BASE = "https://panoptes.example.org"
ALERTS = Assignment(True, False, False)


def verdict(summary: str = "The worker keeps restarting.") -> Verdict:
    return Verdict(
        severity=Severity.ALERT,
        model_severity=Severity.ALERT,
        summary=summary,
        cause="The queue host refused the connection.",
        next_step="Check that the queue container is running.",
        by="model",
        note=None,
        model="example-model",
        base=Severity.ALERT,
    )


class Place:
    def __init__(self, seed: Seed) -> None:
        self.seed = seed
        self.source = 0

    async def start(self) -> Place:
        self.source = await self.seed.source("nas")
        return self

    async def stream(self, name: str) -> int:
        return await self.seed.stream(self.source, name)

    async def alerting(
        self, stream_id: int | None, title: str, at_ms: int = T, **verdict_args: Any
    ) -> int:
        """A log issue whose verdict, written at `at_ms`, alerts."""
        issue_id = await self.seed.issue(self.source, stream_id, title, status="new")
        return await self.alert(issue_id, at_ms, **verdict_args)

    async def observed(self, stream_id: int, key: str) -> int:
        """A hard-rule observation whose verdict alerts."""
        issue_id = await self.seed.observation(
            self.source, stream_id, key, status="new", hard_rule=True
        )
        return await self.alert(issue_id, T)

    async def alert(self, issue_id: int, at_ms: int, **verdict_args: Any) -> int:
        async with self.seed.engine.begin() as conn:
            written = await write_verdict(
                conn,
                issue_id,
                "new",
                verdict(**verdict_args),
                reason="new",
                baseline=False,
                now_ms=at_ms,
            )
        assert written is not None and written.alert
        return issue_id


@pytest.fixture
async def place(engine: AsyncEngine) -> Place:
    return await Place(Seed(engine, T)).start()


async def plan(engine: AsyncEngine, now_ms: int = T) -> AlertTally:
    tally = await plan_alerts(engine, now_ms)
    assert tally.errors == ()
    return tally


async def rows(engine: AsyncEngine, table: sa.Table, *where: Any) -> list[Any]:
    async with engine.connect() as conn:
        return list(await conn.execute(sa.select(table).where(*where)))


async def alerts(engine: AsyncEngine) -> list[Any]:
    n = schema.notifications.c
    async with engine.connect() as conn:
        result = await conn.execute(
            sa.select(schema.notifications).where(n.kind == "alert").order_by(n.id)
        )
        return list(result)


async def covered(engine: AsyncEngine, notification_id: int) -> dict[int, str]:
    ni = schema.notification_issues.c
    found = await rows(engine, schema.notification_issues, ni.notification_id == notification_id)
    return {r.issue_id: r.role for r in found}


async def settings(engine: AsyncEngine, **changes: Any) -> None:
    async with engine.begin() as conn:
        await set_notification_settings(conn, changes)


async def channel(engine: AsyncEngine, box: SecretBox, url: str, name: str = "Phone") -> int:
    async with engine.begin() as conn:
        added = await add_channel(
            conn, box, name=name, kind="apprise", assignment=ALERTS, url=url, now_ms=T
        )
    return added.id


async def test_one_message_per_stream(engine: AsyncEngine, place: Place) -> None:
    worker = await place.stream("worker")
    ids = {
        await place.observed(worker, "restart_loop"),
        await place.observed(worker, "exited"),
        await place.alerting(worker, "ERROR queue refused the connection"),
        await place.alerting(worker, "ERROR job lost"),
    }
    tally = await plan(engine)
    assert (tally.messages, tally.cool_down, tally.held, tally.dropped) == (1, 0, 0, 0)
    [message] = await alerts(engine)
    assert (message.source_id, message.stream_id) == (place.source, worker)
    assert await covered(engine, message.id) == dict.fromkeys(ids, "sent")
    assert message.title == "4 problems on worker"
    assert await rows(engine, schema.alert_queue) == []


async def test_two_streams_two_messages(engine: AsyncEngine, place: Place) -> None:
    web, db = await place.stream("web"), await place.stream("db")
    a = await place.alerting(web, "ERROR web cannot reach db")
    b = await place.alerting(db, "ERROR db journal full")
    assert (await plan(engine)).messages == 2
    found = await alerts(engine)
    assert [m.stream_id for m in found] == [web, db]
    assert [await covered(engine, m.id) for m in found] == [{a: "sent"}, {b: "sent"}]
    assert found[0].title == "web: The worker keeps restarting."


async def test_an_issue_of_the_source_itself_is_its_own_place(
    engine: AsyncEngine, place: Place
) -> None:
    await place.alerting(None, "source unreachable")
    assert (await plan(engine)).messages == 1
    [message] = await alerts(engine)
    assert (message.source_id, message.stream_id) == (place.source, None)
    assert message.title == "docker · nas: The worker keeps restarting."


async def test_cool_down_attaches_without_notifying(
    engine: AsyncEngine, box: SecretBox, place: Place, fake_webhook: FakeWebhook
) -> None:
    await channel(engine, box, fake_webhook.url())
    worker = await place.stream("worker")
    a = await place.alerting(worker, "ERROR first")
    await plan(engine)
    b = await place.alerting(worker, "ERROR second", at_ms=T + 10 * MIN)
    tally = await plan(engine, T + 10 * MIN)
    assert (tally.messages, tally.cool_down) == (0, 1)
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {a: "sent", b: "cool_down"}
    assert len(await rows(engine, schema.deliveries)) == 1
    assert await rows(engine, schema.alert_queue) == []


async def test_after_cool_down_a_new_message(engine: AsyncEngine, place: Place) -> None:
    worker = await place.stream("worker")
    await place.alerting(worker, "ERROR first")
    await plan(engine)
    b = await place.alerting(worker, "ERROR second", at_ms=T + 31 * MIN)
    tally = await plan(engine, T + 31 * MIN)
    assert (tally.messages, tally.cool_down) == (1, 0)
    assert await covered(engine, (await alerts(engine))[1].id) == {b: "sent"}


async def test_cool_down_follows_the_setting(engine: AsyncEngine, place: Place) -> None:
    await settings(engine, cool_down_minutes=0)
    worker = await place.stream("worker")
    await place.alerting(worker, "ERROR first")
    await plan(engine)
    await place.alerting(worker, "ERROR second", at_ms=T + MIN)
    assert (await plan(engine, T + MIN)).messages == 1


async def test_hourly_cap_rolls_up(engine: AsyncEngine, place: Place) -> None:
    streams = [await place.stream(f"app{n}") for n in range(6)]
    issues = [await place.alerting(s, f"ERROR app{n} failed") for n, s in enumerate(streams)]
    tally = await plan(engine)
    assert (tally.messages, tally.held) == (4, 2)
    assert [m.stream_id for m in await alerts(engine)] == streams[:4]
    queue = await rows(engine, schema.alert_queue)
    assert {(r.issue_id, r.held_since_ms) for r in queue} == {(i, T) for i in issues[4:]}

    # Still no room half an hour later: they stay held, from when they were first held.
    tally = await plan(engine, T + 30 * MIN)
    assert (tally.messages, tally.held) == (0, 2)
    assert {r.held_since_ms for r in await rows(engine, schema.alert_queue)} == {T}

    tally = await plan(engine, T + 61 * MIN)
    assert (tally.messages, tally.held) == (1, 0)
    found = await alerts(engine)
    rollup = found[-1]
    assert rollup.title == "2 more problems in the last hour"
    assert (rollup.source_id, rollup.stream_id) == (None, None)
    assert await covered(engine, rollup.id) == dict.fromkeys(issues[4:], "sent")
    assert await rows(engine, schema.alert_queue) == []
    times = [m.created_ms for m in found]
    assert all(sum(1 for t in times if start <= t < start + H) <= 4 for start in times)


async def test_held_streams_go_out_before_new_ones(engine: AsyncEngine, place: Place) -> None:
    await settings(engine, alerts_per_hour=1)
    a, b, c = [await place.stream(name) for name in ("a", "b", "c")]
    await place.alerting(a, "ERROR a")
    held = await place.alerting(b, "ERROR b")
    assert (await plan(engine)).held == 1
    fresh = await place.alerting(c, "ERROR c", at_ms=T + 61 * MIN)
    tally = await plan(engine, T + 61 * MIN)
    assert (tally.messages, tally.held) == (1, 1)
    rollup = (await alerts(engine))[-1]
    assert await covered(engine, rollup.id) == {held: "sent"}
    [waiting] = await rows(engine, schema.alert_queue)
    assert (waiting.issue_id, waiting.held_since_ms) == (fresh, T + 61 * MIN)


async def test_a_held_stream_in_a_cool_down_is_attached(engine: AsyncEngine, place: Place) -> None:
    await settings(engine, alerts_per_hour=1)
    a = await place.stream("a")
    await place.alerting(a, "ERROR first")
    await plan(engine)
    late = await place.alerting(a, "ERROR second", at_ms=T + 40 * MIN)
    b = await place.stream("b")
    await place.alerting(b, "ERROR other", at_ms=T + 40 * MIN)
    # The cool-down of `a` ran out, and the hour has no room: both are held.
    assert (await plan(engine, T + 40 * MIN)).held == 2
    # A roll-up covers both, and starts a cool-down for each.
    assert (await plan(engine, T + 61 * MIN)).messages == 1
    again = await place.alerting(a, "ERROR third", at_ms=T + 70 * MIN)
    tally = await plan(engine, T + 70 * MIN)
    assert (tally.messages, tally.cool_down) == (0, 1)
    rollup = (await alerts(engine))[-1]
    assert (await covered(engine, rollup.id))[again] == "cool_down"
    assert (await covered(engine, rollup.id))[late] == "sent"


async def test_muted_after_verdict_not_alerted(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    async with engine.begin() as conn:
        assert await actions.set_mute(conn, issue, T + H, now_ms=T)
    tally = await plan(engine)
    assert (tally.messages, tally.dropped) == (0, 1)
    assert await alerts(engine) == [] and await rows(engine, schema.alert_queue) == []


async def test_pinned_ignore_after_verdict_not_alerted(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    async with engine.begin() as conn:
        assert await actions.set_pin(conn, issue, "ignore", T)
    tally = await plan(engine)
    assert (tally.messages, tally.dropped) == (0, 1)
    assert await alerts(engine) == []


async def test_stream_pinned_ignore_after_verdict_not_alerted(
    engine: AsyncEngine, place: Place
) -> None:
    worker = await place.stream("worker")
    await place.alerting(worker, "ERROR first")
    async with engine.begin() as conn:
        assert await actions.set_stream_pin(conn, worker, "ignore")
    assert (await plan(engine)).dropped == 1


async def test_resolved_before_planning_not_alerted(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    async with engine.begin() as conn:
        assert await actions.resolve(conn, issue, T)
    tally = await plan(engine)
    assert (tally.messages, tally.dropped) == (0, 1)
    assert await alerts(engine) == []


async def test_a_waiting_issue_keeps_its_time_in_the_queue(
    engine: AsyncEngine, place: Place
) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.issues).where(schema.issues.c.id == issue).values(status="worse")
        )
        await write_verdict(
            conn, issue, "worse", verdict(), reason="worse", baseline=False, now_ms=T + MIN
        )
    [queued] = await rows(engine, schema.alert_queue)
    assert queued.queued_ms == T


async def test_alert_carries_summary_cause_step_and_link(engine: AsyncEngine, place: Place) -> None:
    await settings(engine, base_url=BASE + "/")
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    await plan(engine)
    [row] = await alerts(engine)
    message = Message.from_json(row.message)
    assert tuple(s.label for s in message.sections if s.label) == (
        "Summary",
        "Likely cause",
        "Next step",
    )
    assert message.sections[0].text == "The worker keeps restarting."
    assert message.link == f"https://panoptes.example.org/issues/{issue}"


async def test_no_link_without_base_url(engine: AsyncEngine, place: Place) -> None:
    await place.alerting(await place.stream("worker"), "ERROR first")
    await plan(engine)
    [row] = await alerts(engine)
    assert Message.from_json(row.message).link is None


async def test_without_an_alert_channel_the_message_is_kept_with_no_delivery(
    engine: AsyncEngine, box: SecretBox, place: Place, fake_webhook: FakeWebhook
) -> None:
    async with engine.begin() as conn:
        await add_channel(
            conn,
            box,
            name="Digest only",
            kind="apprise",
            assignment=Assignment(False, True, False),
            url=fake_webhook.url(),
            now_ms=T,
        )
    await place.alerting(await place.stream("worker"), "ERROR first")
    assert (await plan(engine)).messages == 1
    assert await rows(engine, schema.deliveries) == []


async def test_alert_text_escaped_in_email(
    engine: AsyncEngine, box: SecretBox, place: Place, fake_smtp: FakeSmtp
) -> None:
    await channel(engine, box, fake_smtp.url())
    await place.alerting(
        await place.stream("worker"), "ERROR first", summary="<script>alert(1)</script> @here"
    )
    await plan(engine)
    await deliver_due(engine, box, T, clock=lambda: T)
    [mail] = fake_smtp.messages
    html_part = mail.get_body(("html",))
    assert html_part is not None
    content = html_part.get_content()
    assert "<script>" not in content and "&lt;script&gt;" in content
    assert "@\u200bhere" in content


async def alert_sent_events(engine: AsyncEngine) -> list[Any]:
    e = schema.issue_events.c
    return await rows(engine, schema.issue_events, e.type == "alert_sent")


async def test_alert_sent_event_once(
    engine: AsyncEngine, box: SecretBox, place: Place, fake_webhook: FakeWebhook
) -> None:
    await channel(engine, box, fake_webhook.url(), "Phone")
    await channel(engine, box, fake_webhook.url(scheme="form"), "Hook")
    worker = await place.stream("worker")
    a = await place.alerting(worker, "ERROR first")
    b = await place.alerting(worker, "ERROR second")
    await plan(engine)
    assert await deliver_due(engine, box, T, clock=lambda: T + 5) == 2
    assert len(fake_webhook.posts) == 2
    found = await alert_sent_events(engine)
    [message] = await alerts(engine)
    assert sorted((r.issue_id, r.at_ms, dict(r.detail)) for r in found) == [
        (a, T + 5, {"notification_id": message.id}),
        (b, T + 5, {"notification_id": message.id}),
    ]


async def test_alert_sent_only_for_issues_it_notified(
    engine: AsyncEngine, box: SecretBox, place: Place, fake_webhook: FakeWebhook
) -> None:
    worker = await place.stream("worker")
    a = await place.alerting(worker, "ERROR first")
    await plan(engine)
    await place.alerting(worker, "ERROR second", at_ms=T + MIN)
    await plan(engine, T + MIN)
    # The channel comes after the message; its delivery is made by hand.
    channel_id = await channel(engine, box, fake_webhook.url())
    [message] = await alerts(engine)
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.deliveries).values(
                notification_id=message.id,
                channel_id=channel_id,
                status="pending",
                attempts=0,
                next_attempt_ms=T,
            )
        )
    await deliver_due(engine, box, T + MIN, clock=lambda: T + MIN)
    assert [r.issue_id for r in await alert_sent_events(engine)] == [a]


async def test_no_alert_sent_for_a_dry_run(
    engine: AsyncEngine, box: SecretBox, place: Place, fake_webhook: FakeWebhook
) -> None:
    await channel(engine, box, fake_webhook.url())
    async with engine.begin() as conn:
        await set_model_settings(conn, {"dry_run": True}, box=box)
    await place.alerting(await place.stream("worker"), "ERROR first")
    assert (await plan(engine)).messages == 1
    await deliver_due(engine, box, T, clock=lambda: T)
    assert fake_webhook.posts == []
    assert [d.status for d in await rows(engine, schema.deliveries)] == ["logged"]
    assert await alert_sent_events(engine) == []


async def test_no_alert_sent_when_the_claim_was_lost(
    engine: AsyncEngine, box: SecretBox, place: Place, fake_webhook: FakeWebhook
) -> None:
    await channel(engine, box, fake_webhook.url())
    await place.alerting(await place.stream("worker"), "ERROR first")
    await plan(engine)
    async with engine.begin() as conn:
        [claimed] = await claim_due(conn, T, 1)
        settled = await record_attempt(
            conn,
            claimed.delivery_id,
            T,
            SendResult(True, None),
            claimed_until_ms=claimed.claimed_until_ms + 1,
        )
    assert settled.status == "lost"
    assert await alert_sent_events(engine) == []


async def test_errors_are_sentences(
    engine: AsyncEngine, place: Place, break_database: Callable[[], None]
) -> None:
    await place.alerting(await place.stream("worker"), "ERROR first")
    # Closed first, so that no connection of the pool being replaced is left open.
    await engine.dispose()
    break_database()
    tally = await plan_alerts(engine, T)
    [sentence] = tally.errors
    assert sentence.startswith("Alerts could not be planned.")
    assert tally.messages == 0


async def test_a_newcomer_to_a_held_place_is_held_too(engine: AsyncEngine, place: Place) -> None:
    await settings(engine, alerts_per_hour=1)
    a, b = await place.stream("a"), await place.stream("b")
    await place.alerting(a, "ERROR a")
    first = await place.alerting(b, "ERROR b")
    assert (await plan(engine)).held == 1
    later = await place.alerting(b, "ERROR b again", at_ms=T + 10 * MIN)
    assert (await plan(engine, T + 10 * MIN)).held == 1
    queue = {r.issue_id: r.held_since_ms for r in await rows(engine, schema.alert_queue)}
    assert queue == {first: T, later: T + 10 * MIN}
    # With its first issue muted, the place is still held, and goes out in a roll-up.
    async with engine.begin() as conn:
        assert await actions.set_mute(conn, first, T + 2 * H, now_ms=T)
    tally = await plan(engine, T + 61 * MIN)
    assert (tally.messages, tally.dropped, tally.held) == (1, 1, 0)
    rollup = (await alerts(engine))[-1]
    assert rollup.title == "1 more problem in the last hour"
    assert await covered(engine, rollup.id) == {later: "sent"}
