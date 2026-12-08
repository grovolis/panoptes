import asyncio
import logging
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.notify import FakeWebhook
from panoptes.crypto import SecretBox
from panoptes.db.schema import deliveries, notification_issues
from panoptes.notify import courier
from panoptes.notify.courier import deliver_due, send_test
from panoptes.notify.message import Message, Section
from panoptes.notify.notifier import STEP_GRACE_SECONDS, TICK_SECONDS, Notifier
from panoptes.notify.send import SendResult
from panoptes.store.model import set_model_settings
from panoptes.store.notify import (
    CLAIM_MS,
    Assignment,
    NotificationKind,
    add_channel,
    channels_for,
    claim_due,
    create_notification,
    mark_logged,
    recent_deliveries,
    record_attempt,
    remove_channel,
    update_channel,
)
from panoptes.store.secrets import delete_secret, put_secret
from seed import Seed

T = 1_800_000_000_000
MINUTE = 60_000
PASSWORD = "not-a-real-password"  # noqa: S105  (made up for the tests)
REFUSED = "The channel did not accept the message."
ALERTS = Assignment(True, False, False)
MESSAGE = Message("Disk full on web", (Section("Summary", "No space left @here", True),), None)


async def channel(
    engine: AsyncEngine,
    box: SecretBox,
    url: str,
    *,
    name: str = "Phone",
    assignment: Assignment = ALERTS,
) -> int:
    async with engine.begin() as conn:
        return (
            await add_channel(
                conn, box, name=name, kind="apprise", assignment=assignment, url=url, now_ms=T
            )
        ).id


async def notify(
    engine: AsyncEngine, channels: list[int], kind: NotificationKind = "alert", now_ms: int = T
) -> int:
    async with engine.begin() as conn:
        found = await create_notification(conn, kind, MESSAGE, now_ms=now_ms, channels=channels)
    assert found is not None
    return found


async def due(engine: AsyncEngine, box: SecretBox, at: int, **options: Any) -> int:
    """`deliver_due` at `at`, with a clock that stays there."""
    return await deliver_due(engine, box, at, clock=lambda: at, **options)


async def delivery(engine: AsyncEngine) -> dict[str, Any]:
    async with engine.connect() as conn:
        [row] = (await conn.execute(sa.select(deliveries))).mappings().all()
    return dict(row)


async def dry_run(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"dry_run": True}, box=box)


