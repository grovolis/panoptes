"""When the digest is due, and the period it covers.

The digest time is a time of day in the digest's time zone. On the day the clocks change, a time
they skip is taken at the offset after the change and a time they show twice at its second
showing, so that whatever the time, the period ending that day is as long as the day was: 23 or
25 hours. Only the latest time that has passed is ever due, and only when no digest ends there or
later, so that a hub that was down makes one digest when it is back and a time zone moved west
of today's digest does not make a second one today. The first digest ever waits for a digest time
after the hub started, so that a fresh hub does not report on a day nobody watched.
"""

import functools
import os
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from panoptes.store.notify import NotificationSettings

_DAY_MS = 86_400_000
# The furthest back a digest reaches after the hub was down for days.
MAX_CATCH_UP_MS = 7 * _DAY_MS
_LOCALTIME = "/etc/localtime"
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


@functools.cache
def _system_zone() -> tzinfo:
    # The zone's rules rather than the offset it has now, so that the digest keeps its local
    # time across a change of the clocks.
    name = os.environ.get("TZ", "").lstrip(":")
    if name:
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError, ValueError:
            pass
    try:
        with open(_LOCALTIME, "rb") as file:
            return ZoneInfo.from_file(file)
    except OSError, ValueError:
        return UTC


def digest_zone(name: str) -> tzinfo:
    """The digest's time zone: the one named, or the server's own for an empty name."""
    return ZoneInfo(name) if name else _system_zone()


def date_text(ms: int, zone_name: str) -> str:
    """The day an instant falls on in the digest's time zone, as `16 November 2026`."""
    day = datetime.fromtimestamp(ms / 1000, digest_zone(zone_name))
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def _instant(day: date, at: time, zone: tzinfo) -> int:
    local = datetime.combine(day, at, tzinfo=zone).replace(fold=1)
    return int(local.timestamp() * 1000)


def _digest_time(settings: NotificationSettings) -> time:
    hours, minutes = (int(part) for part in settings.digest_time.split(":"))
    return time(hours, minutes)


def next_digest_ms(now_ms: int, settings: NotificationSettings) -> int:
    """The first digest time after `now_ms`, taken on a day the clocks change as `due_period`
    takes it."""
    zone = digest_zone(settings.digest_timezone)
    at = _digest_time(settings)
    day = datetime.fromtimestamp(now_ms / 1000, zone).date()
    end = _instant(day, at, zone)
    while end <= now_ms:
        day += timedelta(days=1)
        end = _instant(day, at, zone)
    return end


def due_period(
    now_ms: int,
    settings: NotificationSettings,
    last_end_ms: int | None,
    *,
    not_before_ms: int | None = None,
) -> tuple[int, int] | None:
    """The period of the digest due at `now_ms`, from its start to its end, or None when the
    latest digest time at or before now already has a digest ending there or later, or, with
    no digest yet, is not after `not_before_ms`."""
    zone = digest_zone(settings.digest_timezone)
    at = _digest_time(settings)
    day = datetime.fromtimestamp(now_ms / 1000, zone).date() + timedelta(days=1)
    end = _instant(day, at, zone)
    while end > now_ms:
        day -= timedelta(days=1)
        end = _instant(day, at, zone)
    if last_end_ms is not None and last_end_ms >= end:
        return None
    if last_end_ms is None:
        if not_before_ms is not None and end <= not_before_ms:
            return None
        return end - _DAY_MS, end
    return max(last_end_ms, end - MAX_CATCH_UP_MS), end
