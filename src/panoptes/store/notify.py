"""The notification settings, in one `settings` row, the channels notifications go to, and the
notification log with each notification's deliveries.

A channel's address is a secret: it is sealed under `channel_url.<id>` and only ever opened to
send. The channel's row holds what may be shown.
"""

import functools
import json
import zoneinfo
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)
from pydantic_core import PydanticCustomError
from sqlalchemy import (
    ColumnElement,
    Text,
    and_,
    cast,
    delete,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox
from panoptes.db.schema import (
    channels,
    deliveries,
    issue_events,
    notification_issues,
    notifications,
    secrets,
    settings,
)
from panoptes.notify.message import MAX_TITLE, Message
from panoptes.notify.send import SENTENCES, SendResult
from panoptes.pipeline.redact import Redactor
from panoptes.store.secrets import delete_secret, get_secret, put_secret
from panoptes.store.settings import InvalidSettings, set_setting, warn_once
from panoptes.triage.response import tidy

ROW = "notifications"
KINDS = ("email", "pushover", "apprise")
# A phone the owner's app paired, which only pairing makes and only its grant holds.
IPHONE = "iphone"
MAX_BASE_URL = 300
MIN_ALERTS_PER_HOUR, MAX_ALERTS_PER_HOUR = 1, 60
MAX_COOL_DOWN_MINUTES = 1_440
MAX_NAME = 60
_MAX_NAME_ECHOED = 80
_TIME = "^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"

NOT_A_SETTING = "Not a setting."
NAME = f"Must be 1 to {MAX_NAME} printable characters."
NAME_TAKEN = "A channel with this name exists."
NAME_LOOKS_PRIVATE = (
    "This looks like an address or a secret, so it was not saved. Enter a name for the channel."
)
KIND = "Must be email, pushover or apprise."
SWITCH = "Must be true or false."
ASSIGNMENT = "Choose at least one of alerts, the digest and system notices."
_SENTENCES = {
    "base_url": (
        f"Must be an http or https address of at most {MAX_BASE_URL} characters, with no user "
        "name, password, query or fragment, or null."
    ),
    "alerts_per_hour": (
        f"Must be a whole number from {MIN_ALERTS_PER_HOUR} to {MAX_ALERTS_PER_HOUR}."
    ),
    "cool_down_minutes": f"Must be a whole number from 0 to {MAX_COOL_DOWN_MINUTES}.",
    "digest_time": "Must be a time of day as HH:MM, from 00:00 to 23:59.",
    "digest_timezone": "Must be a time zone such as Europe/London, or empty for the server's.",
    "all_clear": SWITCH,
}


SECRET_PREFIX = "channel_url."  # noqa: S105  (a name, not a secret)


def secret_name(channel_id: int) -> str:
    return f"{SECRET_PREFIX}{channel_id}"


class NotificationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Where the owner reaches the hub, for links to an issue; without it a message has none.
    base_url: StrictStr | None = None
    alerts_per_hour: StrictInt = Field(default=4, ge=MIN_ALERTS_PER_HOUR, le=MAX_ALERTS_PER_HOUR)
    cool_down_minutes: StrictInt = Field(default=30, ge=0, le=MAX_COOL_DOWN_MINUTES)
    digest_time: StrictStr = Field(default="08:00", pattern=_TIME)
    # Empty for the server's own time zone.
    digest_timezone: StrictStr = ""
    # Whether a digest is sent on a day with nothing to report.
    all_clear: StrictBool = True

    @field_validator("base_url")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not (
            0 < len(value) <= MAX_BASE_URL
            and value.isascii()
            and not any(ch.isspace() or not ch.isprintable() for ch in value)
        ):
            raise PydanticCustomError("base_url", "Not an address.")
        try:
            parts = urlsplit(value)
            # Reading the port is what raises for one that is not a port.
            _ = parts.port
        except ValueError:
            raise PydanticCustomError("base_url", "Not an address.") from None
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or "@" in parts.netloc
            or "?" in value
            or "#" in value
        ):
            raise PydanticCustomError("base_url", "Not an address.")
        return value.rstrip("/")

    @field_validator("digest_timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        if value and value not in _zones():
            raise PydanticCustomError("digest_timezone", "Not a time zone.")
        return value


@functools.cache
def _zones() -> frozenset[str]:
    # Reading every zone's name walks the tz database, so it is done once.
    return frozenset(zoneinfo.available_timezones())


async def get_notification_settings(conn: AsyncConnection) -> NotificationSettings:
    # As text, so that a row which is not JSON is ignored like any other bad row.
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == ROW))
    ).scalar()
    if raw is None:
        return NotificationSettings()
    try:
        return NotificationSettings.model_validate(json.loads(raw))
    except ValueError, RecursionError:
        # A ValidationError is a ValueError. Only the key is named, never the value.
        warn_once(ROW, "whose value is not valid for it")
        return NotificationSettings()


