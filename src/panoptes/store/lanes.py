"""Each source's last hours as a lane of clock-hour cells: how many log lines it read in each, and
the strongest mark of what needed attention then. The dashboard works out the shades from the
counts in the page, and the digest email with `lane_cells` here, by one rule over the same 72
hours."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

MAX_LANE_HOURS = 72
HOUR_MS = 3_600_000

# Strongest first: an hour takes the first of these that any of its spans carries. Maintenance
# sits below what needs the owner now, so that an explained hour never hides one that does not,
# and above what is past, since it says why the hour was loud.
MARKS = ("down", "now", "maintenance", "earlier", "alerted")
# What a cell of the digest's strip can be: a shade of activity, or a mark. None, for an hour
# before the source existed, is not a value but the lack of one.
CELL_VALUES = frozenset({"0", "1", "2", "3", *MARKS})
_STRENGTH = {mark: i for i, mark in enumerate(MARKS)}
_OPENS = ("created", "returned")
_CLOSES = "resolved"


@dataclass(frozen=True)
class Span:
    start_ms: int
    end_ms: int
    mark: str


@dataclass(frozen=True)
class LaneNeed:
    reason: str
    title: str
    stream: str | None


@dataclass(frozen=True)
class Lane:
    source_id: int
    # None for an hour before the source was added, so that a newer one is not read as idle.
    events: list[int | None]
    marks: list[str | None]
    need: LaneNeed | None
    can_wait: int


@dataclass(frozen=True)
class Lanes:
    first_hour_ms: int
    hours: int
    lanes: list[Lane]


def mark_hours(first_hour_ms: int, hours: int, spans: Iterable[Span]) -> list[str | None]:
    marks: list[str | None] = [None] * hours
    for span in spans:
        # The hours that begin before the span ends and end after it begins.
        first = max(0, (span.start_ms - first_hour_ms) // HOUR_MS)
        last = min(hours - 1, (span.end_ms - first_hour_ms - 1) // HOUR_MS)
        for i in range(first, last + 1):
            held = marks[i]
            if held is None or _STRENGTH[span.mark] < _STRENGTH[held]:
                marks[i] = span.mark
    return marks


def outage_spans(events: Sequence[tuple[int, str]], now_ms: int) -> list[Span]:
    spans = []
    opened: int | None = None
    for at_ms, kind in events:
        if kind in _OPENS and opened is None:
            opened = at_ms
        elif kind == _CLOSES and opened is not None:
            spans.append(Span(opened, at_ms, "down"))
            opened = None
    if opened is not None:
        spans.append(Span(opened, now_ms, "down"))
    return spans


# The same rule as `shades()` in web/src/dashboard/lanes.tsx, which the page applies to the counts
# it is sent. It must stay the same: the digest email and the dashboard show one lane, and a host
# should not look busier in one than in the other. Integer arithmetic gives the ceiling exactly.
def shades(events: Sequence[int | None]) -> list[int | None]:
    busiest = max((v for v in events if v is not None), default=0)
    return [
        None if v is None else 0 if v <= 0 or busiest <= 0 else min(3, max(1, -(-3 * v // busiest)))
        for v in events
    ]


def lane_cells(lane: Lane) -> tuple[str | None, ...]:
    cells: list[str | None] = []
    for shade, mark in zip(shades(lane.events), lane.marks, strict=True):
        if mark is not None:
            cells.append(mark)
        else:
            cells.append(None if shade is None else str(shade))
    return tuple(cells)