async def test_a_due_delivery_is_sent(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    assert await due(engine, box, T) == 1
    [posted] = fake_webhook.posts
    assert posted.body["title"] == "Disk full on web"
    assert "@\u200bhere" in posted.body["message"]
    row = await delivery(engine)
    assert (row["status"], row["attempts"], row["sent_ms"], row["error"]) == ("sent", 1, T, None)
    assert row["claimed_until_ms"] is None
    # Nothing is due again.
    assert await due(engine, box, T + 10 * MINUTE) == 0
    assert len(fake_webhook.posts) == 1


async def test_retry_schedule(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    fake_webhook.answer(*[500] * 6)
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    attempts = []
    for minutes in (0, 1, 6, 21, 81, 321):
        assert await due(engine, box, T + minutes * MINUTE) == 1
        attempts.append((await delivery(engine))["attempts"])
    assert attempts == [1, 2, 3, 4, 5, 6]
    final = await delivery(engine)
    assert final["status"] == "failed" and final["error"] == REFUSED
    assert final["next_attempt_ms"] is None
    assert len(fake_webhook.posts) == 6
    assert await due(engine, box, T + 10_000 * MINUTE) == 0


async def test_a_delivery_waiting_to_retry_shows_its_last_error(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    fake_webhook.answer(500)
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    await due(engine, box, T)
    row = await delivery(engine)
    assert (row["status"], row["error"], row["next_attempt_ms"]) == (
        "pending",
        REFUSED,
        T + MINUTE,
    )


async def test_not_due_is_not_sent(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    fake_webhook.answer(500)
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    await due(engine, box, T)
    assert await due(engine, box, T + 30_000) == 0
    assert len(fake_webhook.posts) == 1
    assert (await delivery(engine))["attempts"] == 1


async def test_claimed_once(engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook) -> None:
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    counts = await asyncio.gather(due(engine, box, T), due(engine, box, T))
    assert sorted(counts) == [0, 1]
    assert len(fake_webhook.posts) == 1


async def test_stale_claim_taken_back(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    # A sender that claimed it and died.
    async with engine.begin() as conn:
        assert len(await claim_due(conn, T, 4)) == 1
    assert await due(engine, box, T + CLAIM_MS - 1) == 0
    assert fake_webhook.posts == []
    assert await due(engine, box, T + CLAIM_MS) == 1
    assert len(fake_webhook.posts) == 1
    assert (await delivery(engine))["status"] == "sent"


async def test_removed_channel_ends_its_deliveries(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    channel_id = await channel(engine, box, fake_webhook.url())
    await notify(engine, [channel_id])
    async with engine.begin() as conn:
        await remove_channel(conn, channel_id)
    failed: list[tuple[int, str]] = []

    async def on_failed(delivery_id: int, kind: NotificationKind) -> None:
        failed.append((delivery_id, kind))

    assert await due(engine, box, T, on_failed=on_failed) == 1
    row = await delivery(engine)
    assert row["status"] == "failed"
    assert row["error"] == "The channel was removed before the message was sent."
    assert fake_webhook.posts == [] and failed == []


async def test_a_final_failure_is_told_to_on_failed_and_logged(
    engine: AsyncEngine,
    box: SecretBox,
    fake_webhook: FakeWebhook,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_webhook.answer(*[500] * 6)
    channel_id = await channel(engine, box, fake_webhook.url(login=f"owner:{PASSWORD}@"))
    await notify(engine, [channel_id], kind="digest")
    failed: list[tuple[int, str]] = []

    async def on_failed(delivery_id: int, kind: NotificationKind) -> None:
        failed.append((delivery_id, kind))

    caplog.set_level(logging.DEBUG)
    for minutes in (0, 1, 6, 21, 81):
        await due(engine, box, T + minutes * MINUTE, on_failed=on_failed)
    assert failed == []
    await due(engine, box, T + 321 * MINUTE, on_failed=on_failed)
    assert failed == [((await delivery(engine))["id"], "digest")]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert f"channel {channel_id}" in warnings[0].getMessage()
    assert REFUSED in warnings[0].getMessage()
    assert PASSWORD not in caplog.text and "127.0.0.1" not in caplog.text


async def test_an_address_that_does_not_open(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    unreadable = (
        "The channel's address cannot be opened with this hub's secret key. Enter it again."
    )
    first = await channel(engine, box, fake_webhook.url())
    second = await channel(engine, box, fake_webhook.url(), name="Pager")
    async with engine.begin() as conn:
        # Sealed under another key, as after the hub's key changed.
        await put_secret(conn, SecretBox(bytes(range(1, 33))), f"channel_url.{first}", "x", T)
        # Deleted, as reset-2fa leaves it.
        await delete_secret(conn, f"channel_url.{second}")
    await notify(engine, [first, second])
    assert await due(engine, box, T) == 2
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(deliveries.c.error))).scalars().all()
    assert rows == [unreadable, unreadable]
    assert fake_webhook.posts == []


async def test_a_stored_message_that_does_not_read_fails(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    notification_id = await notify(engine, [await channel(engine, box, fake_webhook.url())])
    async with engine.begin() as conn:
        await conn.execute(
            sa.text("UPDATE notifications SET message = '[]' WHERE id = :id"),
            {"id": notification_id},
        )
    await due(engine, box, T)
    row = await delivery(engine)
    assert (row["status"], row["error"]) == ("pending", "Sending to the channel failed.")
    assert fake_webhook.posts == []


async def test_dry_run_logs_instead(
    engine: AsyncEngine,
    box: SecretBox,
    fake_webhook: FakeWebhook,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    await dry_run(engine, box)
    caplog.set_level(logging.INFO, logger="panoptes.notify.courier")
    assert await due(engine, box, T) == 1
    assert fake_webhook.posts == []
    row = await delivery(engine)
    assert (row["status"], row["attempts"], row["sent_ms"]) == ("logged", 0, None)
    [record] = [r for r in caplog.records if r.levelno == logging.INFO]
    assert "Phone" in record.getMessage()
    assert "Disk full on web" in record.getMessage()
    # The log writes the zero-width space as its escape, like every unprintable character.
    assert "No space left @\\u200bhere" in record.getMessage()
    assert await due(engine, box, T + 10 * MINUTE) == 0


async def test_dry_run_hands_each_to_the_report(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    reported: list[tuple[str, str]] = []
    count = await deliver_due(
        engine, box, T, dry_run=True, report=lambda name, text: reported.append((name, text))
    )
    assert count == 1 and fake_webhook.posts == []
    assert reported == [("Phone", "Disk full on web\nSummary\nNo space left @\u200bhere")]


async def test_created_from_takes_only_newer_notifications(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    channel_id = await channel(engine, box, fake_webhook.url())
    await notify(engine, [channel_id], now_ms=T - 1)
    await notify(engine, [channel_id], kind="digest", now_ms=T)
    reported: list[tuple[str, str]] = []
    count = await deliver_due(
        engine,
        box,
        T,
        dry_run=True,
        report=lambda name, text: reported.append((name, text)),
        created_from_ms=T,
    )
    assert count == 1 and len(reported) == 1
    async with engine.connect() as conn:
        rows = {row.kind: row.status for row in await recent_deliveries(conn)}
    assert rows == {"digest": "logged", "alert": "pending"}


async def test_dry_run_false_sends_whatever_the_setting(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    await notify(engine, [await channel(engine, box, fake_webhook.url())])
    await dry_run(engine, box)
    assert await due(engine, box, T, dry_run=False) == 1
    assert len(fake_webhook.posts) == 1


async def test_at_most_four_in_flight(
    engine: AsyncEngine, box: SecretBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    in_flight = 0
    most = 0

    async def slow(url: str, message: Message) -> SendResult:
        nonlocal in_flight, most
        in_flight += 1
        most = max(most, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return SendResult(True)

    monkeypatch.setattr(courier, "SEND", slow)
    ids = [await channel(engine, box, f"json://example.org/{n}", name=f"C{n}") for n in range(10)]
    await notify(engine, ids)
    assert await due(engine, box, T) == 10
    assert most == 4


async def test_channels_for_takes_enabled_channels_of_the_kind(
    engine: AsyncEngine, box: SecretBox
) -> None:
    alerts = await channel(engine, box, "json://example.org", name="A")
    both = await channel(
        engine, box, "json://example.org", name="B", assignment=Assignment(True, True, True)
    )
    off = await channel(engine, box, "json://example.org", name="C")
    async with engine.begin() as conn:
        await update_channel(conn, off, {"enabled": False})
        assert await channels_for(conn, "alert") == [alerts, both]
        assert await channels_for(conn, "digest") == [both]
        assert await channels_for(conn, "notice") == [both]


async def test_create_notification_once_per_dedupe_key(engine: AsyncEngine, box: SecretBox) -> None:
    channel_id = await channel(engine, box, "json://example.org")
    async with engine.begin() as conn:
        first = await create_notification(
            conn, "notice", MESSAGE, now_ms=T, channels=[channel_id], dedupe_key="spend:1"
        )
        again = await create_notification(
            conn, "notice", MESSAGE, now_ms=T, channels=[channel_id], dedupe_key="spend:1"
        )
        assert first is not None and again is None
        count = (await conn.execute(sa.select(sa.func.count()).select_from(deliveries))).scalar()
    assert count == 1


async def test_create_notification_records_its_issues(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    source_id = await seed.source()
    first = await seed.issue(source_id, None, "one")
    second = await seed.issue(source_id, None, "two")
    async with engine.begin() as conn:
        notification_id = await create_notification(
            conn,
            "alert",
            MESSAGE,
            now_ms=T,
            channels=[],
            source_id=source_id,
            issues={first: "sent", second: "cool_down"},
        )
        rows = (await conn.execute(sa.select(notification_issues))).all()
    assert sorted(rows) == [
        (notification_id, first, "sent"),
        (notification_id, second, "cool_down"),
    ]


async def test_recent_deliveries(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    channel_id = await channel(engine, box, fake_webhook.url())
    # A pass sends its deliveries together, so the refusal reaches only the alert when the
    # alert is sent in a pass of its own; it is not due again a millisecond later.
    fake_webhook.answer(500)
    await notify(engine, [channel_id])
    await due(engine, box, T)
    await notify(engine, [channel_id], kind="digest", now_ms=T + 1)
    await due(engine, box, T + 1)
    async with engine.connect() as conn:
        rows = await recent_deliveries(conn)
    assert [(r.kind, r.title, r.channel, r.status, r.attempts) for r in rows] == [
        ("digest", "Disk full on web", "Phone", "sent", 1),
        ("alert", "Disk full on web", "Phone", "pending", 1),
    ]
    assert rows[1].error == REFUSED and rows[0].sent_ms == T + 1 and rows[0].created_ms == T + 1
    async with engine.begin() as conn:
        await remove_channel(conn, channel_id)
        assert [r.channel for r in await recent_deliveries(conn, limit=1)] == [None]


async def test_send_test_sends_once(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    channel_id = await channel(engine, box, fake_webhook.url())
    assert await send_test(engine, box, channel_id, T) == courier.TestOutcome("sent", None)
    [posted] = fake_webhook.posts
    assert posted.body["title"] == "Test from Panoptes"
    async with engine.connect() as conn:
        [row] = await recent_deliveries(conn)
    assert (row.kind, row.status) == ("test", "sent")


async def test_send_test_failure_is_final_after_one_attempt(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    fake_webhook.answer(500)
    channel_id = await channel(engine, box, fake_webhook.url())
    failed: list[int] = []

    async def on_failed(delivery_id: int, kind: NotificationKind) -> None:
        failed.append(delivery_id)

    assert await send_test(engine, box, channel_id, T) == courier.TestOutcome("failed", REFUSED)
    row = await delivery(engine)
    assert (row["status"], row["attempts"]) == ("failed", 1)
    assert await due(engine, box, T + 10 * MINUTE, on_failed=on_failed) == 0
    assert failed == []


async def test_send_test_under_dry_run_is_logged(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    channel_id = await channel(engine, box, fake_webhook.url())
    await dry_run(engine, box)
    assert await send_test(engine, box, channel_id, T) == courier.TestOutcome("logged", None)
    assert fake_webhook.posts == []


async def test_send_test_to_no_channel(engine: AsyncEngine, box: SecretBox) -> None:
    assert await send_test(engine, box, 99, T) is None


async def test_notifier_runs_its_steps_at_one_time_and_on_the_tick(
    engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[tuple[str, int]] = []
    slept: list[float] = []
    now = [T]
    wake = asyncio.Event()

    async def failing(now_ms: int) -> None:
        calls.append(("failing", now_ms))
        raise RuntimeError(f"secret {PASSWORD}")

    async def later(now_ms: int) -> None:
        calls.append(("later", now_ms))

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += int(seconds * 1000)
        if len(slept) >= 2:
            wake.set()
            await asyncio.Event().wait()

    notifier = Notifier(engine, box, clock=lambda: now[0], sleep=sleep, steps=[failing, later])
    await notifier.start()
    await asyncio.wait_for(wake.wait(), 5)
    await notifier.stop()
    await notifier.stop()
    assert calls == [
        ("failing", T),
        ("later", T),
        ("failing", T + 30_000),
        ("later", T + 30_000),
    ]
    assert slept == [TICK_SECONDS, TICK_SECONDS] and TICK_SECONDS == 30
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and all("RuntimeError" in e and PASSWORD not in e for e in errors)


async def test_a_claim_runs_from_when_it_is_taken(
    engine: AsyncEngine, box: SecretBox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await notify(engine, [await channel(engine, box, "json://example.org")])
    seen: list[int] = []

    async def look(url: str, message: Message) -> SendResult:
        seen.append((await delivery(engine))["claimed_until_ms"])
        return SendResult(True)

    monkeypatch.setattr(courier, "SEND", look)
    # A step before the courier took three minutes, so the tick's time is stale.
    later = T + 3 * MINUTE
    assert await deliver_due(engine, box, T, clock=lambda: later) == 1
    assert seen == [later + CLAIM_MS]
    row = await delivery(engine)
    assert (row["sent_ms"], row["last_attempt_ms"]) == (later, later)


async def test_a_late_result_does_not_overwrite_the_new_holder(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await notify(engine, [await channel(engine, box, "json://example.org")])
    async with engine.begin() as conn:
        [first] = await claim_due(conn, T, 4)
        # The first sender stalled past its claim, and another took the delivery back.
        [second] = await claim_due(conn, T + CLAIM_MS, 4)
        settled = await record_attempt(
            conn,
            second.delivery_id,
            T + CLAIM_MS,
            SendResult(True),
            claimed_until_ms=second.claimed_until_ms,
        )
        assert settled.status == "sent"
        late = await record_attempt(
            conn,
            first.delivery_id,
            T + CLAIM_MS + 1,
            SendResult(False, "refused"),
            claimed_until_ms=first.claimed_until_ms,
        )
        assert late.status == "lost"
        assert not await mark_logged(
            conn, first.delivery_id, T, claimed_until_ms=first.claimed_until_ms
        )
    row = await delivery(engine)
    assert (row["status"], row["attempts"], row["error"]) == ("sent", 1, None)


async def test_send_test_waits_for_another_writer(
    engine: AsyncEngine, box: SecretBox, fake_webhook: FakeWebhook
) -> None:
    channel_id = await channel(engine, box, fake_webhook.url())

    async def hold_the_lock() -> None:
        async with engine.begin() as conn:
            await conn.execute(sa.text("UPDATE channels SET name = name"))
            await asyncio.sleep(0.2)

    holder = asyncio.create_task(hold_the_lock())
    await asyncio.sleep(0.05)
    assert await send_test(engine, box, channel_id, T) == courier.TestOutcome("sent", None)
    await holder


async def test_the_notifier_reads_the_clock_for_each_step_and_starts_once(
    engine: AsyncEngine, box: SecretBox
) -> None:
    now = [T]
    seen: list[int] = []
    asleep = asyncio.Event()

    async def slow(now_ms: int) -> None:
        seen.append(now_ms)
        now[0] += 3 * MINUTE

    async def courier_step(now_ms: int) -> None:
        seen.append(now_ms)

    async def sleep(seconds: float) -> None:
        asleep.set()
        await asyncio.Event().wait()

    notifier = Notifier(engine, box, clock=lambda: now[0], sleep=sleep, steps=[slow, courier_step])
    await notifier.start()
    await notifier.start()
    await asyncio.wait_for(asleep.wait(), 5)
    await notifier.stop()
    assert seen == [T, T + 3 * MINUTE]


async def test_healthy_while_ticking(engine: AsyncEngine, box: SecretBox) -> None:
    now = [T]
    asleep = asyncio.Event()

    async def step(now_ms: int) -> None:
        pass

    async def sleep(seconds: float) -> None:
        asleep.set()
        await asyncio.Event().wait()

    notifier = Notifier(engine, box, clock=lambda: now[0], sleep=sleep, steps=[step])
    assert not notifier.healthy(T)
    await notifier.start()
    await asyncio.wait_for(asleep.wait(), 5)
    assert STEP_GRACE_SECONDS == 600
    # Two ticks and the grace after the last step ended.
    assert notifier.healthy(T + 660_000)
    assert not notifier.healthy(T + 660_001)
    await notifier.stop()


async def test_unhealthy_when_a_step_hangs_past_the_grace(
    engine: AsyncEngine, box: SecretBox
) -> None:
    now = [T]
    started = asyncio.Event()
    never = asyncio.Event()

    async def hangs(now_ms: int) -> None:
        started.set()
        await never.wait()

    notifier = Notifier(engine, box, clock=lambda: now[0], steps=[hangs])
    await notifier.start()
    await asyncio.wait_for(started.wait(), 5)
    now[0] += 600_000
    assert notifier.healthy(now[0])
    now[0] += 61_000
    assert not notifier.healthy(now[0])
    await notifier.stop()


async def test_a_long_step_that_marks_progress_stays_healthy(
    engine: AsyncEngine, box: SecretBox
) -> None:
    now = [T]
    started = asyncio.Event()
    never = asyncio.Event()

    async def long(now_ms: int) -> None:
        started.set()
        await never.wait()

    notifier = Notifier(engine, box, clock=lambda: now[0], steps=[long])
    await notifier.start()
    await asyncio.wait_for(started.wait(), 5)
    now[0] += 600_000
    notifier.mark_progress()
    now[0] += 600_000
    assert notifier.healthy(now[0])
    await notifier.stop()


async def test_unhealthy_once_stopped(engine: AsyncEngine, box: SecretBox) -> None:
    asleep = asyncio.Event()

    async def step(now_ms: int) -> None:
        pass

    async def sleep(seconds: float) -> None:
        asleep.set()
        await asyncio.Event().wait()

    notifier = Notifier(engine, box, clock=lambda: T, sleep=sleep, steps=[step])
    await notifier.start()
    await asyncio.wait_for(asleep.wait(), 5)
    assert notifier.healthy(T)
    await notifier.stop()
    assert not notifier.healthy(T)


async def test_unhealthy_while_a_step_does_nothing_but_raise(
    engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    now = [T]
    failing = [True]
    asleep = asyncio.Event()

    async def digest(now_ms: int) -> None:
        pass

    async def deliver(now_ms: int) -> None:
        if failing[0]:
            raise RuntimeError("no delivery")

    async def sleep(seconds: float) -> None:
        asleep.set()
        await asyncio.Event().wait()

    grace_ms = int((2 * TICK_SECONDS + STEP_GRACE_SECONDS) * 1000)
    notifier = Notifier(engine, box, clock=lambda: now[0], sleep=sleep, steps=[digest, deliver])
    caplog.set_level(logging.CRITICAL, logger="panoptes.notify.notifier")
    await notifier.start()
    await asyncio.wait_for(asleep.wait(), 5)
    # Never yet returned: counted from when the notifier started, however often it ticks.
    for _ in range(int(grace_ms / (TICK_SECONDS * 1000))):
        now[0] += int(TICK_SECONDS * 1000)
        await notifier.tick()
    assert now[0] - T == grace_ms
    assert notifier.healthy(now[0])
    now[0] += 1
    await notifier.tick()
    assert not notifier.healthy(now[0])

    failing[0] = False
    await notifier.tick()
    assert notifier.healthy(now[0])

    # Failing again after a success counts from that success.
    failing[0] = True
    succeeded = now[0]
    now[0] += grace_ms
    await notifier.tick()
    assert notifier.healthy(now[0])
    now[0] += 1
    await notifier.tick()
    assert not notifier.healthy(now[0])
    assert now[0] - succeeded == grace_ms + 1
    await notifier.stop()