def _check_notifications(
    merged: dict[str, Any], problems: dict[str, str]
) -> NotificationSettings | None:
    try:
        return NotificationSettings.model_validate(merged)
    except ValidationError as error:
        # Pydantic's own messages are never used, since they may carry the value.
        problems |= {
            str(item["loc"][0]): _SENTENCES.get(str(item["loc"][0]), "Not valid.")
            for item in error.errors()
        }
    return None


def notification_problems(values: Mapping[str, object]) -> dict[str, str]:
    """What is wrong with a whole notifications row, without the database: a sentence for each
    field, never the value. A name that is not a setting is reported under `.`, since a
    configuration file may carry a secret as a key."""
    problems: dict[str, str] = {}
    known = {
        name: value for name, value in values.items() if name in NotificationSettings.model_fields
    }
    if len(known) != len(values):
        problems["."] = NOT_A_SETTING
    _check_notifications(known, problems)
    return problems


async def set_notification_settings(
    conn: AsyncConnection, changes: Mapping[str, object]
) -> NotificationSettings:
    """Change some of the settings, all or none."""
    merged: dict[str, Any] = (await get_notification_settings(conn)).model_dump()
    problems: dict[str, str] = {}
    for name, value in changes.items():
        if name in NotificationSettings.model_fields:
            merged[name] = value
        else:
            problems[name[:_MAX_NAME_ECHOED]] = NOT_A_SETTING
    checked = _check_notifications(merged, problems)
    if problems or checked is None:
        raise InvalidSettings(problems)
    await set_setting(conn, ROW, checked.model_dump())
    return checked


@dataclass(frozen=True)
class Assignment:
    alerts: bool
    digest: bool
    notices: bool


@dataclass(frozen=True)
class Channel:
    id: int
    name: str
    kind: str
    alerts: bool
    digest: bool
    notices: bool
    enabled: bool
    created_ms: int


_COLUMNS = (
    channels.c.id,
    channels.c.name,
    channels.c.kind,
    channels.c.alerts,
    channels.c.digest,
    channels.c.notices,
    channels.c.enabled,
    channels.c.created_ms,
)
_CHANGEABLE = ("name", "alerts", "digest", "notices", "enabled")


def channel_problems(fields: Mapping[str, object]) -> dict[str, str]:
    """What is wrong with these fields of a channel, a sentence for each, never the value.

    `kind` and the switches are checked when present, and the assignment when all three of its
    switches are.
    """
    found: dict[str, str] = {}
    for name, value in fields.items():
        if name == "name":
            if not isinstance(value, str) or not _good_name(value.strip()):
                found[name] = NAME
            elif Redactor().redact(value) != value:
                # The name is stored unsealed and shown, so an address pasted into it is refused.
                found[name] = NAME_LOOKS_PRIVATE
        elif name == "kind":
            if value not in KINDS:
                found[name] = KIND
        elif name in ("alerts", "digest", "notices", "enabled"):
            if not isinstance(value, bool):
                found[name] = SWITCH
        else:
            found[name[:_MAX_NAME_ECHOED]] = NOT_A_SETTING
    switches = [fields.get(name) for name in ("alerts", "digest", "notices")]
    if all(isinstance(value, bool) for value in switches) and not any(switches):
        found["assignment"] = ASSIGNMENT
    return found


