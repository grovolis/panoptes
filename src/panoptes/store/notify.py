"""The notification settings, in one `settings` row, and the channels notifications go to.

A channel's address is a secret: it is sealed under `channel_url.<id>` and only ever opened to
send. The channel's row holds what may be shown.
"""

import functools
import json
import zoneinfo
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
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
from sqlalchemy import Text, cast, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox
from panoptes.db.schema import channels, secrets, settings
from panoptes.pipeline.redact import Redactor
from panoptes.store.secrets import delete_secret, get_secret, put_secret
from panoptes.store.settings import InvalidSettings, set_setting, warn_once

ROW = "notifications"
KINDS = ("email", "pushover", "apprise")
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
    try:
        checked = NotificationSettings.model_validate(merged)
    except ValidationError as error:
        # Pydantic's own messages are never used, since they may carry the value.
        problems |= {
            str(item["loc"][0]): _SENTENCES[str(item["loc"][0])] for item in error.errors()
        }
    if problems:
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
    url: str,
    now_ms: int,
    enabled: bool = True,
) -> Channel:
    """Add a channel and seal its address. The address must have passed `check_url`."""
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
                created_ms=now_ms,
            )
        )
    except IntegrityError:
        # Another request took the name meanwhile.
        raise InvalidSettings({"name": NAME_TAKEN}) from None
    channel_id = int(result.scalar_one())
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
    have passed `check_url`."""
    if await get_channel(conn, channel_id) is None:
        return False
    await put_secret(conn, box, secret_name(channel_id), url, now_ms)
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
