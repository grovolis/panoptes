"""The window of a stream's lines kept around the first line of an issue that begins, so that the
owner can read what happened once the source no longer has it. Nothing here touches the database.

The lines before come from the batch and, across the start of one, from the tail of the stream's
batch before, which `Tails` holds in memory for as long as the hub runs; the lines after come
from the batch and, when it ends too soon, from the start of the batches after it.
"""

from collections import deque
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass

from panoptes.pipeline.normalise import TRUNCATED
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.types import LogEvent

BEFORE = 50
AFTER = 20
LINE_BYTES = 1_024
BEFORE_BYTES = 16_384
AFTER_BYTES = 8_192
# How long after its trigger a window may still take lines from later batches.
OPEN_MS = 15 * 60_000
# A problem that keeps coming back keeps the windows of its newest beginnings.
KEEP = 3

_MS = 1_000_000

Line = tuple[int, str]


class Tails:
    """The last `BEFORE` events of each stream's latest batch, raw as read, by source and stream
    key, so that a window whose trigger is near the start of a batch still has lines before it.
    Held only in memory: a stream's tail is no more than the batch it came from held a moment
    longer."""

    def __init__(self) -> None:
        self._held: dict[Hashable, tuple[LogEvent, ...]] = {}

    def of(self, stream: Hashable) -> tuple[LogEvent, ...]:
        return self._held.get(stream, ())

    def keep(self, stream: Hashable, events: Iterable[LogEvent]) -> None:
        self._held[stream] = tuple(deque(events, maxlen=BEFORE))


@dataclass(frozen=True)
class Cut:
    lines: list[Line]
    before: int
    after: int
    last_ms: int
    # No more lines after may be added: as many as a window holds, or as many bytes.
    full: bool


@dataclass(frozen=True)
class Added:
    lines: list[Line]
    last_ms: int | None
    full: bool


def cut(
    redactor: Redactor,
    before: Sequence[LogEvent],
    trigger: LogEvent,
    after: Sequence[LogEvent],
) -> Cut:
    """The redacted window around `trigger`. Lines before it later than it, from a tail left by
    a batch now read again, are left out, and so is every line before the first with a level."""
    behind = _from_a_level([e for e in before if e.ts_ns <= trigger.ts_ns][-BEFORE:])
    ahead = list(after[:AFTER])
    redacted = _redacted(redactor, [*behind, trigger, *ahead])
    at = _ms(trigger)
    if redacted is None:
        only = _cut_line(redactor.redact(trigger.text))
        return Cut([(at, only)], 0, 0, at, full=True)
    lines = list(zip((_ms(e) for e in [*behind, trigger, *ahead]), redacted, strict=True))
    old, middle, new = lines[: len(behind)], lines[len(behind)], lines[len(behind) + 1 :]
    while old and sum(_size(t) for _, t in old) > BEFORE_BYTES:
        old.pop(0)
    kept_after, full = _fit(new, AFTER, AFTER_BYTES)
    window = [*old, middle, *kept_after]
    return Cut(
        window,
        len(old),
        len(kept_after),
        window[-1][0],
        full=full or len(kept_after) == AFTER,
    )


def more(
    redactor: Redactor,
    head: Sequence[LogEvent],
    *,
    after_ms: int,
    until_ms: int,
    room: int,
    room_bytes: int,
) -> Added:
    """What a later batch's first events add to an open window: those after its last line and
    no later than `until_ms`, redacted, within the room it has left. A head whose lines cannot be
    shown to be free of a secret that spans them adds nothing."""
    events = _from_a_level(list(head))
    redacted = _redacted(redactor, events)
    if redacted is None:
        return Added([], None, full=False)
    fresh = [
        (_ms(e), text)
        for e, text in zip(events, redacted, strict=True)
        if after_ms < _ms(e) <= until_ms
    ]
    added, full = _fit(fresh, room, room_bytes)
    return Added(added, added[-1][0] if added else None, full=full or len(added) == room)


def _from_a_level(events: list[LogEvent]) -> list[LogEvent]:
    for i, one in enumerate(events):
        if one.level is not None:
            return events[i:]
    return []


def _redacted(redactor: Redactor, events: Sequence[LogEvent]) -> list[str] | None:
    """Each event redacted and cut, or None when redacting them as one text differs from
    redacting each alone: a secret then spans events, and no line of them can be shown safely."""
    if not events:
        return []
    alone = [redactor.redact(e.text) for e in events]
    if redactor.redact("\n".join(e.text for e in events)) != "\n".join(alone):
        return None
    return [_cut_line(text) for text in alone]


def _fit(lines: list[Line], count: int, budget: int) -> tuple[list[Line], bool]:
    """The first lines that fit, and whether one was left out for want of bytes."""
    kept: list[Line] = []
    used = 0
    for line in lines[:count]:
        size = _size(line[1])
        if used + size > budget:
            return kept, True
        kept.append(line)
        used += size
    return kept, False


def _cut_line(text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= LINE_BYTES:
        return text
    room = LINE_BYTES - len(TRUNCATED.encode("utf-8"))
    return encoded[:room].decode("utf-8", errors="ignore") + TRUNCATED


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _ms(event: LogEvent) -> int:
    return event.ts_ns // _MS
