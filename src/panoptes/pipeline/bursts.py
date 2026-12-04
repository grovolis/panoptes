"""The bursts a stream's lines come in, which routines are found from and judged by.

A burst runs from a line that comes `GAP_MS` or more after the one before it to the last line
before the next such gap. The times are the lines' own, so a read that catches up after an
outage tells the bursts that happened meanwhile. Nothing here touches the database.
"""

from collections.abc import Iterable
from dataclasses import dataclass

GAP_MS = 20 * 60_000

# The stream as a whole, where a pattern would have its fingerprint.
WHOLE = ""


@dataclass(frozen=True)
class Burst:
    start_ms: int
    end_ms: int
    lines: int

    def joined(self, other: Burst) -> Burst:
        return Burst(
            min(self.start_ms, other.start_ms),
            max(self.end_ms, other.end_ms),
            self.lines + other.lines,
        )


class Gather:
    """A batch's bursts for each key, built line by line in the order the lines are read."""

    def __init__(self) -> None:
        self.found: dict[str, list[Burst]] = {}

    def add(self, key: str, at_ms: int) -> None:
        bursts = self.found.setdefault(key, [])
        line = Burst(at_ms, at_ms, 1)
        # A line from before the last burst's end, which a source may hand back out of order,
        # belongs to it rather than beginning one in the past.
        if bursts and at_ms < bursts[-1].end_ms + GAP_MS:
            bursts[-1] = bursts[-1].joined(line)
        else:
            bursts.append(line)


def settle(present: Burst | None, found: Iterable[Burst]) -> tuple[list[Burst], Burst | None]:
    """The bursts a batch closes, and the one left open, from the burst the stream or pattern
    had open before it (None when there was none, as after the upgrade) and the batch's own."""
    closed: list[Burst] = []
    current = present
    for burst in found:
        if current is None:
            current = burst
        elif burst.start_ms >= current.end_ms + GAP_MS:
            closed.append(current)
            current = burst
        else:
            current = current.joined(burst)
    return closed, current
