"""Judging a routine's slots: ran, late, missed, unknown, running, and a run that ended."""

from panoptes.pipeline.bursts import GAP_MS, Burst
from panoptes.pipeline.routines import (
    ALL_DAYS,
    Outcome,
    Schedule,
    deadline_ms,
    judge_slot,
    overrun_after_ms,
    settle_running,
)

MIN = 60_000
SLOT = 1_796_325_000_000
DAILY = Schedule(1440, ALL_DAYS, 19 * 60 + 10, 10)
HOURLY = Schedule(60, ALL_DAYS, 0, 2)


def readable(_start: int, _end: int) -> bool:
    return True


def unread(_start: int, _end: int) -> bool:
    return False


def test_grace_is_a_quarter_of_the_period_within_bounds() -> None:
    assert DAILY.grace_minutes == 120
    assert HOURLY.grace_minutes == 15
    assert Schedule(360, ALL_DAYS, 0, 2).grace_minutes == 90
    # A backup expected at about 19:10 is missed at about 21:20.
    assert deadline_ms(DAILY, SLOT) == SLOT + 130 * MIN


def test_an_overrun_is_three_times_usual_and_half_an_hour_more() -> None:
    assert overrun_after_ms(40) == 120 * MIN
    assert overrun_after_ms(5) == 35 * MIN
    assert overrun_after_ms(0) == 30 * MIN


def test_a_run_within_the_tolerance_is_ok() -> None:
    runs = [Burst(SLOT + 3 * MIN, SLOT + 40 * MIN, 200)]
    now = SLOT + 200 * MIN
    assert judge_slot(DAILY, 40, SLOT, runs, now, readable) == Outcome(
        SLOT, SLOT + 3 * MIN, SLOT + 40 * MIN, "ok"
    )


def test_a_run_after_the_tolerance_or_twice_as_long_is_late() -> None:
    now = SLOT + 400 * MIN
    after = [Burst(SLOT + 30 * MIN, SLOT + 60 * MIN, 9)]
    assert judge_slot(DAILY, 40, SLOT, after, now, readable).state == "late"
    long = [Burst(SLOT, SLOT + 81 * MIN, 9)]
    assert judge_slot(DAILY, 40, SLOT, long, now, readable).state == "late"


def test_no_run_is_missed_only_where_the_hours_were_read() -> None:
    now = SLOT + 200 * MIN
    assert judge_slot(DAILY, 40, SLOT, [], now, readable) == Outcome(SLOT, None, None, "missed")
    assert judge_slot(DAILY, 40, SLOT, [], now, unread).state == "unknown"


def test_a_run_whose_last_line_is_within_the_gap_is_running() -> None:
    now = SLOT + 217 * MIN
    runs = [Burst(SLOT, now - 9 * MIN, 6000)]
    assert judge_slot(DAILY, 40, SLOT, runs, now, readable) == Outcome(SLOT, SLOT, None, "running")


def test_a_running_run_settles_once_its_gap_has_passed() -> None:
    held = Outcome(SLOT, SLOT, None, "running")
    going = [Burst(SLOT, SLOT + 50 * MIN, 300)]
    assert settle_running(DAILY, 40, held, going, SLOT + 50 * MIN + GAP_MS - 1) is None
    assert settle_running(DAILY, 40, held, going, SLOT + 50 * MIN + GAP_MS) == Outcome(
        SLOT, SLOT, SLOT + 50 * MIN, "ok"
    )
    long = [Burst(SLOT, SLOT + 220 * MIN, 9000)]
    done = settle_running(DAILY, 40, held, long, SLOT + 300 * MIN)
    assert done is not None and done.state == "late"


def test_a_run_found_in_a_backlog_counts() -> None:
    # Read only now, hours after; the hours of the slot were never marked read whole.
    runs = [Burst(SLOT + MIN, SLOT + 2 * MIN, 60)]
    found = judge_slot(HOURLY, 2, SLOT, runs, SLOT + 10 * 60 * MIN, unread)
    assert found.state == "ok"