def _good_name(name: str) -> bool:
    return 0 < len(name) <= MAX_NAME and name.isprintable()


async def _name_taken(conn: AsyncConnection, name: str, other_than: int | None) -> bool:
    query = select(channels.c.id).where(channels.c.name == name)
    if other_than is not None:
        query = query.where(channels.c.id != other_than)
    return (await conn.execute(query)).first() is not None


async def pair_phone(
    conn: AsyncConnection,
    box: SecretBox,
    *,
    grant_id: int,
    name: str,
    address: str,
    now_ms: int,
) -> int:
    """Keep the phone the owner's app paired as its grant's one `iphone` channel, replacing the
    one it held, with alerts and notices on and the digest off until the owner says otherwise in
    Settings. Its name is the phone's, made unique among the channels."""
    held = (
        await conn.execute(
            select(channels.c.id).where(channels.c.grant_id == grant_id, channels.c.kind == IPHONE)
        )
    ).scalar()
    shown, n = name, 2
    while await _name_taken(conn, shown, held):
        shown, n = f"{name} ({n})", n + 1
    if held is None:
        held = int(
            (
                await conn.execute(
                    insert(channels)
                    .returning(channels.c.id)
                    .values(
                        name=shown,
                        kind=IPHONE,
                        alerts=True,
                        digest=False,
                        notices=True,
                        enabled=True,
                        created_ms=now_ms,
                        grant_id=grant_id,
                    )
                )
            ).scalar_one()
        )
    else:
        await conn.execute(update(channels).where(channels.c.id == held).values(name=shown))
    await put_secret(conn, box, secret_name(held), address, now_ms)
    return held


async def unpair_phone(conn: AsyncConnection, grant_id: int) -> bool:
    """Remove the grant's phone and its address; False when it held none."""
    held = (
        await conn.execute(
            select(channels.c.id).where(channels.c.grant_id == grant_id, channels.c.kind == IPHONE)
        )
    ).scalar()
    return held is not None and await remove_channel(conn, held)


async def first_issue(conn: AsyncConnection, notification_id: int) -> int | None:
    """The issue a notification was sent about, the lowest id when it covered several, for a
    phone to open when its notification is tapped."""
    nc = notification_issues.c
    found: int | None = await conn.scalar(
        select(func.min(nc.issue_id)).where(
            nc.notification_id == notification_id, nc.role == "sent"
        )
    )
    return found


async def list_channels(conn: AsyncConnection) -> list[Channel]:
    rows = await conn.execute(select(*_COLUMNS).order_by(channels.c.id))
    return [Channel(*row) for row in rows]


async def get_channel(conn: AsyncConnection, channel_id: int) -> Channel | None:
    row = (await conn.execute(select(*_COLUMNS).where(channels.c.id == channel_id))).first()
    return None if row is None else Channel(*row)


