"""Planning alerts at the end of a pass: one message per stream, the cool-down, the hourly cap and
its roll-up, and the owner's changes between a verdict and its message."""

from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfoNotFoundError

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.notify import FakeSmtp, FakeWebhook
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.notify.alerts import AlertIssue, AlertTally, alert_message, plan_alerts
from panoptes.notify.courier import deliver_due
from panoptes.notify.message import Message, render
from panoptes.notify.send import SendResult
from panoptes.pipeline.maintenance import GRACE_MS
from panoptes.store import actions, quiet_hours
from panoptes.store.model import set_model_settings
from panoptes.store.notify import (
    Assignment,
    add_channel,
    claim_due,
    create_notification,
    record_attempt,
    set_notification_settings,
)
from panoptes.store.triage import Verdict, write_verdict
from panoptes.store.views import source_label
from panoptes.triage.severity import Severity
from seed import MIN, Seed

T = 1_800_000_000_000
H = 60 * MIN
BASE = "https://panoptes.example.org"
ALERTS = Assignment(True, False, False)


VERDICT_TEXTS = (
    "The worker keeps restarting.",
    "The queue host refused the connection.",
    "Check that the queue container is running.",
)


def verdict(summary: str = "The worker keeps restarting.", topic: str | None = None) -> Verdict:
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
        topic=topic,
    )


class Place:
    def __init__(self, seed: Seed, name: str = "nas") -> None:
        self.seed = seed
        self.name = name
        self.source = 0

    async def start(self) -> Place:
        self.source = await self.seed.source(self.name)
        return self

    async def stream(self, name: str) -> int:
        return await self.seed.stream(self.source, name)

    async def alerting(
        self, stream_id: int | None, title: str, at_ms: int = T, **verdict_args: Any
    ) -> int:
        """A log issue whose verdict, written at `at_ms`, alerts."""
        issue_id = await self.seed.issue(self.source, stream_id, title, status="new")
        return await self.alert(issue_id, at_ms, **verdict_args)

    async def observed(self, stream_id: int | None, key: str, **verdict_args: Any) -> int:
        """A hard-rule observation whose verdict alerts."""
        issue_id = await self.seed.observation(
            self.source, stream_id, key, status="new", hard_rule=True
        )
        return await self.alert(issue_id, T, **verdict_args)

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
    # None has a topic, so they are one problem of their place.
    assert message.title == "worker: The worker keeps restarting. (4 issues)"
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
        assert await actions.set_stream_pin(conn, worker, "ignore", T)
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


async def test_an_observation_that_keeps_coming_back_says_how_often(
    engine: AsyncEngine, place: Place
) -> None:
    steady = await place.observed(None, "unreachable")
    flapping = await place.observed(await place.stream("lamp"), "unhealthy")
    for hours_ago in (6, 4, 2):
        await place.seed.spell(flapping, T - hours_ago * H, T - hours_ago * H + 20 * MIN)
    await place.seed.spell(flapping, T - 10 * MIN, T, open=True)
    await place.seed.spell(steady, T - 5 * H, T, open=True)
    await plan(engine)
    said = {}
    for row in await alerts(engine):
        message = Message.from_json(row.message)
        said[message.title] = {s.label: s.text for s in message.sections}
    assert said["lamp: The worker keeps restarting."]["How often"] == (
        "Became unhealthy 4 times in the last 24 hours, the longest for 20 minutes, "
        "1 hour 10 minutes in all."
    )
    assert "How often" not in said["docker · nas: The worker keeps restarting."]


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


async def hosts(engine: AsyncEngine, *names: str) -> list[Place]:
    seed = Seed(engine, T)
    return [await Place(seed, name).start() for name in names]


