"""A routine's schedule and its slots, shared by the search that finds routines and the pass that
judges them. Nothing here touches the database."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from panoptes.pipeline.bursts import GAP_MS, Burst

DAY_MINUTES = 1440
WEEK_MINUTES = 7 * DAY_MINUTES
ALL_DAYS = 0b1111111
WEEKDAYS = 0b0011111
# The clock a schedule keeps: the digest zone's, UTC's (as most containers keep it), or either,
# while the two have kept the distance they had when it was learned, until the next change of
# the clocks tells which.
LOCAL = "local"
UTC_FRAME = "utc"
EITHER = "either"
FRAMES = (LOCAL, UTC_FRAME, EITHER)
_MIN_MS = 60_000


def local_ms(day: date, minute: int, zone: tzinfo) -> int:
    clock = time(minute // 60, minute % 60)
    return round(datetime.combine(day, clock, tzinfo=zone).timestamp() * 1000)


@dataclass(frozen=True)
class Schedule:
    period_minutes: int
    # A bit set with Monday as bit 0; a weekly routine holds one day.
    weekdays: int
    # Minutes after local midnight of the day's first slot.
    phase_minute: int
    tolerance_minutes: int
    frame: str = LOCAL
    # For `either`, how far ahead of UTC the digest zone was when the schedule was learned.
    learned_offset_minutes: int | None = None

    def zone(self, local: tzinfo) -> tzinfo:
        """The zone its slots are laid out in: UTC for a UTC schedule, else the digest zone."""
        return UTC if self.frame == UTC_FRAME else local

    def in_utc(self) -> Schedule:
        """An `either` schedule by UTC's clock, as the two clocks stood when it was learned."""
        minute = self.phase_minute - (self.learned_offset_minutes or 0)
        if self.period_minutes < DAY_MINUTES:
            return Schedule(
                self.period_minutes,
                self.weekdays,
                minute % self.period_minutes,
                self.tolerance_minutes,
                UTC_FRAME,
            )
        shift = minute // DAY_MINUTES
        weekdays = 0
        for day in range(7):
            if self.weekdays >> day & 1:
                weekdays |= 1 << ((day + shift) % 7)
        return Schedule(
            self.period_minutes,
            weekdays,
            minute % DAY_MINUTES,
            self.tolerance_minutes,
            UTC_FRAME,
        )

    def other_slot(self, slot_ms: int, local: tzinfo) -> int | None:
        """For an `either` schedule, where the slot falls by UTC's clock, when the clocks have
        changed since it was learned; None otherwise."""
        if self.frame != EITHER or self.learned_offset_minutes is None:
            return None
        offset = datetime.fromtimestamp(slot_ms / 1000, local).utcoffset() or timedelta()
        moved = round(offset.total_seconds() / 60) - self.learned_offset_minutes
        return None if moved == 0 else slot_ms + moved * _MIN_MS

    def day_minutes(self) -> range:
        if self.period_minutes < DAY_MINUTES:
            return range(self.phase_minute, DAY_MINUTES, self.period_minutes)
        return range(self.phase_minute, self.phase_minute + 1)

    def slots(self, first: date, last: date, zone: tzinfo) -> list[int]:
        """Each slot's expected start on the days from `first` to `last`, both included, by the
        clock of `zone`, so that a job kept by a clock keeps its time across a change of it."""
        found: list[int] = []
        day = first
        while day <= last:
            if self.weekdays >> day.weekday() & 1:
                found.extend(local_ms(day, minute, zone) for minute in self.day_minutes())
            day += timedelta(days=1)
        return found

    @property
    def grace_minutes(self) -> int:
        """How long after its tolerance a slot waits for its run before it is missed: a quarter
        of the period, at least 15 minutes and at most two hours."""
        return min(max(self.period_minutes // 4, 15), 120)

    def as_dict(self) -> dict[str, int | str | None]:
        return {
            "period_minutes": self.period_minutes,
            "weekdays": self.weekdays,
            "phase_minute": self.phase_minute,
            "tolerance_minutes": self.tolerance_minutes,
            "frame": self.frame,
            "learned_offset_minutes": self.learned_offset_minutes,
        }


def schedule_of(row: Any) -> Schedule:
    """A schedule from a mapping of its fields, as a proposal, a held routine or a row has them;
    one from before frames keeps the digest zone's clock. Raises KeyError, TypeError or
    ValueError for one that cannot be read."""
    frame = row.get("frame") or LOCAL
    if frame not in FRAMES:
        raise ValueError(frame)
    offset = row.get("learned_offset_minutes")
    return Schedule(
        int(row["period_minutes"]),
        int(row["weekdays"]),
        int(row["phase_minute"]),
        int(row["tolerance_minutes"]),
        frame,
        None if offset is None or frame != EITHER else int(offset),
    )


def overrun_after_ms(usual_minutes: int) -> int:
    """How long a run goes before it overruns: three times its usual length and 30 minutes more
    than it, whichever is later, and at least 15 minutes."""
    return max(3 * usual_minutes, usual_minutes + 30, 15) * _MIN_MS


@dataclass(frozen=True)
class Outcome:
    slot_ms: int
    start_ms: int | None
    end_ms: int | None
    # `ok`, `late`, `missed`, `unknown` or `running`.
    state: str


def deadline_ms(schedule: Schedule, slot_ms: int) -> int:
    """When a slot with no run is missed: its tolerance and its grace after the expected time."""
    return slot_ms + (schedule.tolerance_minutes + schedule.grace_minutes) * _MIN_MS


def ended(burst: Burst, now_ms: int) -> bool:
    return now_ms - burst.end_ms >= GAP_MS


def finished(start_ms: int, end_ms: int, slot_ms: int, s: Schedule, usual_minutes: int) -> str:
    """A run that ended: late when it began after its slot's tolerance or took more than twice
    its usual length."""
    late = start_ms > slot_ms + s.tolerance_minutes * _MIN_MS or (
        end_ms - start_ms > 2 * usual_minutes * _MIN_MS
    )
    return "late" if late else "ok"


def hit(outcome: Outcome) -> bool:
    return outcome.start_ms is not None


def judge_slot(
    s: Schedule,
    usual_minutes: int,
    slot_ms: int,
    runs: Sequence[Burst],
    now_ms: int,
    readable: Callable[[int, int], bool],
) -> Outcome:
    """A slot's outcome once its deadline has passed. `runs` holds the stream's bursts, its open
    one last; `readable` says whether its hours from one time to another were read whole with its
    host in reach, without which no run is a miss but unknown."""
    lo, hi = slot_ms - s.tolerance_minutes * _MIN_MS, deadline_ms(s, slot_ms)
    found = next((r for r in runs if lo <= r.start_ms <= hi), None)
    if found is None:
        return Outcome(slot_ms, None, None, "missed" if readable(lo, hi) else "unknown")
    if not ended(found, now_ms):
        return Outcome(slot_ms, found.start_ms, None, "running")
    state = finished(found.start_ms, found.end_ms, slot_ms, s, usual_minutes)
    return Outcome(slot_ms, found.start_ms, found.end_ms, state)


def settle_running(
    s: Schedule, usual_minutes: int, held: Outcome, runs: Sequence[Burst], now_ms: int
) -> Outcome | None:
    """A run recorded as running, once it has ended; None while it goes on."""
    found = next((r for r in runs if r.start_ms == held.start_ms), None)
    if found is None or held.start_ms is None:
        return None
    if not ended(found, now_ms):
        return None
    return Outcome(
        held.slot_ms,
        found.start_ms,
        found.end_ms,
        finished(found.start_ms, found.end_ms, held.slot_ms, s, usual_minutes),
    )
