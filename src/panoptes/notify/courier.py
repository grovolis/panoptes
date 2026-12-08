"""Sends the deliveries that are due, and a channel's test message.

Each delivery is claimed before it is sent, so that the hub's notifier and `run-once` never send
one twice, and its attempt is recorded once the channel has answered. A dry run sends nothing:
each delivery is written out instead and ends as `logged`.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox, SecretUnreadable
from panoptes.display import shown
from panoptes.notify import push
from panoptes.notify.message import Message, Section, render
from panoptes.notify.send import SENTENCES, SendResult, send
from panoptes.store.model import get_model_settings
from panoptes.store.notify import (
    IPHONE,
    Claimed,
    NotificationKind,
    channel_url,
    claim_due,
    claim_notification,
    create_notification,
    first_issue,
    get_channel,
    mark_logged,
    record_attempt,
    remove_channel,
)

logger = logging.getLogger(__name__)

# The one sender; a test swaps it for a fake.
SEND: Callable[[str, Message], Awaitable[SendResult]] = send
# A paired phone's, through the relay.
PUSH = push.send
MAX_IN_FLIGHT = 4
# Batches start only this long after the first, so that the last ends well inside the claims,
# which all run from the time the call was given.
_BATCH_WINDOW_SECONDS = 60.0

TEST_MESSAGE = Message(
    "Test from Panoptes",
    (
        Section(
            None,
            "This is a test message from Panoptes. If it arrived, the channel works.",
            False,
        ),
    ),
    None,
)

type Report = Callable[[str, str], None]
type Clock = Callable[[], int]


def wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


type OnFailed = Callable[[int, NotificationKind], Awaitable[None]]


async def _dry_run_setting(engine: AsyncEngine) -> bool:
    async with engine.connect() as conn:
        return (await get_model_settings(conn)).dry_run


async def deliver_due(
    engine: AsyncEngine,
    box: SecretBox,
    now_ms: int,
    *,
    dry_run: bool | None = None,
    report: Report | None = None,
    on_failed: OnFailed | None = None,
    created_from_ms: int | None = None,
    clock: Clock | None = None,
    relay: str | None = None,
) -> int:
    """Send what is due, at most four at once, and say how many deliveries were dealt with.

    `dry_run` None follows the dry-run setting. Under a dry run each delivery goes to the log at
    INFO, or to `report` as the channel's name and the text, and is marked `logged`.
    `on_failed` is told the delivery and its kind after a final failure, except for a channel
    that was removed. With `created_from_ms`, only notifications made from then on are dealt
    with, so that a dry run forced for one pass leaves older deliveries to the hub.

    What was due is judged at `now_ms`; claims, attempts and sent times are stamped from `clock`
    (the wall clock by default) when each happens, since `now_ms` may be stale by the time a
    batch is claimed or a send ends. `relay` is where a paired phone's deliveries go
    (`PANOPTES_PUSH_RELAY`); without one they fail, saying so.
    """
    clock = clock or wall_clock_ms
    if dry_run is None:
        dry_run = await _dry_run_setting(engine)
    started = time.monotonic()
    handled = 0
    while time.monotonic() - started < _BATCH_WINDOW_SECONDS:
        async with engine.begin() as conn:
            batch = await claim_due(
                conn,
                now_ms,
                MAX_IN_FLIGHT,
                created_from_ms=created_from_ms,
                claimed_at_ms=clock(),
            )
        if not batch:
            break
        await asyncio.gather(
            *(
                _deliver(engine, box, clock, item, dry_run, report, on_failed, relay)
                for item in batch
            )
        )
        handled += len(batch)
    return handled


async def _deliver(
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    item: Claimed,
    dry_run: bool,
    report: Report | None,
    on_failed: OnFailed | None,
    relay: str | None = None,
) -> tuple[str, str | None]:
    """How the delivery ended or stands: `logged`, `sent`, `retry`, `failed`, or `lost` when its
    claim was taken back meanwhile, with the sentence for a failure."""
    if item.channel_id is None:
        result = SendResult(False, "removed")
    elif dry_run and item.message is not None:
        _write_out(item.channel_name or "", item.message, report)
        async with engine.begin() as conn:
            kept = await mark_logged(
                conn, item.delivery_id, clock(), claimed_until_ms=item.claimed_until_ms
            )
        return ("logged" if kept else "lost"), None
    elif item.message is None:
        result = SendResult(False, "failed")
    else:
        result = await _send_to(
            engine, box, item.channel_id, item.message, relay=relay, item=item, now_ms=clock()
        )
    async with engine.begin() as conn:
        settled = await record_attempt(
            conn, item.delivery_id, clock(), result, claimed_until_ms=item.claimed_until_ms
        )
    sentence = None if result.ok else SENTENCES[result.error or "failed"]
    if settled.status == "failed":
        logger.warning(
            "A notification was not delivered to channel %s: %s",
            item.channel_id if item.channel_id is not None else "(removed)",
            sentence,
        )
        if on_failed is not None and result.error != "removed":
            try:
                await on_failed(item.delivery_id, item.kind)
            except Exception as exc:
                # The hook's own failure must not undo the delivery's outcome or stop the ones
                # sent beside it; its message is left out as it might quote a name.
                logger.error(
                    "The follow-up to a failed delivery failed with %s.", type(exc).__name__
                )
    return settled.status, sentence


async def _send_to(
    engine: AsyncEngine,
    box: SecretBox,
    channel_id: int,
    message: Message,
    *,
    relay: str | None = None,
    item: Claimed | None = None,
    now_ms: int = 0,
) -> SendResult:
    try:
        async with engine.connect() as conn:
            url = await channel_url(conn, box, channel_id)
            found = await get_channel(conn, channel_id)
            issue = None if item is None else await first_issue(conn, item.notification_id)
    except SecretUnreadable:
        return SendResult(False, "unreadable")
    if url is None:
        # As reset-2fa leaves a channel, having deleted what the new key could not open.
        return SendResult(False, "unreadable")
    if found is not None and found.kind == IPHONE:
        phone = push.Device.read(url)
        if phone is None:
            return SendResult(False, "unreadable")
        sent = await PUSH(relay, phone, message, issue=issue, at_ms=now_ms)
        if sent.error == "gone":
            # Apple no longer knows the phone: it is unpaired, for the app to pair again.
            async with engine.begin() as conn:
                await remove_channel(conn, channel_id)
        return sent
    return await SEND(url, message)


def _write_out(channel: str, message: Message, report: Report | None) -> None:
    title, body = render(message, "text")
    text = f"{title}\n{body}" if title else body
    if report is not None:
        report(channel, text)
        return
    # `shown` would turn a line break into its escape, so each line is made safe on its own.
    lines = "\n".join(shown(line) for line in text.splitlines())
    logger.info("Dry run: a notification to %s was not sent.\n%s", shown(channel), lines)


@dataclass(frozen=True)
class TestOutcome:
    outcome: Literal["sent", "failed", "logged"]
    sentence: str | None = None


async def send_test(
    engine: AsyncEngine,
    box: SecretBox,
    channel_id: int,
    now_ms: int,
    *,
    clock: Clock | None = None,
    relay: str | None = None,
) -> TestOutcome | None:
    """Send the test message to the channel once, now; None when there is no such channel.

    The test is in the notification log like any other notification, and under a dry run it is
    logged instead of sent.
    """
    try:
        async with engine.begin() as conn:
            # Written first, so that the transaction holds the writer's lock from its start and
            # a writer meanwhile cannot make it fail; a missing channel fails its foreign key.
            notification_id = await create_notification(
                conn, "test", TEST_MESSAGE, now_ms=now_ms, channels=[channel_id]
            )
            if notification_id is None:
                # Only a notification with a dedupe key is ever refused.
                raise RuntimeError("The test message was not recorded.")
            # Claimed in the transaction that made it, so that no other sender takes it first.
            [item] = await claim_notification(conn, notification_id, now_ms)
    except IntegrityError:
        return None
    dry_run = await _dry_run_setting(engine)
    status, sentence = await _deliver(
        engine, box, clock or wall_clock_ms, item, dry_run, None, None, relay
    )
    if status == "logged":
        return TestOutcome("logged")
    if status == "sent":
        return TestOutcome("sent")
    return TestOutcome("failed", sentence)
