"""System notices: what the owner is told about Panoptes itself, each once for each occurrence.

A notice is a notification with a dedupe key naming the occurrence, so that raising it again on
the next tick, after a restart or from two senders makes nothing new. They are raised from the
hub's notifier and never from a pass, so that a pass is not slowed by a channel and a notice is
made even when no pass runs.

A notice about something that goes on (a source out of reach, the placeholder table filling) is
not recorded while nobody is to receive it, so that a channel added later still hears of it. One
about something that happened (the spending cap, a failed delivery or digest) is recorded either
way, since being told long after the fact is not news.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import channels, deliveries, notifications, sources
from panoptes.digest.schedule import date_text, digest_zone
from panoptes.notify.courier import OnFailed
from panoptes.notify.message import Message, Section
from panoptes.store.heartbeat import SECRET as HEARTBEAT_SECRET
from panoptes.store.heartbeat import read_state as heartbeat_state
from panoptes.store.model import SpendEvent, spend_events
from panoptes.store.notify import (
    NotificationKind,
    channels_for,
    create_notification,
    get_notification_settings,
)
from panoptes.store.placeholders import MAX_PLACEHOLDERS, placeholder_count
from panoptes.store.secrets import has_secret
from panoptes.store.settings import get_pipeline_settings

logger = logging.getLogger(__name__)

_MINUTE_MS = 60_000
FOOTER = "Sent because this channel takes system notices. Change it in Settings, Notifications."
# The count at which the owner is warned that Strict privacy is running out of numbers.
NEAR_PLACEHOLDERS = 90_000
# Failed pings running before the owner is told: one lost ping is a monitor's hiccup.
HEARTBEAT_FAILURES = 3
_TOKEN_KINDS = frozenset({"token_warning", "token_cap"})
# Only an alert or the digest is news when it cannot be delivered; a notice or a test that fails
# is on the Notifications page, and a notice about a notice would have no end.
_REPORTED_KINDS = {"alert": "An alert", "digest": "The digest"}


def _dollars(micro: int) -> str:
    # A cap is at least a cent, so two decimals always show it exactly.
    return f"${Decimal(micro).scaleb(-6):.2f}"


def _cap_label(event: SpendEvent) -> str:
    if event.kind in _TOKEN_KINDS:
        return f"{event.cap_micro:,} token"
    return _dollars(event.cap_micro)


def _spend_message(event: SpendEvent) -> Message:
    cap = _cap_label(event)
    if event.kind.endswith("warning"):
        title = "Spending at 80 % of the cap"
        body = f"This month's model spending has reached 80 % of the {cap} cap."
    else:
        title = "Spending cap reached"
        body = (
            f"This month's {cap} cap is reached. Panoptes goes on without the model until the "
            "month ends or the cap is raised."
        )
    return Message(title, (Section(None, body, False),), None, footer=FOOTER)


def _since_previous_month_ms(now_ms: int) -> int:
    moment = datetime.fromtimestamp(now_ms / 1000, UTC)
    year, month = (moment.year - 1, 12) if moment.month == 1 else (moment.year, moment.month - 1)
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1000)


async def _spend(conn: AsyncConnection, now_ms: int) -> int:
    events = await spend_events(conn, _since_previous_month_ms(now_ms))
    if not events:
        return 0
    recipients = await channels_for(conn, "notice")
    created = 0
    for event in events:
        made = await create_notification(
            conn,
            "notice",
            _spend_message(event),
            now_ms=now_ms,
            channels=recipients,
            dedupe_key=f"spend:{event.id}",
        )
        created += made is not None
    return created


async def _unreachable(conn: AsyncConnection, now_ms: int) -> int:
    minutes = (await get_pipeline_settings(conn)).unreachable_after_minutes
    s = sources.c
    # A source turned off is not being read, so it is not out of reach.
    rows = await conn.execute(
        select(s.id, s.name, s.unreachable_since_ms)
        .where(
            s.enabled.is_(True),
            s.unreachable_since_ms.is_not(None),
            s.unreachable_since_ms <= now_ms - minutes * _MINUTE_MS,
        )
        .order_by(s.id)
    )
    found = list(rows)
    if not found:
        return 0
    # Unreachable is also a hard-rule alert, so a channel that takes alerts has been told.
    alerted = set(await channels_for(conn, "alert"))
    recipients = [c for c in await channels_for(conn, "notice") if c not in alerted]
    if not recipients:
        return 0
    created = 0
    for source_id, name, since_ms in found:
        # A source can be named by what it reports, so the name is untrusted and the sentence
        # that holds it is escaped as a whole.
        body = f"{name} has not been reachable for {minutes} minutes or more."
        made = await create_notification(
            conn,
            "notice",
            Message("Source unreachable", (Section(None, body, True),), None, footer=FOOTER),
            now_ms=now_ms,
            channels=recipients,
            dedupe_key=f"unreachable:{source_id}:{since_ms}",
            source_id=source_id,
        )
        created += made is not None
    return created


async def _placeholders(conn: AsyncConnection, now_ms: int) -> int:
    count = await placeholder_count(conn)
    if count < NEAR_PLACEHOLDERS:
        return 0
    recipients = await channels_for(conn, "notice")
    if not recipients:
        return 0
    limit = f"{MAX_PLACEHOLDERS:,}".replace(",", " ")
    if count >= MAX_PLACEHOLDERS:
        key = "placeholders:100"
        title = "Strict privacy is at its limit"
        body = (
            f"All {limit} placeholders are in use, so problems with new addresses or hostnames "
            "are not sent to the model."
        )
    else:
        key = "placeholders:90"
        title = "Strict privacy is near its limit"
        body = (
            f"{f'{count:,}'.replace(',', ' ')} of {limit} placeholders are in use. At the limit, "
            "problems with new addresses or hostnames are not sent to the model."
        )
    made = await create_notification(
        conn,
        "notice",
        Message(title, (Section(None, body, False),), None, footer=FOOTER),
        now_ms=now_ms,
        channels=recipients,
        dedupe_key=key,
    )
    return int(made is not None)


async def _heartbeat(conn: AsyncConnection, now_ms: int) -> int:
    state = await heartbeat_state(conn)
    since = state.failing_since_ms
    if state.failures < HEARTBEAT_FAILURES or since is None:
        return 0
    # A record left by an address since removed is about nothing that goes on.
    if not await has_secret(conn, HEARTBEAT_SECRET):
        return 0
    recipients = await channels_for(conn, "notice")
    if not recipients:
        return 0
    zone_name = (await get_notification_settings(conn)).digest_timezone
    moment = datetime.fromtimestamp(since / 1000, digest_zone(zone_name))
    body = (
        f"Panoptes has not been able to reach your outside monitor since {moment:%H:%M} on "
        f"{date_text(since, zone_name)}. The monitor will report the hub as down until it can."
    )
    made = await create_notification(
        conn,
        "notice",
        Message("Heartbeat failing", (Section(None, body, False),), None, footer=FOOTER),
        now_ms=now_ms,
        channels=recipients,
        dedupe_key=f"heartbeat:{since}",
    )
    return int(made is not None)


_STEPS: tuple[tuple[str, Callable[[AsyncConnection, int], Awaitable[int]]], ...] = (
    ("spending", _spend),
    ("unreachable source", _unreachable),
    ("placeholder", _placeholders),
    ("heartbeat", _heartbeat),
)


async def raise_notices(engine: AsyncEngine, now_ms: int) -> int:
    """Make the notices that are due and say how many were made. Never raises: a kind of notice
    that fails is logged and the others go on."""
    created = 0
    for name, step in _STEPS:
        try:
            async with engine.begin() as conn:
                created += await step(conn, now_ms)
        except Exception as exc:
            # The message is left out: it might quote a name from the owner's systems.
            logger.error("Raising the %s notices failed with %s.", name, type(exc).__name__)
    return created


async def delivery_failed(conn: AsyncConnection, delivery_id: int, now_ms: int) -> None:
    """Tell the notice channels, other than the one that failed, that a delivery has failed for
    good. Nothing for a notice or a test."""
    row = (
        await conn.execute(
            select(notifications.c.kind, deliveries.c.channel_id, channels.c.name)
            .select_from(
                deliveries.join(notifications).outerjoin(
                    channels, channels.c.id == deliveries.c.channel_id
                )
            )
            .where(deliveries.c.id == delivery_id)
        )
    ).first()
    if row is None or row.kind not in _REPORTED_KINDS or row.channel_id is None:
        return
    recipients = [c for c in await channels_for(conn, "notice") if c != row.channel_id]
    body = (
        f"{_REPORTED_KINDS[row.kind]} could not be delivered to {row.name} after 6 attempts. "
        "See Settings, Notifications."
    )
    await create_notification(
        conn,
        "notice",
        # The channel's name is the owner's, but it goes out in formats that read markup.
        Message(
            "A notification was not delivered", (Section(None, body, True),), None, footer=FOOTER
        ),
        now_ms=now_ms,
        channels=recipients,
        dedupe_key=f"delivery_failed:{delivery_id}",
    )


async def digest_failed(
    conn: AsyncConnection, period_end_ms: int, sentence: str, now_ms: int
) -> None:
    """Tell the notice channels that the digest ending at `period_end_ms` could not be made, and
    why, once for each period."""
    settings = await get_notification_settings(conn)
    date = date_text(period_end_ms, settings.digest_timezone)
    body = f"The digest for {date} could not be made. {sentence}"
    await create_notification(
        conn,
        "notice",
        # The sentence is the caller's, so it is escaped like anything not written here.
        Message("Digest not sent", (Section(None, body, True),), None, footer=FOOTER),
        now_ms=now_ms,
        channels=await channels_for(conn, "notice"),
        dedupe_key=f"digest_failed:{period_end_ms}",
    )


def report_failures(engine: AsyncEngine, clock: Callable[[], int]) -> OnFailed:
    """The courier's `on_failed`: a final failure raises its notice."""

    async def on_failed(delivery_id: int, _kind: NotificationKind) -> None:
        async with engine.begin() as conn:
            await delivery_failed(conn, delivery_id, clock())

    return on_failed


async def backup_failed(engine: AsyncEngine, now_ms: int, day: date) -> None:
    """Tell the notice channels that the night's copy of the database could not be written,
    once for each day. Recorded whether or not a channel takes notices, as the spending cap is:
    a copy that was not made is not something a channel added later is still waiting to hear."""
    async with engine.begin() as conn:
        body = (
            "Panoptes could not write last night's copy of its database to /data/backups. "
            "Run `panoptes doctor` to see why."
        )
        await create_notification(
            conn,
            "notice",
            Message("Nightly backup failed", (Section(None, body, False),), None, footer=FOOTER),
            now_ms=now_ms,
            channels=await channels_for(conn, "notice"),
            dedupe_key=f"backup:{day.isoformat()}",
        )