async def add_channel(
    conn: AsyncConnection,
    box: SecretBox,
    *,
    name: str,
    kind: str,
    assignment: Assignment,
    url: str | None,
    now_ms: int,
    enabled: bool = True,
    restore_enabled: bool | None = None,
) -> Channel:
    """Add a channel and seal its address. The address must have passed `check_url`. A channel
    restored from a file comes with no address, so it is stored off until one is typed."""
    if url is None:
        enabled = False
    fields = {
        "name": name,
        "kind": kind,
        "alerts": assignment.alerts,
        "digest": assignment.digest,
        "notices": assignment.notices,
        "enabled": enabled,
    }
    problems = channel_problems(fields)
    if problems:
        raise InvalidSettings(problems)
    name = name.strip()
    if await _name_taken(conn, name, None):
        raise InvalidSettings({"name": NAME_TAKEN})
    try:
        result = await conn.execute(
            insert(channels)
            .returning(channels.c.id)
            .values(
                name=name,
                kind=kind,
                alerts=assignment.alerts,
                digest=assignment.digest,
                notices=assignment.notices,
                enabled=enabled,
                restore_enabled=restore_enabled,
                created_ms=now_ms,
            )
        )
    except IntegrityError:
        # Another request took the name meanwhile.
        raise InvalidSettings({"name": NAME_TAKEN}) from None
    channel_id = int(result.scalar_one())
    if url is not None:
        await put_secret(conn, box, secret_name(channel_id), url, now_ms)
    return Channel(
        channel_id,
        name,
        kind,
        assignment.alerts,
        assignment.digest,
        assignment.notices,
        enabled,
        now_ms,
    )


async def update_channel(
    conn: AsyncConnection, channel_id: int, changes: Mapping[str, object]
) -> Channel | None:
    """Change a channel's name, assignment or whether it is used, all or none. None when there is
    no such channel. Its kind and address are not changed here."""
    current = await get_channel(conn, channel_id)
    if current is None:
        return None
    unknown = {
        name[:_MAX_NAME_ECHOED]: NOT_A_SETTING for name in changes if name not in _CHANGEABLE
    }
    if unknown:
        raise InvalidSettings(unknown)
    merged: dict[str, object] = {name: getattr(current, name) for name in _CHANGEABLE}
    merged.update(changes)
    problems = channel_problems(merged)
    if problems:
        raise InvalidSettings(problems)
    if not changes:
        return current
    values = dict(changes)
    if "name" in values:
        name = str(values["name"]).strip()
        if await _name_taken(conn, name, channel_id):
            raise InvalidSettings({"name": NAME_TAKEN})
        values["name"] = name
    try:
        await conn.execute(update(channels).where(channels.c.id == channel_id).values(**values))
    except IntegrityError:
        raise InvalidSettings({"name": NAME_TAKEN}) from None
    return await get_channel(conn, channel_id)


async def replace_address(
    conn: AsyncConnection, box: SecretBox, channel_id: int, url: str, now_ms: int
) -> bool:
    """Seal a new address for the channel; False when there is no such channel. The address must
    have passed `check_url`. A restored channel is turned on or left off as the file had it, now
    that it has somewhere to send."""
    if await get_channel(conn, channel_id) is None:
        return False
    await put_secret(conn, box, secret_name(channel_id), url, now_ms)
    await conn.execute(
        update(channels)
        .where(channels.c.id == channel_id, channels.c.restore_enabled.is_not(None))
        .values(enabled=channels.c.restore_enabled, restore_enabled=None)
    )
    return True


async def remove_channel(conn: AsyncConnection, channel_id: int) -> bool:
    """Remove the channel and its address together; False when there is no such channel."""
    removed = (await conn.execute(delete(channels).where(channels.c.id == channel_id))).rowcount
    if not removed:
        return False
    await delete_secret(conn, secret_name(channel_id))
    return True


async def channel_url(conn: AsyncConnection, box: SecretBox, channel_id: int) -> str | None:
    """The channel's address, or None when none is stored. Raises `SecretUnreadable` when the
    stored one does not open with this key."""
    return await get_secret(conn, box, secret_name(channel_id))


async def channels_with_address(conn: AsyncConnection) -> set[int]:
    """The channels whose address is stored, which after `reset-2fa` may be none of them."""
    # Compared as text rather than with LIKE, where `_` would be a wildcard and case would not
    # count.
    start = func.substr(secrets.c.name, 1, len(SECRET_PREFIX)) == SECRET_PREFIX
    rows = await conn.execute(select(secrets.c.name).where(start))
    found = set()
    for (name,) in rows:
        rest = name[len(SECRET_PREFIX) :]
        if rest.isascii() and rest.isdigit():
            found.add(int(rest))
    return found


