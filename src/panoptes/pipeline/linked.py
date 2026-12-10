"""Which changes are linked to an issue: those recorded in the hours before it began on its own
stream, on its host, or on a host its lines name, the nearest first. A fixed rule with no
database or clock, so that every case of it can be tested; nothing here says a change caused
the issue, only that it came shortly before it."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

LOOKBACK_MS = 2 * 60 * 60_000
MAX_LINKED = 3
# Changes to what runs, and a host coming back after it could not be read. A checkpoint read
# again and a pin are not changes to what runs.
KINDS = frozenset({"image_changed", "updated", "created", "host_back"})

Relation = Literal["stream", "host", "named"]
_RANK: dict[Relation, int] = {"stream": 0, "host": 1, "named": 2}


@dataclass(frozen=True)
class Seen:
    """A change as recorded: on a stream, or, with no stream, on a host as a whole."""

    at_ms: int
    kind: str
    source_id: int
    stream_id: int | None
    detail: Mapping[str, str]


@dataclass(frozen=True)
class Linked:
    change: Seen
    relation: Relation


def linked(
    onset_ms: int,
    source_id: int,
    stream_id: int | None,
    *,
    named: Collection[int],
    seen: Iterable[Seen],
) -> list[Linked]:
    """The changes linked to an issue of `source_id` (and `stream_id`, unless it is about the
    host as a whole) that began at `onset_ms` and whose lines name the hosts `named`."""
    found: list[Linked] = []
    for change in seen:
        if change.kind not in KINDS or not onset_ms - LOOKBACK_MS <= change.at_ms <= onset_ms:
            continue
        relation = _relation(change, source_id, stream_id, named)
        if relation is not None:
            found.append(Linked(change, relation))
    found.sort(key=lambda one: (_RANK[one.relation], onset_ms - one.change.at_ms))
    return found[:MAX_LINKED]


def _relation(
    change: Seen, source_id: int, stream_id: int | None, named: Collection[int]
) -> Relation | None:
    if change.source_id == source_id:
        if stream_id is not None and change.stream_id == stream_id:
            return "stream"
        return "host"
    if change.source_id in named:
        return "named"
    return None
