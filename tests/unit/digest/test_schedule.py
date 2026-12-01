from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from panoptes.digest.schedule import date_text, due_period, next_digest_ms
from panoptes.store.notify import NotificationSettings

H = 3_600_000
DAY = 24 * H


def ms(
    year: int, month: int, day: int, hour: int, minute: int, second: int = 0, zone: str = "UTC"
) -> int:
    tz = UTC if zone == "UTC" else ZoneInfo(zone)
    return int(datetime(year, month, day, hour, minute, second, tzinfo=tz).timestamp() * 1000)


def at(time: str = "08:00", zone: str = "UTC") -> NotificationSettings:
    return NotificationSettings(digest_time=time, digest_timezone=zone)


def test_due_at_the_time() -> None:
    now = ms(2027, 1, 15, 8, 0, 10)
    yesterday = ms(2027, 1, 14, 8, 0)
    assert due_period(now, at(), yesterday) == (yesterday, ms(2027, 1, 15, 8, 0))


def test_not_due_before_the_time() -> None:
    yesterday = ms(2027, 1, 14, 8, 0)
    assert due_period(ms(2027, 1, 15, 7, 59, 59), at(), yesterday) is None


def test_the_first_digest_covers_the_day_before_it() -> None:
    end = ms(2027, 1, 15, 8, 0)
    assert due_period(end + 1, at(), None) == (end - DAY, end)


def test_the_first_digest_waits_for_a_digest_time_after_the_hub_started() -> None:
    end = ms(2027, 1, 15, 8, 0)
    started = end + 10
    # The day before the hub started was watched by nobody, so it gets no digest.
    assert due_period(end + 20, at(), None, not_before_ms=started) is None
    assert due_period(end + DAY - 1, at(), None, not_before_ms=started) is None
    assert due_period(end + DAY, at(), None, not_before_ms=started) == (end, end + DAY)
    # A digest time at the very moment the hub started is not after it.
    assert due_period(end + DAY, at(), None, not_before_ms=end + DAY) is None
    # Only the first digest waits: once one exists the start no longer matters.
    assert due_period(end + DAY, at(), end, not_before_ms=end + DAY) == (end, end + DAY)


def test_one_digest_after_downtime() -> None:
    three_days_ago = ms(2027, 1, 12, 8, 0)
    end = ms(2027, 1, 15, 8, 0)
    assert due_period(ms(2027, 1, 15, 13, 0), at(), three_days_ago) == (three_days_ago, end)
    # Once it is made, nothing more is due that day.
    assert due_period(ms(2027, 1, 15, 13, 1), at(), end) is None


def test_catch_up_capped_at_seven_days() -> None:
    end = ms(2027, 1, 15, 8, 0)
    assert due_period(end + H, at(), end - 30 * DAY) == (end - 7 * DAY, end)


def test_dst_day() -> None:
    london = at("01:30", "Europe/London")
    # The clocks went forward at 01:00 GMT on 28 March 2027, so 01:30 was never shown that day,
    # and back at 01:00 GMT on 31 October 2027, when 01:30 was shown twice.
    saturday = ms(2027, 3, 27, 1, 30, zone="Europe/London")
    spring = due_period(saturday + DAY, london, saturday)
    assert spring is not None
    assert spring[1] - spring[0] == 23 * H
    assert due_period(spring[1] + 2 * H, london, spring[1]) is None
    monday = due_period(spring[1] + DAY + H, london, spring[1])
    assert monday is not None and monday[1] - monday[0] == DAY

    saturday = ms(2027, 10, 30, 1, 30, zone="Europe/London")
    autumn = due_period(saturday + 25 * H, london, saturday)
    assert autumn is not None
    assert autumn[1] - autumn[0] == 25 * H
    # The first 01:30 of that day is passed over, so there is one digest, at the second.
    assert due_period(saturday + 24 * H + 1, london, saturday) is None
    assert due_period(autumn[1] + H, london, autumn[1]) is None


def test_timezone_change_does_not_repeat() -> None:
    made = ms(2027, 7, 15, 8, 0)
    london = at("08:00", "Europe/London")
    # 08:00 in London in July is 07:00 UTC, before the digest already made today.
    assert due_period(ms(2027, 7, 15, 9, 0), london, made) is None
    assert due_period(ms(2027, 7, 16, 6, 59), london, made) is None
    assert due_period(ms(2027, 7, 16, 7, 0), london, made) == (made, ms(2027, 7, 16, 7, 0))


def test_the_date_is_in_the_digests_time_zone() -> None:
    end = ms(2027, 7, 15, 23, 30)
    assert date_text(end, "UTC") == "15 July 2027"
    assert date_text(end, "Europe/London") == "16 July 2027"


def test_the_next_digest_before_todays_time_is_todays() -> None:
    assert next_digest_ms(ms(2027, 1, 15, 7, 59, 59), at()) == ms(2027, 1, 15, 8, 0)


def test_the_next_digest_at_or_after_todays_time_is_tomorrows() -> None:
    tomorrow = ms(2027, 1, 16, 8, 0)
    assert next_digest_ms(ms(2027, 1, 15, 8, 0), at()) == tomorrow
    assert next_digest_ms(ms(2027, 1, 15, 23, 0), at()) == tomorrow


def test_the_next_digest_is_in_the_digests_time_zone() -> None:
    london = at("08:00", "Europe/London")
    # In July, when 08:00 in London is 07:00 UTC.
    assert next_digest_ms(ms(2027, 7, 15, 6, 0), london) == ms(2027, 7, 15, 7, 0)
    assert next_digest_ms(ms(2027, 7, 15, 8, 0), london) == ms(2027, 7, 16, 7, 0)


def test_the_next_digest_across_a_clock_change_keeps_its_wall_clock_time() -> None:
    london = at("08:00", "Europe/London")
    # The clocks go forward on 28 March 2027: 08:00 is 08:00 GMT on the Saturday and 07:00 UTC
    # on the Sunday.
    assert next_digest_ms(ms(2027, 3, 27, 9, 0), london) == ms(2027, 3, 28, 7, 0)
    assert next_digest_ms(ms(2027, 10, 30, 9, 0), london) == ms(2027, 10, 31, 8, 0)


def test_the_next_digest_takes_a_skipped_or_repeated_time_as_due_period_does() -> None:
    london = at("01:30", "Europe/London")
    saturday = ms(2027, 3, 27, 1, 30, zone="Europe/London")
    spring = due_period(saturday + DAY, london, saturday)
    assert spring is not None
    assert next_digest_ms(saturday, london) == spring[1]
    saturday = ms(2027, 10, 30, 1, 30, zone="Europe/London")
    autumn = due_period(saturday + 25 * H, london, saturday)
    assert autumn is not None
    # During the first 01:30 of that day, the digest is still to come at the second.
    assert next_digest_ms(saturday + 24 * H + 1, london) == autumn[1]