type NotificationKind = Literal["alert", "digest", "notice", "test"]
# The wait after each failed attempt, by its number; the sixth failure is final.
RETRY_DELAYS_MS = {1: 60_000, 2: 300_000, 3: 900_000, 4: 3_600_000, 5: 14_400_000}
MAX_ATTEMPTS = 6
# Long enough for a batch of sends of at most 30 s each; a sender that dies mid-send leaves its
# claim to run out, and the delivery is due again.
CLAIM_MS = 120_000
_ASSIGNED = {"alert": channels.c.alerts, "digest": channels.c.digest, "notice": channels.c.notices}


async def channels_for(conn: AsyncConnection, kind: NotificationKind) -> list[int]:
    """The channels in use that take this kind of notification."""
    query = (
        select(channels.c.id)
        .where(channels.c.enabled.is_(True), _ASSIGNED[kind].is_(True))
        .order_by(channels.c.id)
    )
    return list((await conn.execute(query)).scalars())


async def create_notification(
    conn: AsyncConnection,
    kind: NotificationKind,
    message: Message,
    *,
    now_ms: int,
    channels: Sequence[int],
    dedupe_key: str | None = None,
    source_id: int | None = None,
    stream_id: int | None = None,
    digest_id: int | None = None,
    issues: Mapping[int, str] | None = None,
) -> int | None:
    """Record the notification with a delivery due now for each channel. None, recording
    nothing, when one with the same `dedupe_key` exists. `issues` maps each issue it covers to
    its role."""
    statement = (
        sqlite_insert(notifications)
        .values(
            kind=kind,
            created_ms=now_ms,
            # What the web app lists; the message keeps the title as it was given.
            title=tidy(message.title, MAX_TITLE),
            message=message.to_json(),
            dedupe_key=dedupe_key,
            source_id=source_id,
            stream_id=stream_id,
            digest_id=digest_id,
        )
        .on_conflict_do_nothing()
        .returning(notifications.c.id)
    )
    notification_id = (await conn.execute(statement)).scalar()
    if notification_id is None:
        return None
    if issues:
        await conn.execute(
            insert(notification_issues),
            [
                {"notification_id": notification_id, "issue_id": issue_id, "role": role}
                for issue_id, role in issues.items()
            ],
        )
    if channels:
        await conn.execute(
            insert(deliveries),
            [
                {
                    "notification_id": notification_id,
                    "channel_id": channel_id,
                    "status": "pending",
                    "attempts": 0,
                    "next_attempt_ms": now_ms,
                }
                for channel_id in channels
            ],
        )
    return int(notification_id)


@dataclass(frozen=True)
class Claimed:
    delivery_id: int
    notification_id: int
    kind: NotificationKind
    # None once the channel is removed.
    channel_id: int | None
    channel_name: str | None
    # None for a stored message that does not read as one.
    message: Message | None
    attempts: int
    # What this claim set; a sender's writes count only while the row still holds it.
    claimed_until_ms: int


def _due(now_ms: int) -> ColumnElement[bool]:
    return or_(
        and_(deliveries.c.status == "pending", deliveries.c.next_attempt_ms <= now_ms),
        # A claim that ran out: its sender died or gave up mid-send.
        and_(deliveries.c.status == "sending", deliveries.c.claimed_until_ms <= now_ms),
    )


