"""Whether a stream is logging far more than it usually does, and which of its patterns grew. A
fixed rule with no database or clock, so that every case of it can be tested. A spike is only
ever shown: it raises no issue and sends no alert.
"""

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# A week of hours read whole, of which three days must be known before anything is judged.
USUAL_HOURS = 7 * 24
MIN_HOURS = 3 * 24
TIMES_MEDIAN = 10
# Three times the week's busiest hour, so that a job that bursts at the same hour every night,
# whose burst is that busiest hour, is not a spike when it runs as usual.
TIMES_PEAK = 3
MIN_LINES = 500
TOP = 3


@dataclass(frozen=True)
class Spiking:
    lines: int
    # The median of the usual hours, and how many times it the hour holds (as against one line
    # an hour when the median is none).
    usual: int
    times_usual: int


@dataclass(frozen=True)
class Grew:
    fingerprint: str
    count: int
    # How many times its usual hourly rate, when it had one.
    times_usual: int | None
    example: str


def judge(lines: int, usual_hours: Sequence[int]) -> Spiking | None:
    """`lines` logged in the hour so far, against the events of each of the stream's hours read
    whole in the week before it."""
    if len(usual_hours) < MIN_HOURS:
        return None
    median = statistics.median(usual_hours)
    peak = max(usual_hours)
    if lines < MIN_LINES or lines < TIMES_MEDIAN * median or lines < TIMES_PEAK * peak:
        return None
    return Spiking(lines, round(median), lines // max(1, round(median)))


def grew(
    counts: Mapping[str, int],
    *,
    usual_per_hour: Mapping[str, float],
    examples: Mapping[str, str],
) -> list[Grew]:
    """The patterns most counted in the hour, `TOP` of them, each with how many times its usual
    hourly rate it came at when it had one, and an example line."""
    most = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:TOP]
    found: list[Grew] = []
    for fingerprint, count in most:
        rate = usual_per_hour.get(fingerprint)
        times = None if not rate else round(count / rate)
        found.append(Grew(fingerprint, count, times, examples.get(fingerprint, "")))
    return found