async def test_one_topic_on_three_hosts_is_one_alert(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    await settings(engine, base_url=BASE)
    await channel(engine, box, fake_webhook.url())
    places = await hosts(engine, "nas-a", "box-b", "box-c")
    ids = [
        await p.alerting(await p.stream("backup"), f"ERROR backup {n}", topic=topic)
        for n, (p, topic) in enumerate(
            zip(places, ("Backup failing", "backup FAILING", "Backup failing"), strict=True)
        )
    ]
    tally = await plan(engine)
    assert (tally.messages, tally.cool_down, tally.held) == (1, 0, 0)
    [message] = await alerts(engine)
    assert (message.source_id, message.stream_id) == (None, None)
    assert await covered(engine, message.id) == dict.fromkeys(ids, "sent")
    # One problem, named once, with its issues counted.
    assert message.title == "Backup failing on 3 hosts (3 issues)"
    assert [s["label"] for s in message.message["sections"]].count("Summary") == 1
    _, body = render(Message.from_json(message.message), "text")
    assert all(name in body for name in ("nas-a", "box-b", "box-c"))
    assert await rows(engine, schema.alert_queue) == []
    # Every issue it covers is told once that the alert was sent.
    assert await deliver_due(engine, box, T, clock=lambda: T + 5) == 1
    assert sorted(r.issue_id for r in await alert_sent_events(engine)) == sorted(ids)


async def test_topics_chain_places_together(engine: AsyncEngine) -> None:
    a, b, c = await hosts(engine, "nas-a", "box-b", "box-c")
    on_b = await b.stream("app")
    ids = [
        await a.alerting(await a.stream("app"), "ERROR a", topic="Disk full"),
        await b.alerting(on_b, "ERROR b1", topic="disk full"),
        await b.alerting(on_b, "ERROR b2", topic="Queue down"),
        await c.alerting(await c.stream("app"), "ERROR c", topic="Queue down"),
    ]
    other = await c.alerting(await c.stream("web"), "ERROR other", topic="Certificate expired")
    tally = await plan(engine)
    assert tally.messages == 2
    merged, alone = await alerts(engine)
    assert await covered(engine, merged.id) == dict.fromkeys(ids, "sent")
    assert merged.title == "2 problems on 3 hosts"
    assert await covered(engine, alone.id) == {other: "sent"}
    assert alone.source_id == c.source and alone.stream_id is not None


async def test_an_empty_topic_links_nothing(engine: AsyncEngine) -> None:
    a, b = await hosts(engine, "nas-a", "box-b")
    await a.alerting(await a.stream("app"), "ERROR a", topic="")
    await b.alerting(await b.stream("app"), "ERROR b", topic="")
    await a.alerting(await a.stream("web"), "ERROR c")
    assert (await plan(engine)).messages == 3


async def test_source_wide_places_never_merge_by_topic(engine: AsyncEngine) -> None:
    a, b = await hosts(engine, "nas-a", "box-b")
    first = await a.observed(None, "unreachable", topic="Host unreachable")
    second = await b.observed(None, "unreachable", topic="Host unreachable")
    assert (await plan(engine)).messages == 2
    found = await alerts(engine)
    assert [(m.source_id, m.stream_id) for m in found] == [(a.source, None), (b.source, None)]
    assert [await covered(engine, m.id) for m in found] == [{first: "sent"}, {second: "sent"}]


async def test_a_topic_in_cool_down_on_a_new_host_sends_its_own_alert(
    engine: AsyncEngine,
) -> None:
    a, b = await hosts(engine, "nas-a", "box-b")
    await a.alerting(await a.stream("backup"), "ERROR first", topic="Backup failing")
    await plan(engine)
    restic = await b.stream("restic")
    later = await b.alerting(restic, "ERROR later", at_ms=T + 10 * MIN, topic="backup failing")
    tally = await plan(engine, T + 10 * MIN)
    assert (tally.messages, tally.cool_down) == (1, 0)
    _, second = await alerts(engine)
    assert (second.source_id, second.stream_id) == (b.source, restic)
    assert await covered(engine, second.id) == {later: "sent"}
    _, body = render(Message.from_json(second.message), "text")
    assert "box-b" in body
    assert await rows(engine, schema.alert_queue) == []


async def test_a_topic_in_cool_down_on_another_stream_sends_its_own_alert(
    engine: AsyncEngine,
) -> None:
    # A topic is the model's, and log text can steer it, so a stream's topic never keeps another
    # stream from being told; only a message that already names a stream cools it.
    [a] = await hosts(engine, "nas-a")
    await a.alerting(await a.stream("backup"), "ERROR first", topic="Backup failing")
    await plan(engine)
    restic = await a.stream("restic")
    later = await a.alerting(restic, "ERROR later", at_ms=T + 10 * MIN, topic="backup failing")
    tally = await plan(engine, T + 10 * MIN)
    assert (tally.messages, tally.cool_down) == (1, 0)
    _, second = await alerts(engine)
    assert (second.source_id, second.stream_id) == (a.source, restic)
    assert await covered(engine, second.id) == {later: "sent"}
    assert await rows(engine, schema.alert_queue) == []


async def test_a_poisoned_topic_never_silences_another_streams_hard_rule(
    engine: AsyncEngine,
) -> None:
    [a] = await hosts(engine, "nas-a")
    # Stream A's log steers its issue to a generic topic, and it alerts.
    await a.alerting(await a.stream("noisy"), "ERROR bait", topic="Container restart loop")
    await plan(engine)
    db = await a.stream("db")
    crash = await a.seed.observation(a.source, db, "restart_loop", status="new", hard_rule=True)
    await a.alert(crash, T + 5 * MIN, topic="container restart loop")
    other = await a.stream("web")
    error = await a.alerting(
        other, "ERROR web down", at_ms=T + 5 * MIN, topic="Container restart loop"
    )
    tally = await plan(engine, T + 5 * MIN)
    assert (tally.messages, tally.cool_down) == (1, 0)
    _, second = await alerts(engine)
    assert set(await covered(engine, second.id)) == {crash, error}
    _, body = render(Message.from_json(second.message), "text")
    assert "db" in body and "web" in body


async def test_a_topic_never_carries_a_places_other_problems_into_a_cool_down(
    engine: AsyncEngine,
) -> None:
    [a] = await hosts(engine, "nas-a")
    await a.alerting(await a.stream("db"), "ERROR first", topic="Disk full")
    await plan(engine)
    app = await a.stream("app")
    shared = await a.alerting(app, "ERROR shared", at_ms=T + 10 * MIN, topic="disk full")
    crash = await a.seed.observation(a.source, app, "restart_loop", status="new", hard_rule=True)
    await a.alert(crash, T + 10 * MIN, topic="Worker crashing")
    tally = await plan(engine, T + 10 * MIN)
    assert (tally.messages, tally.cool_down) == (1, 0)
    first, second = await alerts(engine)
    assert crash not in await covered(engine, first.id)
    assert (second.source_id, second.stream_id) == (a.source, app)
    assert await covered(engine, second.id) == {shared: "sent", crash: "sent"}
    assert await rows(engine, schema.alert_queue) == []


async def test_a_place_without_a_topic_on_every_issue_is_not_cooled_by_topic(
    engine: AsyncEngine,
) -> None:
    [a] = await hosts(engine, "nas-a")
    await a.alerting(await a.stream("db"), "ERROR first", topic="Disk full")
    await plan(engine)
    app = await a.stream("app")
    shared = await a.alerting(app, "ERROR shared", at_ms=T + 10 * MIN, topic="disk full")
    bare = await a.alerting(app, "ERROR bare", at_ms=T + 10 * MIN, topic="")
    tally = await plan(engine, T + 10 * MIN)
    assert (tally.messages, tally.cool_down) == (1, 0)
    _, second = await alerts(engine)
    assert await covered(engine, second.id) == {shared: "sent", bare: "sent"}


async def test_a_place_cooling_on_its_own_never_carries_another_host_with_it(
    engine: AsyncEngine,
) -> None:
    a, b = await hosts(engine, "nas-a", "box-b")
    app = await a.stream("app")
    await a.alerting(app, "ERROR first", topic="Certificate expired")
    await plan(engine)
    joined = await a.alerting(app, "ERROR second", at_ms=T + 10 * MIN, topic="Disk full")
    disk = await b.stream("disk")
    own = await b.alerting(disk, "ERROR disk", at_ms=T + 10 * MIN, topic="disk full")
    tally = await plan(engine, T + 10 * MIN)
    assert (tally.messages, tally.cool_down) == (1, 1)
    first, second = await alerts(engine)
    assert (await covered(engine, first.id))[joined] == "cool_down"
    assert (second.source_id, second.stream_id) == (b.source, disk)
    assert await covered(engine, second.id) == {own: "sent"}


async def test_a_source_wide_topic_in_cool_down_attaches_nothing(engine: AsyncEngine) -> None:
    [a] = await hosts(engine, "nas-a")
    await a.observed(None, "unreachable", topic="Host unreachable")
    await plan(engine)
    await a.alerting(await a.stream("app"), "ERROR late", at_ms=T + MIN, topic="Host unreachable")
    assert (await plan(engine, T + MIN)).messages == 1


async def test_a_merged_alert_puts_a_hard_rule_first(engine: AsyncEngine) -> None:
    a, b = await hosts(engine, "nas-a", "box-b")
    await a.alerting(
        await a.stream("app"), "ERROR a", at_ms=T - MIN, topic="Disk full", summary="Writes fail."
    )
    await b.observed(
        await b.stream("db"), "oom", topic="disk full", summary="It ran out of memory."
    )
    assert (await plan(engine)).messages == 1
    [row] = await alerts(engine)
    message = Message.from_json(row.message)
    # One problem, told by its hard rule, with both of its places named.
    assert [s.text for s in message.sections if s.label == "Summary"] == ["It ran out of memory."]
    assert any(s.text.startswith("2 issues, on db on ") for s in message.sections)


async def test_a_merged_message_counts_once_against_the_hour(engine: AsyncEngine) -> None:
    await settings(engine, alerts_per_hour=1)
    a, b = await hosts(engine, "nas-a", "box-b")
    await a.alerting(await a.stream("app"), "ERROR a", topic="Disk full")
    await b.alerting(await b.stream("app"), "ERROR b", topic="Disk full")
    held = await b.alerting(await b.stream("web"), "ERROR web", topic="Other")
    tally = await plan(engine)
    assert (tally.messages, tally.held) == (1, 1)
    [waiting] = await rows(engine, schema.alert_queue)
    assert (waiting.issue_id, waiting.held_since_ms) == (held, T)


async def test_a_place_sharing_a_topic_with_a_held_one_goes_in_the_rollup(
    engine: AsyncEngine,
) -> None:
    await settings(engine, alerts_per_hour=1)
    a, b = await hosts(engine, "nas-a", "box-b")
    await a.alerting(await a.stream("first"), "ERROR first")
    held = await a.alerting(await a.stream("app"), "ERROR a", topic="Disk full")
    assert (await plan(engine)).held == 1
    joined = await b.alerting(
        await b.stream("app"), "ERROR b", at_ms=T + 61 * MIN, topic="disk full"
    )
    tally = await plan(engine, T + 61 * MIN)
    assert (tally.messages, tally.held) == (1, 0)
    rollup = (await alerts(engine))[-1]
    assert rollup.title == "1 more problem in the last hour"
    assert await covered(engine, rollup.id) == {held: "sent", joined: "sent"}


async def test_a_single_place_message_is_unchanged(engine: AsyncEngine, place: Place) -> None:
    await settings(engine, base_url=BASE)
    worker = await place.stream("worker")
    a = await place.alerting(worker, "ERROR first", topic="Queue down")
    b = await place.alerting(worker, "ERROR second", topic="queue down")
    await plan(engine)
    [row] = await alerts(engine)
    async with engine.connect() as conn:
        found = await conn.execute(
            sa.select(schema.sources.c.kind).where(schema.sources.c.id == place.source)
        )
        kind = found.scalar_one()
    expected = alert_message(
        "worker",
        source_label(kind, "nas"),
        [
            AlertIssue(i, *VERDICT_TEXTS, topic)
            for i, topic in ((a, "Queue down"), (b, "queue down"))
        ],
        BASE,
    )
    assert row.message == expected.to_json()
    assert (row.source_id, row.stream_id) == (place.source, worker)


async def open_window(
    engine: AsyncEngine, *, settled_ms: int | None = None, end_ms: int = T
) -> int:
    async with engine.begin() as conn:
        window_id: int = (
            await conn.execute(
                sa.insert(schema.maintenance_windows)
                .values(start_ms=T - H, end_ms=end_ms, limit_ms=T + H, settled_ms=settled_ms)
                .returning(schema.maintenance_windows.c.id)
            )
        ).scalar_one()
    return window_id


async def link(engine: AsyncEngine, issue: int, window: int) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.issues)
            .where(schema.issues.c.id == issue)
            .values(maintenance_id=window)
        )


