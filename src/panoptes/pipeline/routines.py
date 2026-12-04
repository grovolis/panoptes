"""A routine's schedule and its slots, shared by the search that finds routines and the pass that
judges them. Nothing here touches the database."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

DAY_MINUTES = 1440
WEEK_MINUTES = 7 * DAY_MINUTES
ALL_DAYS = 0b1111111
WEEKDAYS = 0b0011111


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

    def day_minutes(self) -> range:
        if self.period_minutes < DAY_MINUTES:
            return range(self.phase_minute, DAY_MINUTES, self.period_minutes)
        return range(self.phase_minute, self.phase_minute + 1)

    def slots(self, first: date, last: date, zone: tzinfo) -> list[int]:
        """Each slot's expected start on the days from `first` to `last`, both included, by local
        time, so that a job kept by the clock keeps its time across a change of the clocks."""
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

    def as_dict(self) -> dict[str, int]:
        return {
            "period_minutes": self.period_minutes,
            "weekdays": self.weekdays,
            "phase_minute": self.phase_minute,
            "tolerance_minutes": self.tolerance_minutes,
        }