async def claim_due(
    conn: AsyncConnection,
    now_ms: int,
    limit: int,
    *,
    created_from_ms: int | None = None,
    claimed_at_ms: int | None = None,
) -> list[Claimed]:
    """Claim up to `limit` deliveries that were due at `now_ms`, for this sender alone until the
    claim runs out, two minutes from `claimed_at_ms` (by default `now_ms`). The claim is one
    statement, so two senders never claim the same delivery. With `created_from_ms`, only
    deliveries of notifications made from then on are claimed."""
    condition = _due(now_ms)
    if created_from_ms is not None:
        made = select(notifications.c.id).where(notifications.c.created_ms >= created_from_ms)
        condition = and_(condition, deliveries.c.notification_id.in_(made.scalar_subquery()))
    at = now_ms if claimed_at_ms is None else claimed_at_ms
    return await _claim(conn, at, condition, limit)


async def claim_notification(
    conn: AsyncConnection, notification_id: int, now_ms: int
) -> list[Claimed]:
    """Claim the pending deliveries of one notification, as a test send does at once."""
    condition = and_(
        deliveries.c.notification_id == notification_id, deliveries.c.status == "pending"
    )
    return await _claim(conn, now_ms, condition, None)


async def _claim(
    conn: AsyncConnection, now_ms: int, condition: ColumnElement[bool], limit: int | None
) -> list[Claimed]:
    wanted = (
        select(deliveries.c.id)
        .where(condition)
        .order_by(deliveries.c.next_attempt_ms, deliveries.c.id)
        .limit(limit)
    )
    claimed = await conn.execute(
        update(deliveries)
        .where(deliveries.c.id.in_(wanted.scalar_subquery()), condition)
        .values(status="sending", claimed_until_ms=now_ms + CLAIM_MS)
        .returning(deliveries.c.id)
    )
    ids = list(claimed.scalars())
    if not ids:
        return []
    rows = await conn.execute(
        select(
            deliveries.c.id,
            deliveries.c.notification_id,
            notifications.c.kind,
            deliveries.c.channel_id,
            channels.c.name,
            notifications.c.message,
            deliveries.c.attempts,
            deliveries.c.claimed_until_ms,
        )
        .select_from(
            deliveries.join(notifications).outerjoin(
                channels, channels.c.id == deliveries.c.channel_id
            )
        )
        .where(deliveries.c.id.in_(ids))
        .order_by(deliveries.c.next_attempt_ms, deliveries.c.id)
    )
    return [Claimed(*row[:5], _message(row[5]), *row[6:]) for row in rows]


def _message(raw: object) -> Message | None:
    try:
        return Message.from_json(raw)
    except ValueError:
        return None


@dataclass(frozen=True)
class Settled:
    # `lost` when the claim was taken back meanwhile, and nothing was written.
    status: Literal["sent", "retry", "failed", "lost"]
    next_attempt_ms: int | None = None


async def record_attempt(
    conn: AsyncConnection,
    delivery_id: int,
    now_ms: int,
    result: SendResult,
    *,
    claimed_until_ms: int | None = None,
) -> Settled:
    """Record one attempt of a claimed delivery: sent, due again after the next wait of the
    schedule, or failed for good after the sixth attempt, after the only attempt of a test, or
    when its channel is gone. With `claimed_until_ms`, only while the row still holds that claim,
    so that a sender whose claim was taken back cannot overwrite the new holder's outcome."""
    attempts, kind, notification_id = (
        await conn.execute(
            select(deliveries.c.attempts, notifications.c.kind, deliveries.c.notification_id)
            .select_from(deliveries.join(notifications))
            .where(deliveries.c.id == delivery_id)
        )
    ).one()
    attempts += 1
    values: dict[str, object] = {
        "attempts": attempts,
        "last_attempt_ms": now_ms,
        "claimed_until_ms": None,
        "next_attempt_ms": None,
    }
    if result.ok:
        settled = Settled("sent")
        values |= {"status": "sent", "sent_ms": now_ms, "error": None}
    else:
        values["error"] = SENTENCES[result.error or "failed"]
        # A phone Apple no longer knows, or a hub with no relay, will not take it later either.
        final = result.error in ("removed", "gone", "no_relay")
        if final or kind == "test" or attempts >= MAX_ATTEMPTS:
            settled = Settled("failed")
            values["status"] = "failed"
        else:
            settled = Settled("retry", now_ms + RETRY_DELAYS_MS[attempts])
            values |= {"status": "pending", "next_attempt_ms": settled.next_attempt_ms}
    written = await conn.execute(
        update(deliveries).where(_held(delivery_id, claimed_until_ms)).values(**values)
    )
    if not written.rowcount:
        return Settled("lost")
    if settled.status == "sent" and kind == "alert":
        await _alert_sent(conn, notification_id, delivery_id, now_ms)
    return settled


