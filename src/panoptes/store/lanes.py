"""Each source's last hours as a lane of clock-hour cells: how many log lines it read in each, and
the strongest mark of what needed attention then. The page works out the shades from the counts."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

MAX_LANE_HOURS = 72
HOUR_MS = 3_600_000

# Strongest first: an hour takes the first of these that any of its spans carries. Maintenance
# sits below what needs the owner now, so that an explained hour never hides one that does not,
# and above what is past, since it says why the hour was loud.
MARKS = ("down", "now", "maintenance", "earlier", "alerted")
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