async def test_linked_alert_waits_in_queue(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    await link(engine, issue, await open_window(engine))
    tally = await plan(engine)
    assert (tally.messages, tally.held, tally.dropped) == (0, 0, 0)
    [queued] = await rows(engine, schema.alert_queue)
    assert queued.issue_id == issue and queued.held_since_ms is None
    assert await alerts(engine) == []


async def test_linked_alert_does_not_hold_the_rest_of_its_place(
    engine: AsyncEngine, place: Place
) -> None:
    worker = await place.stream("worker")
    linked = await place.alerting(worker, "ERROR first")
    free = await place.alerting(worker, "ERROR second")
    await link(engine, linked, await open_window(engine))
    assert (await plan(engine)).messages == 1
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {free: "sent"}
    assert [r.issue_id for r in await rows(engine, schema.alert_queue)] == [linked]


async def test_linked_muted_alert_is_dropped(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    await link(engine, issue, await open_window(engine))
    async with engine.begin() as conn:
        assert await actions.set_mute(conn, issue, T + H, now_ms=T)
    tally = await plan(engine)
    assert (tally.messages, tally.dropped) == (0, 1)
    assert await rows(engine, schema.alert_queue) == []


async def test_a_settled_window_holds_nothing(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    await link(engine, issue, await open_window(engine, settled_ms=T))
    assert (await plan(engine)).messages == 1


async def test_hard_rule_alerts_during_window(engine: AsyncEngine, place: Place) -> None:
    window = await open_window(engine)
    worker = await place.stream("worker")
    linked = await place.alerting(worker, "ERROR sibling")
    await link(engine, linked, window)
    hard = await place.observed(worker, "restart_loop")
    assert (await plan(engine)).messages == 1
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {hard: "sent"}
    assert [r.issue_id for r in await rows(engine, schema.alert_queue)] == [linked]


async def test_a_window_nothing_settled_stops_holding_after_its_limit_and_grace(
    engine: AsyncEngine, place: Place
) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    # Ending at its limit, so that it is not settled before the limit and the grace have passed.
    await link(engine, issue, await open_window(engine, end_ms=T + H))
    # The window's limit is T + H.
    assert (await plan(engine, T + H + GRACE_MS - 1)).messages == 0
    assert (await plan(engine, T + H + GRACE_MS)).messages == 1
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {issue: "sent"}


async def maintenance_alert(engine: AsyncEngine, issue: int) -> bool:
    [row] = await rows(engine, schema.issues, schema.issues.c.id == issue)
    return bool(row.maintenance_alert)


async def test_queued_linked_issue_marks_maintenance_alert(
    engine: AsyncEngine, place: Place
) -> None:
    window = await open_window(engine)
    worker = await place.stream("worker")
    linked = await place.seed.issue(place.source, worker, "ERROR linked", status="new")
    await link(engine, linked, window)
    await place.alert(linked, T)
    free = await place.alerting(worker, "ERROR free")
    assert await maintenance_alert(engine, linked)
    assert not await maintenance_alert(engine, free)


async def test_a_linked_issue_of_a_settled_window_is_not_marked(
    engine: AsyncEngine, place: Place
) -> None:
    window = await open_window(engine, settled_ms=T)
    linked = await place.seed.issue(
        place.source, await place.stream("worker"), "ERROR linked", status="new"
    )
    await link(engine, linked, window)
    await place.alert(linked, T)
    assert not await maintenance_alert(engine, linked)


# --- quiet hours ---------------------------------------------------------------------------------


async def hush(engine: AsyncEngine, place: Place, issue: int, until_ms: int) -> None:
    """Link the issue to quiet hours on its source that end at `until_ms`."""
    async with engine.begin() as conn:
        hours = await quiet_hours.add(
            conn,
            source_id=place.source,
            weekdays=quiet_hours.ALL_DAYS,
            start_minute=0,
            minutes=60,
            now_ms=T,
            origin="suggestion",
        )
        await conn.execute(
            sa.update(schema.issues)
            .where(schema.issues.c.id == issue)
            .values(quiet_hours_id=hours, quiet_until_ms=until_ms)
        )


async def test_an_alert_waits_until_its_quiet_hours_end(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    await hush(engine, place, issue, T + H)
    tally = await plan(engine, T + H - 1)
    assert (tally.messages, tally.held, tally.dropped) == (0, 0, 0)
    [queued] = await rows(engine, schema.alert_queue)
    assert queued.issue_id == issue and queued.held_since_ms is None
    assert (await plan(engine, T + H)).messages == 1
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {issue: "sent"}


async def test_quiet_hours_are_judged_by_the_time_given_for_them(
    engine: AsyncEngine, place: Place
) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    await hush(engine, place, issue, T + H)
    tally = await plan_alerts(engine, T + H + 30_000, quiet_ms=T + H - 10_000)
    assert (tally.messages, tally.errors) == (0, ())
    assert [r.issue_id for r in await rows(engine, schema.alert_queue)] == [issue]


async def test_quiet_hours_hold_nothing_else_of_the_place(
    engine: AsyncEngine, place: Place
) -> None:
    worker = await place.stream("worker")
    hushed = await place.alerting(worker, "ERROR first")
    free = await place.alerting(worker, "ERROR second")
    await hush(engine, place, hushed, T + H)
    assert (await plan(engine)).messages == 1
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {free: "sent"}
    assert [r.issue_id for r in await rows(engine, schema.alert_queue)] == [hushed]


async def test_a_muted_alert_in_quiet_hours_is_dropped(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    await hush(engine, place, issue, T + H)
    async with engine.begin() as conn:
        assert await actions.set_mute(conn, issue, T + 2 * H, now_ms=T)
    tally = await plan(engine)
    assert (tally.messages, tally.dropped) == (0, 1)
    assert await rows(engine, schema.alert_queue) == []


async def watch_through(
    engine: AsyncEngine, place: Place, stream: int, *, loud: str = "alert", through: bool = True
) -> None:
    """A watch on the stream that goes through quiet hours, or not."""
    await place.seed.insert(
        schema.watches,
        scope="stream",
        source_id=place.source,
        stream_id=stream,
        title="worker",
        loud=loud,
        cadence="once",
        through_quiet=through,
        origin="owner",
        created_ms=T,
        changed_ms=T,
    )


async def test_a_watch_that_goes_through_quiet_hours_is_not_held(
    engine: AsyncEngine, place: Place
) -> None:
    worker = await place.stream("worker")
    issue = await place.alerting(worker, "ERROR first")
    await hush(engine, place, issue, T + H)
    await watch_through(engine, place, worker)
    assert (await plan(engine)).messages == 1
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {issue: "sent"}
    assert await quiet_columns(engine, issue) == (None, None)


@pytest.mark.parametrize(("loud", "through"), [("alert", False), ("digest", True)])
async def test_only_a_watch_that_alerts_and_goes_through_lets_an_alert_out(
    engine: AsyncEngine, place: Place, loud: str, through: bool
) -> None:
    worker = await place.stream("worker")
    issue = await place.alerting(worker, "ERROR first")
    await hush(engine, place, issue, T + H)
    await watch_through(engine, place, worker, loud=loud, through=through)
    assert (await plan(engine)).messages == 0
    assert [r.issue_id for r in await rows(engine, schema.alert_queue)] == [issue]


async def test_a_watch_through_quiet_hours_still_drops_a_mute(
    engine: AsyncEngine, place: Place
) -> None:
    worker = await place.stream("worker")
    issue = await place.alerting(worker, "ERROR first")
    await hush(engine, place, issue, T + H)
    await watch_through(engine, place, worker)
    async with engine.begin() as conn:
        assert await actions.set_mute(conn, issue, T + 2 * H, now_ms=T)
    tally = await plan(engine)
    assert (tally.messages, tally.dropped) == (0, 1)


async def quiet_columns(engine: AsyncEngine, issue: int) -> tuple[int | None, int | None]:
    [row] = await rows(engine, schema.issues, schema.issues.c.id == issue)
    return row.quiet_hours_id, row.quiet_until_ms


async def test_letting_an_alert_out_ends_its_quiet_hours(engine: AsyncEngine, place: Place) -> None:
    issue = await place.alerting(await place.stream("worker"), "ERROR first")
    await hush(engine, place, issue, T + H)
    assert (await plan(engine, T + H)).messages == 1
    assert await quiet_columns(engine, issue) == (None, None)


async def test_an_alert_let_out_into_a_cool_down_ends_its_quiet_hours(
    engine: AsyncEngine, place: Place
) -> None:
    worker = await place.stream("worker")
    first = await place.alerting(worker, "ERROR first")
    hushed = await place.alerting(worker, "ERROR second")
    await hush(engine, place, hushed, T + 10 * MIN)
    assert (await plan(engine)).messages == 1
    assert await quiet_columns(engine, hushed) != (None, None)
    tally = await plan(engine, T + 10 * MIN)
    assert (tally.messages, tally.cool_down) == (0, 1)
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {first: "sent", hushed: "cool_down"}
    assert await quiet_columns(engine, hushed) == (None, None)


# --- settling a window ---------------------------------------------------------------------------

SETTLE = T + GRACE_MS


async def upgrade_event(engine: AsyncEngine, window: int, source_id: int) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.maintenance_events).values(
                window_id=window,
                source_id=source_id,
                kind="docker_upgraded",
                at_ms=T - 30 * MIN,
                detected_ms=T - 30 * MIN,
                detail={"from": "1.0.0", "to": "1.1.0", "containers": "3"},
            )
        )


async def held_alert(
    engine: AsyncEngine, place: Place, window: int, stream: int, title: str
) -> int:
    """An issue linked to the window before its verdict alerts, so that the window held it."""
    issue = await place.seed.issue(place.source, stream, title, status="new")
    await link(engine, issue, window)
    await place.alert(issue, T)
    return issue


async def window_row(engine: AsyncEngine, window: int) -> Any:
    [row] = await rows(
        engine, schema.maintenance_windows, schema.maintenance_windows.c.id == window
    )
    return row


async def test_settle_sends_one_message_and_dequeues(engine: AsyncEngine, place: Place) -> None:
    await settings(engine, base_url=BASE)
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    worker = await place.stream("worker")
    a = await held_alert(engine, place, window, worker, "ERROR first")
    b = await held_alert(engine, place, window, worker, "ERROR second")
    stopped = await place.seed.issue(place.source, worker, "ERROR gone", status="resolved")
    await link(engine, stopped, window)
    assert (await plan(engine, SETTLE - 1)).messages == 0
    tally = await plan(engine, SETTLE)
    assert tally.messages == 1
    [message] = await alerts(engine)
    assert message.title == "nas: Docker upgraded, 3 issues followed"
    assert (message.source_id, message.stream_id) == (None, None)
    assert await covered(engine, message.id) == {a: "sent", b: "sent"}
    assert await rows(engine, schema.alert_queue) == []
    _, body = render(Message.from_json(message.message), "text")
    assert "3 issues began on 1 host while it lasted; 1 has stopped" in body
    assert "Still happening:" in body
    row = await window_row(engine, window)
    assert (row.settled_ms, row.notification_id) == (SETTLE, message.id)
    # Settled once only.
    assert (await plan(engine, SETTLE + MIN)).messages == 0
    assert len(await alerts(engine)) == 1


async def test_settle_counts_against_the_hour_before_the_rest_of_the_queue(
    engine: AsyncEngine, place: Place
) -> None:
    await settings(engine, alerts_per_hour=1)
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    free = await place.alerting(await place.stream("web"), "ERROR free", at_ms=SETTLE)
    tally = await plan(engine, SETTLE)
    assert (tally.messages, tally.held) == (1, 1)
    assert [r.issue_id for r in await rows(engine, schema.alert_queue)] == [free]


async def test_settle_nothing_would_alert_sends_nothing(engine: AsyncEngine, place: Place) -> None:
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    worker = await place.stream("worker")
    quiet = await place.seed.issue(place.source, worker, "ERROR quiet", status="open")
    await link(engine, quiet, window)
    assert (await plan(engine, SETTLE)).messages == 0
    assert await alerts(engine) == []
    row = await window_row(engine, window)
    assert (row.settled_ms, row.notification_id) == (SETTLE, None)


async def test_settle_waits_for_room_under_cap(engine: AsyncEngine, place: Place) -> None:
    await settings(engine, alerts_per_hour=1)
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    held = await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    await place.alerting(await place.stream("web"), "ERROR first", at_ms=T)
    assert (await plan(engine, T)).messages == 1
    # No room in the hour: the window stays as it is, its alert still waiting.
    assert (await plan(engine, SETTLE)).messages == 0
    assert (await window_row(engine, window)).settled_ms is None
    assert [r.issue_id for r in await rows(engine, schema.alert_queue)] == [held]
    # With room again, the window settles into its one message.
    assert (await plan(engine, T + H + 1)).messages == 1
    [_, message] = await alerts(engine)
    assert await covered(engine, message.id) == {held: "sent"}
    assert (await window_row(engine, window)).notification_id == message.id


async def test_a_window_held_past_its_limit_lets_its_alerts_go_under_the_cap(
    engine: AsyncEngine, place: Place
) -> None:
    await settings(engine, alerts_per_hour=1)
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    held = await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    # A message sent just before every pass keeps the window from ever finding room.
    async with engine.begin() as conn:
        await create_notification(
            conn,
            "alert",
            Message("Busy", (), None),
            now_ms=T + H + GRACE_MS - MIN,
            channels=[],
        )
    # Past the limit and the grace, the alert is ordinary again and held by the cap like any other.
    tally = await plan(engine, T + H + GRACE_MS)
    assert (tally.messages, tally.held) == (0, 1)
    [queued] = await rows(engine, schema.alert_queue)
    assert (queued.issue_id, queued.held_since_ms) == (held, T + H + GRACE_MS)
    assert (await window_row(engine, window)).settled_ms is None


async def test_settle_leaves_out_muted_and_counts_owner_resolved(
    engine: AsyncEngine, place: Place
) -> None:
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    worker = await place.stream("worker")
    still = await held_alert(engine, place, window, worker, "ERROR still")
    muted = await held_alert(engine, place, window, worker, "ERROR muted")
    resolved = await held_alert(engine, place, window, worker, "ERROR resolved")
    async with engine.begin() as conn:
        assert await actions.set_mute(conn, muted, T + 2 * H, now_ms=T)
        assert await actions.resolve(conn, resolved, T)
    tally = await plan(engine, SETTLE)
    assert (tally.messages, tally.dropped) == (1, 2)
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {still: "sent"}
    assert await rows(engine, schema.alert_queue) == []
    _, body = render(Message.from_json(message.message), "text")
    assert "3 issues began on 1 host while it lasted; 1 has stopped" in body


async def test_settle_after_the_alerts_went_out_says_all_stopped(
    engine: AsyncEngine, place: Place
) -> None:
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    held = await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    async with engine.begin() as conn:
        assert await actions.resolve(conn, held, T)
    assert (await plan(engine, SETTLE)).messages == 1
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {}
    _, body = render(Message.from_json(message.message), "text")
    assert "It has stopped." in body


async def test_settled_message_gives_alert_sent_events(
    engine: AsyncEngine, box: SecretBox, place: Place, fake_webhook: FakeWebhook
) -> None:
    await channel(engine, box, fake_webhook.url())
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    held = await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    await plan(engine, SETTLE)
    assert await deliver_due(engine, box, SETTLE, clock=lambda: SETTLE + 5) == 1
    [post] = fake_webhook.posts
    assert "Docker upgraded" in str(post)
    [message] = await alerts(engine)
    assert [(r.issue_id, r.at_ms, dict(r.detail)) for r in await alert_sent_events(engine)] == [
        (held, SETTLE + 5, {"notification_id": message.id})
    ]


async def test_a_lapsed_window_with_nothing_still_alerting_settles_silently(
    engine: AsyncEngine, place: Place
) -> None:
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    held = await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    async with engine.begin() as conn:
        assert await actions.resolve(conn, held, T)
    # The window's limit is T + H: by now its hold has lapsed, and any alert it held went out.
    lapsed = T + H + GRACE_MS
    tally = await plan(engine, lapsed)
    assert (tally.messages, tally.dropped) == (0, 1)
    assert await alerts(engine) == []
    row = await window_row(engine, window)
    assert (row.settled_ms, row.notification_id) == (lapsed, None)


async def test_a_window_with_no_events_left_settles_silently(
    engine: AsyncEngine, place: Place
) -> None:
    window = await open_window(engine)
    held = await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    assert (await plan(engine, SETTLE)).messages == 1
    # Its alert goes out on its own, as an ordinary one.
    [message] = await alerts(engine)
    assert "followed" not in message.title
    assert await covered(engine, message.id) == {held: "sent"}
    row = await window_row(engine, window)
    assert (row.settled_ms, row.notification_id) == (SETTLE, None)


async def test_a_zone_that_cannot_be_read_falls_back_to_utc(
    engine: AsyncEngine, place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(name: str) -> Any:
        raise ZoneInfoNotFoundError(name)

    monkeypatch.setattr("panoptes.notify.alerts.digest_zone", unreadable)
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    assert (await plan(engine, SETTLE)).messages == 1
    [message] = await alerts(engine)
    # The event was at T - 30 minutes, 07:30 UTC.
    assert Message.from_json(message.message).sections[0].text.endswith(" at 07:30")


async def test_a_settling_window_carries_what_quiet_hours_would_hold(
    engine: AsyncEngine, place: Place
) -> None:
    window = await open_window(engine)
    await upgrade_event(engine, window, place.source)
    held = await held_alert(engine, place, window, await place.stream("worker"), "ERROR held")
    # A window's link clears the hours, but its settling must not depend on that.
    await hush(engine, place, held, SETTLE + H)
    assert (await plan(engine, SETTLE)).messages == 1
    [message] = await alerts(engine)
    assert await covered(engine, message.id) == {held: "sent"}


# --- stories -------------------------------------------------------------------------------------


async def story(engine: AsyncEngine, *issue_ids: int) -> int:
    """A story of the issues, each a member at its present onset."""
    i = schema.issues.c
    async with engine.begin() as conn:
        story_id = (
            await conn.execute(
                sa.insert(schema.stories)
                .values(began_ms=T - H, created_ms=T)
                .returning(schema.stories.c.id)
            )
        ).scalar_one()
        onsets = await conn.execute(sa.select(i.id, i.onset_ms).where(i.id.in_(issue_ids)))
        await conn.execute(
            sa.insert(schema.story_members),
            [
                {
                    "story_id": story_id,
                    "issue_id": row.id,
                    "onset_ms": row.onset_ms,
                    "joined_by": "together",
                }
                for row in onsets
            ],
        )
    return int(story_id)


async def test_a_story_in_one_pass_is_one_alert(engine: AsyncEngine) -> None:
    db, web = await hosts(engine, "db-1", "web-1")
    refused = await db.alerting(await db.stream("postgres"), "FATAL refused", topic="Connections")
    failing = await web.alerting(await web.stream("app"), "ERROR failing", topic="Errors")
    alone = await web.alerting(await web.stream("cron"), "ERROR alone", topic="Cron")
    await story(engine, refused, failing)
    assert (await plan(engine)).messages == 2
    together, other = await alerts(engine)
    assert await covered(engine, together.id) == {refused: "sent", failing: "sent"}
    assert together.title == "2 problems on 2 hosts"
    assert await covered(engine, other.id) == {alone: "sent"}


async def test_a_story_member_in_the_cool_down_joins_the_storys_alert(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    await channel(engine, box, fake_webhook.url())
    db, web = await hosts(engine, "db-1", "web-1")
    refused = await db.alerting(await db.stream("postgres"), "FATAL refused", topic="Connections")
    await plan(engine)
    later = T + 10 * MIN
    app = await web.stream("app")
    failing = await web.alerting(app, "ERROR failing", at_ms=later)
    other = await web.alerting(app, "ERROR other", at_ms=later)
    await story(engine, refused, failing)
    tally = await plan(engine, later)
    assert (tally.messages, tally.cool_down) == (1, 1)
    first, second = await alerts(engine)
    assert await covered(engine, first.id) == {refused: "sent", failing: "cool_down"}
    # What is not of the story on the same place still gets its own message.
    assert await covered(engine, second.id) == {other: "sent"}
    assert await rows(engine, schema.alert_queue) == []


async def test_a_story_member_after_the_cool_down_gets_a_new_alert(engine: AsyncEngine) -> None:
    db, web = await hosts(engine, "db-1", "web-1")
    refused = await db.alerting(await db.stream("postgres"), "FATAL refused")
    await plan(engine)
    later = T + 31 * MIN
    failing = await web.alerting(await web.stream("app"), "ERROR failing", at_ms=later)
    await story(engine, refused, failing)
    tally = await plan(engine, later)
    assert (tally.messages, tally.cool_down) == (1, 0)


async def test_no_cool_down_joins_no_story(engine: AsyncEngine) -> None:
    await settings(engine, cool_down_minutes=0)
    db, web = await hosts(engine, "db-1", "web-1")
    refused = await db.alerting(await db.stream("postgres"), "FATAL refused")
    await plan(engine)
    failing = await web.alerting(await web.stream("app"), "ERROR failing", at_ms=T + MIN)
    await story(engine, refused, failing)
    assert (await plan(engine, T + MIN)).messages == 1