async def _alert_sent(
    conn: AsyncConnection, notification_id: int, delivery_id: int, now_ms: int
) -> None:
    """On an alert's first delivery, mark each issue it notified as alerted, once however many
    channels it reaches. The update before this holds the writer's lock, so two senders cannot
    both see theirs as the first."""
    d = deliveries.c
    earlier = await conn.execute(
        select(d.id)
        .where(d.notification_id == notification_id, d.status == "sent", d.id != delivery_id)
        .limit(1)
    )
    if earlier.first() is not None:
        return
    ni = notification_issues.c
    notified = await conn.execute(
        select(ni.issue_id)
        .where(ni.notification_id == notification_id, ni.role == "sent")
        .order_by(ni.issue_id)
    )
    rows = [
        {
            "issue_id": issue_id,
            "at_ms": now_ms,
            "type": "alert_sent",
            "detail": {"notification_id": notification_id},
        }
        for issue_id in notified.scalars()
    ]
    if rows:
        await conn.execute(insert(issue_events), rows)


def _held(delivery_id: int, claimed_until_ms: int | None) -> ColumnElement[bool]:
    held = and_(deliveries.c.id == delivery_id, deliveries.c.status == "sending")
    if claimed_until_ms is not None:
        held = and_(held, deliveries.c.claimed_until_ms == claimed_until_ms)
    return held


async def mark_logged(
    conn: AsyncConnection, delivery_id: int, now_ms: int, *, claimed_until_ms: int | None = None
) -> bool:
    """End a claimed delivery as logged by a dry run, which sent nothing; False when the claim
    was taken back meanwhile."""
    written = await conn.execute(
        update(deliveries)
        .where(_held(delivery_id, claimed_until_ms))
        .values(
            status="logged", last_attempt_ms=now_ms, claimed_until_ms=None, next_attempt_ms=None
        )
    )
    return bool(written.rowcount)


@dataclass(frozen=True)
class DeliveryRow:
    id: int
    created_ms: int
    kind: str
    title: str
    # None once the channel is removed.
    channel: str | None
    status: str
    attempts: int
    sent_ms: int | None
    error: str | None


async def recent_deliveries(conn: AsyncConnection, limit: int = 50) -> list[DeliveryRow]:
    """The latest deliveries, newest first."""
    rows = await conn.execute(
        select(
            deliveries.c.id,
            notifications.c.created_ms,
            notifications.c.kind,
            notifications.c.title,
            channels.c.name,
            deliveries.c.status,
            deliveries.c.attempts,
            deliveries.c.sent_ms,
            deliveries.c.error,
        )
        .select_from(
            deliveries.join(notifications).outerjoin(
                channels, channels.c.id == deliveries.c.channel_id
            )
        )
        .order_by(deliveries.c.id.desc())
        .limit(limit)
    )
    return [DeliveryRow(*row) for row in rows]


async def failed_deliveries_since(conn: AsyncConnection, since_ms: int) -> int:
    """How many deliveries ended as failed, their last attempt at or after `since_ms`."""
    found = await conn.execute(
        select(func.count()).where(
            deliveries.c.status == "failed", deliveries.c.last_attempt_ms >= since_ms
        )
    )
    return int(found.scalar_one())
