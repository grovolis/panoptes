"""The search for routines over synthetic bursts, and the words for a schedule."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from panoptes.learning.routines import (
    History,
    Window,
    cadence,
    circular_median,
    default_name,
    search,
    search_frames,
    tolerance,
)
from panoptes.pipeline.bursts import Burst
from panoptes.pipeline.routines import ALL_DAYS, WEEKDAYS, Schedule, local_ms

LONDON = ZoneInfo("Europe/London")
TODAY = date(2026, 12, 3)
H = 3_600_000
MIN = 60_000
W = Window(LONDON, TODAY)


def history(
    runs: list[Burst], w: Window = W, away: list[tuple[int, int | None]] | None = None
) -> History:
    read = frozenset(range(w.lo_ms - H, w.hi_ms + H, H))
    return History(runs, read, away or [])


def daily(
    minute: int,
    minutes: int,
    days: int = 28,
    jitter: tuple[int, ...] = (0,),
    lines: int = 40,
    w: Window = W,
    weekdays: int = ALL_DAYS,
) -> list[Burst]:
    runs = []
    for n in range(days, 0, -1):
        day = w.today - timedelta(days=n)
        if not weekdays >> day.weekday() & 1:
            continue
        start = local_ms(day, minute, w.zone) + jitter[n % len(jitter)] * MIN
        runs.append(Burst(start, start + minutes * MIN, lines))
    return runs


def test_a_backup_every_evening_is_found_with_its_length() -> None:
    found = search(history(daily(19 * 60 + 10, 40, jitter=(0, 2, -3, 1))), W)
    assert found is not None
    s = found.schedule
    assert (s.period_minutes, s.weekdays, s.phase_minute) == (1440, ALL_DAYS, 19 * 60 + 10)
    assert s.tolerance_minutes == 5
    assert (found.hits, found.judged) == (14, 14)
    assert found.usual_minutes == 40
    assert cadence(s) == "every evening at 19:10"


def test_a_job_that_drifts_is_found_at_about_its_time() -> None:
    found = search(history(daily(19 * 60 + 10, 40, jitter=(0, 6, -7, 4, -5))), W)
    assert found is not None
    assert found.schedule.tolerance_minutes > 5
    assert cadence(found.schedule) == "every evening at about 19:10"


def test_an_hourly_job_is_found_from_three_days() -> None:
    runs = []
    first = local_ms(TODAY - timedelta(days=4), 0, LONDON)
    for hour in range(4 * 24):
        start = first + hour * H + 5 * MIN
        runs.append(Burst(start, start + 2 * MIN, 60))
    found = search(history(runs), W)
    assert found is not None
    assert (found.schedule.period_minutes, found.schedule.phase_minute) == (60, 5)
    assert cadence(found.schedule) == "every hour"


def test_two_days_of_an_hourly_job_are_not_enough() -> None:
    first = local_ms(TODAY - timedelta(days=2), 0, LONDON)
    runs = [Burst(first + h * H, first + h * H + MIN, 5) for h in range(48)]
    assert search(history(runs), W) is None


def test_a_job_every_six_hours() -> None:
    runs = []
    for n in range(14, 0, -1):
        day = TODAY - timedelta(days=n)
        for minute in (15, 6 * 60 + 15, 12 * 60 + 15, 18 * 60 + 15):
            start = local_ms(day, minute, LONDON)
            runs.append(Burst(start, start + 10 * MIN, 30))
    found = search(history(runs), W)
    assert found is not None
    assert (found.schedule.period_minutes, found.schedule.phase_minute) == (360, 15)
    assert cadence(found.schedule) == "every 6 hours"


def test_a_weekday_job() -> None:
    found = search(history(daily(7 * 60, 3, weekdays=WEEKDAYS)), W)
    assert found is not None
    assert (found.schedule.period_minutes, found.schedule.weekdays) == (1440, WEEKDAYS)
    assert cadence(found.schedule) == "every weekday at 07:00"


def test_a_weekday_job_that_ran_on_a_weekend_is_not_one() -> None:
    runs = daily(7 * 60, 3, weekdays=WEEKDAYS)
    saturday = TODAY - timedelta(days=5)
    assert saturday.weekday() == 5
    start = local_ms(saturday, 7 * 60, LONDON)
    assert search(history([*runs, Burst(start, start + MIN, 3)]), W) is None


def test_a_weekly_job() -> None:
    runs = []
    for n in range(28, 0, -1):
        day = TODAY - timedelta(days=n)
        if day.weekday() == 2:
            start = local_ms(day, 11 * 60, LONDON)
            runs.append(Burst(start, start + 4 * MIN, 12))
    found = search(history(runs), W)
    assert found is not None
    assert (found.schedule.period_minutes, found.schedule.weekdays) == (10080, 1 << 2)
    assert cadence(found.schedule) == "Wednesdays at 11:00"


def test_chatter_is_no_schedule() -> None:
    runs = []
    start = W.lo_ms
    n = 0
    while start < W.hi_ms:
        runs.append(Burst(start, start + MIN, 3))
        n += 1
        start += (37 + (n * 53) % 300) * MIN
    assert search(history(runs), W) is None


def test_a_stream_that_logs_between_runs_is_not_a_routine() -> None:
    runs = daily(19 * 60 + 10, 40)
    noise = [
        Burst(
            local_ms(TODAY - timedelta(days=n), 10 * 60, LONDON),
            local_ms(TODAY - timedelta(days=n), 10 * 60, LONDON) + H,
            400,
        )
        for n in (3, 9)
    ]
    assert search(history(sorted([*runs, *noise], key=lambda b: b.start_ms)), W) is None


def test_a_slot_over_an_outage_is_not_judged() -> None:
    runs = daily(19 * 60 + 10, 40)
    away_from = local_ms(TODAY - timedelta(days=5), 12 * 60, LONDON)
    away_to = local_ms(TODAY - timedelta(days=2), 12 * 60, LONDON)
    kept = [r for r in runs if not away_from <= r.start_ms <= away_to]
    found = search(history(kept, away=[(away_from, away_to)]), W)
    assert found is not None
    # Three evenings fell inside the outage and count neither way.
    assert (found.hits, found.judged) == (11, 11)


def test_a_slot_whose_hours_were_not_read_whole_is_not_judged() -> None:
    runs = daily(19 * 60 + 10, 40)
    gap = local_ms(TODAY - timedelta(days=3), 19 * 60, LONDON)
    h = history([r for r in runs if not gap <= r.start_ms < gap + H])
    h = History(h.runs, h.read - {gap}, h.away)
    found = search(h, W)
    assert found is not None
    assert found.judged == 13


def test_a_job_kept_by_the_clock_keeps_its_time_across_a_change_of_the_clocks() -> None:
    w = Window(LONDON, date(2026, 11, 5))
    runs = daily(3 * 60 + 30, 1, w=w)
    # The clocks went back on 25 October, so the runs' UTC times moved by an hour.
    before = [r for r in runs if r.start_ms < local_ms(date(2026, 10, 25), 0, LONDON)]
    after = [r for r in runs if r.start_ms > local_ms(date(2026, 10, 26), 0, LONDON)]
    assert (before[-1].start_ms - after[0].start_ms) % (24 * H) != 0
    found = search(history(runs, w=w), w)
    assert found is not None
    assert (found.schedule.phase_minute, found.schedule.tolerance_minutes) == (210, 5)
    assert found.hits == 14
    assert cadence(found.schedule) == "every night at 03:30"


def test_a_job_that_moved_fits_neither_time() -> None:
    runs = daily(19 * 60 + 10, 40, days=28)
    moved = [
        Burst(r.start_ms + 4 * H, r.end_ms + 4 * H, r.lines) if i >= 14 else r
        for i, r in enumerate(runs)
    ]
    assert search(history(moved), W) is None


@pytest.mark.parametrize(
    ("schedule", "words"),
    [
        (Schedule(60, ALL_DAYS, 5, 2), "every hour"),
        (Schedule(360, ALL_DAYS, 15, 2), "every 6 hours"),
        (Schedule(1440, ALL_DAYS, 19 * 60 + 10, 10), "every evening at about 19:10"),
        (Schedule(1440, ALL_DAYS, 3 * 60 + 30, 5), "every night at 03:30"),
        (Schedule(1440, ALL_DAYS, 22 * 60, 5), "every night at 22:00"),
        (Schedule(1440, ALL_DAYS, 7 * 60, 5), "every morning at 07:00"),
        (Schedule(1440, ALL_DAYS, 16 * 60, 5), "every afternoon at 16:00"),
        (Schedule(1440, WEEKDAYS, 7 * 60, 5), "every weekday at 07:00"),
        (Schedule(10080, 1 << 2, 11 * 60, 5), "Wednesdays at 11:00"),
    ],
)
def test_cadence_words(schedule: Schedule, words: str) -> None:
    assert cadence(schedule) == words


def test_the_circular_median_wraps_round_midnight() -> None:
    assert circular_median([1435, 1438, 2, 5, 7], 1440) == 2
    assert circular_median([58, 59, 1, 2], 60) in (59, 1)


def test_tolerance_bounds() -> None:
    assert tolerance([0, 0, 0], 1440) == 5
    assert tolerance([4, 5, 6], 1440) == 15
    assert tolerance([30, 40], 1440) == 30
    assert tolerance([0], 60) == 2
    assert tolerance([3, 3], 60) == 10


def test_default_name() -> None:
    assert default_name("backup") == "Backup"
    assert default_name("") == ""


def test_window() -> None:
    assert W.first == date(2026, 11, 5)
    assert datetime.fromtimestamp(W.hi_ms / 1000, LONDON).date() == TODAY


UTC_ZONE = ZoneInfo("UTC")


def both(runs: list[Burst], today: date) -> History:
    w = Window(LONDON, today)
    return History(runs, frozenset(range(w.lo_ms - 2 * H, w.hi_ms + 2 * H, H)), [])


def noon(day: date) -> int:
    return local_ms(day, 12 * 60, LONDON)


def test_a_job_kept_in_utc_learned_in_summer_could_keep_either_clock() -> None:
    today = date(2026, 8, 20)
    runs = daily(2 * 60, 30, w=Window(UTC_ZONE, today))
    found = search_frames(both(runs, today), noon(today), LONDON)
    assert found is not None
    s = found.schedule
    assert (s.frame, s.phase_minute, s.learned_offset_minutes) == ("either", 3 * 60, 60)
    assert s.in_utc() == Schedule(1440, ALL_DAYS, 2 * 60, s.tolerance_minutes, "utc")
    assert cadence(s) == "every night at 03:00"


def test_a_job_kept_in_utc_across_a_change_of_the_clocks_keeps_utc() -> None:
    today = date(2026, 11, 5)
    runs = daily(2 * 60, 30, w=Window(UTC_ZONE, today))
    found = search_frames(both(runs, today), noon(today), LONDON)
    assert found is not None
    s = found.schedule
    assert (s.frame, s.phase_minute, s.learned_offset_minutes) == ("utc", 2 * 60, None)
    assert found.hits == 14
    assert cadence(s) == "every night at 02:00 UTC"


def test_a_job_kept_by_the_zones_clock_across_a_change_keeps_the_zones() -> None:
    today = date(2026, 11, 5)
    runs = daily(3 * 60 + 30, 1, w=Window(LONDON, today))
    found = search_frames(both(runs, today), noon(today), LONDON)
    assert found is not None
    assert (found.schedule.frame, found.schedule.phase_minute) == ("local", 210)


def test_a_zone_that_never_changes_its_clocks_keeps_its_own() -> None:
    tokyo = ZoneInfo("Asia/Tokyo")
    today = date(2026, 8, 20)
    w = Window(tokyo, today)
    runs = daily(2 * 60, 30, w=w)
    found = search_frames(history(runs, w=w), local_ms(today, 12 * 60, tokyo), tokyo)
    assert found is not None
    assert found.schedule.frame == "local"


def test_a_weekly_schedule_by_utcs_clock_may_fall_on_the_day_before() -> None:
    monday_early = Schedule(10080, 1 << 0, 30, 5, "either", 60)
    assert monday_early.in_utc() == Schedule(10080, 1 << 6, 23 * 60 + 30, 5, "utc")


def test_a_service_with_a_nightly_gap_is_not_a_routine() -> None:
    # It logs all day and stops for half an hour at 02:00 for a backup, so each burst begins at
    # 02:30 and runs until the next night: a schedule of its gaps, not of a job.
    assert search(history(daily(2 * 60 + 30, 1410)), W) is None
    # A job that takes up to half its period is still one.
    assert search(history(daily(2 * 60 + 30, 720)), W) is not None
