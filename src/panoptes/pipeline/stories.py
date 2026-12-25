"""Which issues began together and are told as one story: a fixed rule over the times issues
began and the hosts they name, with no database and no clock, so that every case of it can be
tested. The model never decides it; it only words a story once the rule has told it."""

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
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

# `drop` is never judged here: `store/drops.py` gathers what a drop of the network set off.
JoinedBy = Literal["together", "names", "depends", "late", "drop"]
# Pairs of hosts, (dependent, depended on), as the owner set them or accepted them.
Depends = Collection[tuple[int, int]]
CauseBy = Literal["unreachable", "depended_on", "named", "changed", "first"]
# What ties the member a story most likely began with to another member, and so lets the story
# claim a cause: its container stopped before errors on the same stream, a host the owner said
# depends on its host, another host naming its host, another stream's lines naming its stream,
# or a host, device or entity it names that another names too.
EvidenceBy = Literal["restart", "depends", "names", "chain", "entity"]
# A story with evidence is told as caused, and one without as related: its issues began together
# and nothing more is known.
Link = Literal["caused", "related"]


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


_BEFORE = r"(?<![a-z0-9_\-])"
_AFTER = r"(?![a-z0-9_\-])"
_WORD = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")


@dataclass(frozen=True)
class HostNames:
    """The usable names of the hosts as one pattern, compiled once for every text judged."""

    # Zero-width, so that it finds a name at every place one begins, overlapping or not.
    pattern: re.Pattern[str] | None
    hosts: Mapping[str, frozenset[int]]
    # The shorter names a match of a longer one also is, as `db-1` is of `db-1.lan`: the
    # pattern takes one name at each place, the longest first.
    within: Mapping[str, tuple[str, ...]]


def host_names(hosts: Mapping[int, str]) -> HostNames:
    by_name: dict[str, set[int]] = {}
    for host, name in hosts.items():
        if _usable(name):
            by_name.setdefault(name.lower(), set()).add(host)
    if not by_name:
        return HostNames(None, {}, {})
    names = sorted(by_name, key=lambda n: (-len(n), n))
    alternation = "|".join(re.escape(name) for name in names)
    within = {
        name: tuple(
            other
            for other in names
            if len(other) < len(name) and name.startswith(other) and name[len(other)] not in _WORD
        )
        for name in names
    }
    return HostNames(
        re.compile(rf"{_BEFORE}(?=({alternation}){_AFTER})"),
        {name: frozenset(ids) for name, ids in by_name.items()},
        within,
    )


def names_in(texts: Iterable[str], hosts: Mapping[int, str] | HostNames) -> set[int]:
    """The hosts, by id, whose names appear in `texts` as a whole word, case aside: no letter,
    digit, `-` or `_` directly before or after, though a `.` may follow, as in `db-1.lan`."""
    found_names = hosts if isinstance(hosts, HostNames) else host_names(hosts)
    if found_names.pattern is None:
        return set()
    joined = "\n".join(texts).lower()
    seen: set[str] = set()
    for match in found_names.pattern.finditer(joined):
        name = match.group(1)
        seen.add(name)
        seen.update(found_names.within[name])
    return {host for name in seen for host in found_names.hosts[name]}


def begins_again(last_seen_ms: int, first_line_ms: int, *, flapping: bool) -> bool:
    """Whether an issue that never resolved begins again when seen at `first_line_ms`. A flapping
    issue would join a story each time it came back, so it never does."""
    return not flapping and first_line_ms - last_seen_ms >= BEGINS_AGAIN_MS


def _link(new: Began, other: Began, depends: Depends) -> tuple[JoinedBy, int | None] | None:
    common = new.names & other.names
    shared = min(common) if common else None
    if new.source_id == other.source_id:
        return "together", shared
    # The owner's knowledge of how hosts lean on each other, which no log line has to say.
    if (new.source_id, other.source_id) in depends or (other.source_id, new.source_id) in depends:
        return "depends", None
    if other.source_id in new.names:
        return "names", other.source_id
    if new.source_id in other.names:
        return "names", new.source_id
    if shared is not None:
        return "names", shared
    return None


def judge(
    new: Began, others: Sequence[Began], stories: Sequence[Story], depends: Depends = ()
) -> Join | None:
    """What the rule makes of `new`: the story it joins, the issue it forms one with, or None.
    `others` are the issues that began around it, `stories` those that might take it late, and
    `depends` the pairs of hosts one of which depends on the other."""
    by_id = {s.id: s for s in stories}
    told: list[tuple[int, int, Join]] = []
    free: list[tuple[int, int, Join]] = []
    for other in others:
        if other.issue_id == new.issue_id or abs(other.onset_ms - new.onset_ms) > TOGETHER_MS:
            continue
        link = _link(new, other, depends)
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
    reach = (
        {new.source_id}
        | new.names
        | {on for dependent, on in depends if dependent == new.source_id}
        | {dependent for dependent, on in depends if on == new.source_id}
    )
    for candidate in stories:
        if not 0 <= new.onset_ms - candidate.began_ms <= LATE_MS:
            continue
        if sum(m.going for m in candidate.members if m.issue_id != new.issue_id) < 2:
            continue
        hosts = {m.source_id for m in candidate.members}
        if not hosts & reach:
            continue
        named_hosts = hosts & new.names
        named = None if new.source_id in hosts or not named_hosts else min(named_hosts)
        told.append((candidate.began_ms, candidate.id, Join(candidate.id, None, "late", named)))
    if told:
        return min(told, key=lambda found: (found[0], found[1]))[2]
    if free:
        return min(free, key=lambda found: (found[0], found[1]))[2]
    return None


