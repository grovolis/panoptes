from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from panoptes.store.quiet_hours import ALL_DAYS, QuietHours, occurrence_at

LONDON = ZoneInfo("Europe/London")
MINUTE = 60_000
SUNDAY = 1 << 6


def _ms(year: int, month: int, day: int, hour: int, minute: int = 0, *, fold: int = 0) -> int:
    return int(
        datetime(year, month, day, hour, minute, tzinfo=LONDON, fold=fold).timestamp() * 1000
    )


def _utc(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp() * 1000)


def _hours(weekdays: int, start_hour: int, start_minute: int, minutes: int) -> QuietHours:
    return QuietHours(
        id=1,
        source_id=1,
        stream_id=None,
        weekdays=weekdays,
        start_minute=start_hour * 60 + start_minute,
        minutes=minutes,
        created_ms=0,
        origin="owner",
    )


def test_daily_hours_open_inside_and_closed_outside() -> None:
    hours = _hours(ALL_DAYS, 2, 0, 90)
    assert occurrence_at(hours, _ms(2026, 6, 10, 2, 0), LONDON) == _ms(2026, 6, 10, 3, 30)
    assert occurrence_at(hours, _ms(2026, 6, 10, 3, 29), LONDON) == _ms(2026, 6, 10, 3, 30)
    assert occurrence_at(hours, _ms(2026, 6, 10, 1, 59), LONDON) is None
    assert occurrence_at(hours, _ms(2026, 6, 10, 3, 30), LONDON) is None


def test_hours_crossing_midnight_open_on_the_next_day() -> None:
    hours = _hours(SUNDAY, 23, 30, 120)
    # 2026-06-14 is a Sunday.
    assert occurrence_at(hours, _ms(2026, 6, 15, 0, 45), LONDON) == _ms(2026, 6, 15, 1, 30)
    assert occurrence_at(hours, _ms(2026, 6, 14, 0, 45), LONDON) is None
    assert occurrence_at(hours, _ms(2026, 6, 14, 23, 30), LONDON) == _ms(2026, 6, 15, 1, 30)


def test_a_weekday_not_set_is_closed() -> None:
    hours = _hours(SUNDAY, 2, 0, 90)
    assert occurrence_at(hours, _ms(2026, 6, 14, 2, 30), LONDON) == _ms(2026, 6, 14, 3, 30)
    assert occurrence_at(hours, _ms(2026, 6, 15, 2, 30), LONDON) is None


def test_dst_spring_forward() -> None:
    # The clocks went forward at 01:00 on 2026-03-29, so 00:30 to 03:30 local is 120 minutes.
    hours = _hours(ALL_DAYS, 0, 30, 120)
    start = _utc(2026, 3, 29, 0, 30)
    assert start == _ms(2026, 3, 29, 0, 30)
    assert occurrence_at(hours, start, LONDON) == start + 120 * MINUTE
    assert occurrence_at(hours, start + 119 * MINUTE, LONDON) == start + 120 * MINUTE
    assert occurrence_at(hours, start + 120 * MINUTE, LONDON) is None


def test_dst_fall_back() -> None:
    # The hour from 01:00 to 02:00 happens twice on 2026-10-25; the hours open in the first.
    hours = _hours(ALL_DAYS, 1, 0, 60)
    first = _utc(2026, 10, 25, 0, 0)
    assert first == _ms(2026, 10, 25, 1, 0, fold=0)
    assert occurrence_at(hours, first, LONDON) == first + 60 * MINUTE
    assert occurrence_at(hours, first + 59 * MINUTE, LONDON) == first + 60 * MINUTE
    second = _ms(2026, 10, 25, 1, 30, fold=1)
    assert second == _utc(2026, 10, 25, 1, 30)
    assert occurrence_at(hours, second, LONDON) is None
