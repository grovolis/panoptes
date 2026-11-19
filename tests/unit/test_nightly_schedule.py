"""When the nightly step is due: the first tick at or after 03:30, once a day."""

from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

import pytest

from panoptes.nightly import due_day

LONDON = ZoneInfo("Europe/London")
ZONES = pytest.mark.parametrize("zone", [LONDON, UTC], ids=["london", "utc"])


def ms(day: date, hour: int, minute: int, zone: tzinfo) -> int:
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone).timestamp() * 1000)


@ZONES
def test_waits_for_half_past_three(zone: tzinfo) -> None:
    today = date(2026, 11, 19)
    assert due_day(ms(today, 2, 0, zone), zone, None) is None
    assert due_day(ms(today, 3, 29, zone), zone, None) is None
    assert due_day(ms(today, 3, 30, zone), zone, None) == today


@ZONES
def test_runs_once_a_day(zone: tzinfo) -> None:
    today = date(2026, 11, 19)
    assert due_day(ms(today, 15, 0, zone), zone, today) is None
    assert due_day(ms(today, 15, 0, zone), zone, today - timedelta(days=1)) == today


@ZONES
def test_catches_up_after_downtime(zone: tzinfo) -> None:
    today = date(2026, 11, 19)
    # A single day, never the ones that were missed.
    assert due_day(ms(today, 15, 0, zone), zone, today - timedelta(days=2)) == today


@ZONES
@pytest.mark.parametrize("change", [date(2026, 10, 25), date(2026, 3, 29)])
def test_clock_change_days(zone: tzinfo, change: date) -> None:
    start = ms(change, 0, 0, zone)
    ran: list[tuple[date, time]] = []
    last: date | None = change - timedelta(days=1)
    for tick in range(start, start + 6 * 3_600_000 + 1, 30_000):
        day = due_day(tick, zone, last)
        if day is not None:
            ran.append((day, datetime.fromtimestamp(tick / 1000, zone).time()))
            last = day
    assert [day for day, _ in ran] == [change]
    # No tick before 03:30 on the local clock, whichever way it moved that night.
    assert ran[0][1] >= time(3, 30)
