"""Which issues began together and are told as one story: a fixed rule over the times issues
began and the hosts they name, with no database and no clock, so that every case of it can be
tested. The model never decides it; it only words a story once the rule has told it."""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

MIN_MS = 60_000
# Issues begin when their first line is logged, which can trail what caused them by minutes, so
# this is wider than the two minutes a maintenance window groups Docker's exact restarts by.
TOGETHER_MS = 5 * MIN_MS
LATE_MS = 60 * MIN_MS
# A member counts as still going for a late one while it was seen this long before its onset.
GOING_MS = 15 * MIN_MS
# Seen again after this long without being seen, an issue that never resolved begins again.
BEGINS_AGAIN_MS = 2 * 60 * MIN_MS
# What an issue that begins is judged against, and what the first pass after the upgrade judges.
LOOKBACK_MS = 24 * 60 * MIN_MS
# Shorter names would match ordinary words, and a name of digits matches any count or port.
MIN_NAME_CHARS = 3
# A story's lanes are drawn for this many members, the rest counted.
LANES = 8

JoinedBy = Literal["together", "names", "late"]


@dataclass(frozen=True)
class Began:
    """An issue at the onset it is judged by, with the hosts it names and, for one already
    judged, its story for that onset."""

    issue_id: int
    source_id: int
    onset_ms: int
    names: frozenset[int]
    story_id: int | None = None


@dataclass(frozen=True)
class Member:
    issue_id: int
    source_id: int
    # Seen in the GOING_MS before the onset of the issue being judged.
    going: bool


@dataclass(frozen=True)
class Story:
    id: int
    began_ms: int
    members: tuple[Member, ...]


@dataclass(frozen=True)
class Join:
    """Join `story_id`, or, when it is None, form a story with the issue `partner`, which is in
    none. `named` is the host the words say the members name, if any."""

    story_id: int | None
    partner: int | None
    joined_by: JoinedBy
    named: int | None


def _usable(name: str) -> bool:
    return len(name) >= MIN_NAME_CHARS and not name.isdigit()


def names_in(texts: Iterable[str], hosts: Mapping[int, str]) -> set[int]:
    """The hosts, by id, whose names appear in `texts` as a whole word, case aside: no letter,
    digit, `-` or `_` directly before or after, though a `.` may follow, as in `db-1.lan`."""
    usable = {host: name for host, name in hosts.items() if _usable(name)}
    if not usable:
        return set()
    joined = "\n".join(texts).lower()
    found = set()
    for host, name in usable.items():
        pattern = rf"(?<![a-z0-9_\-]){re.escape(name.lower())}(?![a-z0-9_\-])"
        if re.search(pattern, joined):
            found.add(host)
    return found


def begins_again(last_seen_ms: int, first_line_ms: int, *, flapping: bool) -> bool:
    """Whether an issue that never resolved begins again when seen at `first_line_ms`. A flapping
    issue would join a story each time it came back, so it never does."""
    return not flapping and first_line_ms - last_seen_ms >= BEGINS_AGAIN_MS


def _link(new: Began, other: Began) -> tuple[JoinedBy, int | None] | None:
    common = new.names & other.names
    shared = min(common) if common else None
    if new.source_id == other.source_id:
        return "together", shared
    if other.source_id in new.names:
        return "names", other.source_id
    if new.source_id in other.names:
        return "names", new.source_id
    if shared is not None:
        return "names", shared
    return None


def judge(new: Began, others: Sequence[Began], stories: Sequence[Story]) -> Join | None:
    """What the rule makes of `new`: the story it joins, the issue it forms one with, or None.
    `others` are the issues that began around it, `stories` those that might take it late."""
    by_id = {s.id: s for s in stories}
    told: list[tuple[int, int, Join]] = []
    free: list[tuple[int, int, Join]] = []
    for other in others:
        if other.issue_id == new.issue_id or abs(other.onset_ms - new.onset_ms) > TOGETHER_MS:
            continue
        link = _link(new, other)
        if link is None:
            continue
        joined_by, named = link
        found = by_id.get(other.story_id) if other.story_id is not None else None
        if found is not None:
            told.append((found.began_ms, found.id, Join(found.id, None, joined_by, named)))
        elif other.story_id is None:
            free.append(
                (other.onset_ms, other.issue_id, Join(None, other.issue_id, joined_by, named))
            )
    reach = {new.source_id} | new.names
    for candidate in stories:
        if not 0 <= new.onset_ms - candidate.began_ms <= LATE_MS:
            continue
        if sum(m.going for m in candidate.members if m.issue_id != new.issue_id) < 2:
            continue
        hosts = {m.source_id for m in candidate.members}
        if not hosts & reach:
            continue
        named = None if new.source_id in hosts else min(hosts & new.names)
        told.append((candidate.began_ms, candidate.id, Join(candidate.id, None, "late", named)))
    if told:
        return min(told, key=lambda found: (found[0], found[1]))[2]
    if free:
        return min(free, key=lambda found: (found[0], found[1]))[2]
    return None


def _listed(names: Sequence[str]) -> str:
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def story_title(members: int, hosts: Sequence[str]) -> str:
    """The hub's own title, shown until a model words the story and whenever none does."""
    return f"{members} issues began together on {_listed(hosts)}"