@dataclass(frozen=True)
class CauseFacts:
    """What the cause of a story is judged by, for one member."""

    issue_id: int
    source_id: int
    onset_ms: int
    # Its host out of reach, or its container stopped.
    down: bool
    # A change linked to it by `pipeline/linked.py`'s rule, on its own stream or host.
    changed: bool
    names: frozenset[int]
    stream_id: int | None = None
    # The other members' streams its lines name, by id.
    streams: frozenset[int] = frozenset()
    # The Home Assistant entities its lines name, as `entities_in` finds them.
    entities: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Cause:
    issue_id: int
    by: CauseBy


def cause(members: Sequence[CauseFacts], depends: Depends = ()) -> Cause | None:
    """The member the story most likely began with, and why: a host out of reach or a container
    stopped first, then one whose host the others depend on, then one whose host the others name,
    then one that changed just before, and else the first to begin. Panoptes's own judgement of
    where to look first, which a model words but never chooses."""
    if len(members) < 2:
        return None

    def others(member: CauseFacts) -> list[CauseFacts]:
        return [m for m in members if m.source_id != member.source_id]

    def depended_on(member: CauseFacts) -> int:
        return sum((m.source_id, member.source_id) in depends for m in others(member))

    def named(member: CauseFacts) -> int:
        return sum(member.source_id in m.names for m in others(member))

    def first(pool: Sequence[CauseFacts]) -> CauseFacts:
        return min(pool, key=lambda m: (m.onset_ms, m.issue_id))

    tests: list[tuple[CauseBy, Callable[[CauseFacts], bool]]] = [
        ("unreachable", lambda m: m.down),
        ("depended_on", lambda m: depended_on(m) > 0),
        ("named", lambda m: named(m) > 0),
        ("changed", lambda m: m.changed),
    ]
    for by, test in tests:
        pool = [m for m in members if test(m)]
        if pool:
            return Cause(first(pool).issue_id, by)
    return Cause(first(members).issue_id, "first")


def evidence(
    members: Sequence[CauseFacts], found: Cause, depends: Depends = ()
) -> EvidenceBy | None:
    """What ties `found`, the member `cause()` picked, to another member, or None. Evidence that
    ties two other members together is none: a story may say what it began with only where the
    rule's choice is part of what was found."""
    lead = next((m for m in members if m.issue_id == found.issue_id), None)
    if lead is None:
        return None
    others = [m for m in members if m.issue_id != lead.issue_id]
    elsewhere = [m for m in others if m.source_id != lead.source_id]
    if (
        lead.down
        and lead.stream_id is not None
        and any(m.stream_id == lead.stream_id and m.onset_ms >= lead.onset_ms for m in others)
    ):
        return "restart"
    if any((m.source_id, lead.source_id) in depends for m in elsewhere):
        return "depends"
    if any(lead.source_id in m.names for m in elsewhere):
        return "names"
    if lead.stream_id is not None and any(
        lead.stream_id in m.streams and m.stream_id != lead.stream_id for m in others
    ):
        return "chain"
    if any(lead.entities & m.entities or lead.names & m.names for m in others):
        return "entity"
    return None


# Home Assistant's own domains, so that `config.yaml` or `db-1.lan` is never taken for an entity.
_DOMAINS = (
    "alarm_control_panel|automation|binary_sensor|button|camera|climate|cover|device_tracker|"
    "fan|humidifier|input_boolean|input_number|input_select|light|lock|media_player|number|"
    "person|remote|scene|script|select|sensor|siren|switch|update|vacuum|valve|water_heater|"
    "weather|zone"
)
_ENTITY = re.compile(rf"(?<![a-z0-9_.])(?:{_DOMAINS})\.[a-z0-9_]+(?![a-z0-9_])")


def entities_in(texts: Iterable[str]) -> set[str]:
    """The Home Assistant entity ids, such as `climate.boiler`, that `texts` name, case aside."""
    return {match.group(0) for text in texts for match in _ENTITY.finditer(text.lower())}


# The words a title states a cause with. A title of a story with no evidence that has one of them
# is not shown; a verb that claims a cause by itself is left to the model's instructions.
_CAUSAL = re.compile(
    r"\b(?:because|caus(?:e|es|ed|ing)|due to|owing to|after|therefore|so|"
    r"lead(?:s|ing)? to|led to|trigger(?:s|ed|ing)?|result(?:s|ed|ing)?|knock-on|"
    r"cascad(?:e|es|ed|ing)|behind)\b|->|\u2192",
    re.IGNORECASE,
)


def states_cause(text: str) -> bool:
    return _CAUSAL.search(text) is not None


def _listed(names: Sequence[str]) -> str:
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def story_title(members: int, hosts: Sequence[str]) -> str:
    """The hub's own title, shown until a model words the story and whenever none does."""
    return f"{members} issues began together on {_listed(hosts)}"
