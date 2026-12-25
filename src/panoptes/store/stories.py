"""The stories: judging the issues that began in a pass by the rule of `pipeline/stories.py`,
keeping what it decides, saying when a story is over, and reading the stories for the pages.

An issue's story is the one whose membership has the issue's present onset, so an issue that
begins again leaves its story without anything being written.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, case, delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    issue_samples,
    issues,
    maintenance_windows,
    settings,
    sources,
    stories,
    story_members,
    streams,
)
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.stories import (
    GOING_MS,
    LATE_MS,
    LOOKBACK_MS,
    TOGETHER_MS,
    Began,
    Cause,
    CauseFacts,
    EvidenceBy,
    HostNames,
    Join,
    Link,
    Member,
    Story,
    cause,
    entities_in,
    evidence,
    host_names,
    judge,
    names_in,
    states_cause,
    story_title,
)
from panoptes.store import drops
from panoptes.store.buckets import BUCKETS, bucket_case
from panoptes.store.dependencies import pairs as dependency_pairs
from panoptes.store.linked import linked_changes

FIRST_PASS_KEY = "stories:first_pass"  # noqa: S105  (a settings key)
_RESOLVED = str(Status.RESOLVED)
# The most urgent first; a story sits in the group of its most urgent member.
_URGENCY = {name: n for n, name in enumerate(BUCKETS)}
_SHOWN = ("needs", "live", "wait", "stopped")


def _explained() -> Any:
    """An issue a maintenance window explains at its onset: the window's to tell, never a
    story's, though the window was found after the issue was judged."""
    c, w = issues.c, maintenance_windows.c
    return select(w.id).where(w.id == c.maintenance_id, c.onset_ms <= w.limit_ms).exists()


def _current() -> Any:
    """The memberships at their issue's present onset; those the queries count are also not
    `_explained()`, which a join's condition cannot hold."""
    return and_(
        story_members.c.issue_id == issues.c.id, story_members.c.onset_ms == issues.c.onset_ms
    )


# --- judging -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Issue:
    id: int
    source_id: int
    onset_ms: int
    last_seen_ms: int
    title: str
    left_out: bool


async def _hosts(conn: AsyncConnection) -> dict[int, str]:
    rows = await conn.execute(select(sources.c.id, sources.c.name).where(sources.c.enabled))
    return {row.id: row.name for row in rows}


def _issue_query(now_ms: int) -> Any:
    c = issues.c
    left_out = or_(_explained(), ~sources.c.enabled)
    return select(
        c.id, c.source_id, c.onset_ms, c.last_seen_ms, c.title, left_out.label("left_out")
    ).join(sources, sources.c.id == c.source_id)


def _issue(row: Any) -> _Issue:
    return _Issue(
        row.id, row.source_id, row.onset_ms, row.last_seen_ms, row.title, bool(row.left_out)
    )


async def _texts(conn: AsyncConnection, wanted: Iterable[_Issue]) -> dict[int, list[str]]:
    found = {issue.id: [issue.title] for issue in wanted}
    rows = await conn.execute(
        select(issue_samples.c.issue_id, issue_samples.c.text).where(
            issue_samples.c.issue_id.in_(list(found))
        )
    )
    for row in rows:
        found[row.issue_id].append(row.text)
    return found


async def _story_of(conn: AsyncConnection, ids: Collection[int]) -> dict[int, int]:
    rows = await conn.execute(
        select(story_members.c.issue_id, story_members.c.story_id)
        .join(issues, _current())
        .where(issues.c.id.in_(list(ids)), ~_explained())
    )
    return {row.issue_id: row.story_id for row in rows}


async def _late_candidates(conn: AsyncConnection, onset_ms: int) -> list[Story]:
    s, m = stories.c, story_members.c
    rows = await conn.execute(
        select(s.id, s.began_ms, issues.c.id.label("issue_id"), issues.c.source_id)
        .join(story_members, m.story_id == s.id)
        .join(issues, _current())
        .where(
            s.began_ms >= onset_ms - LATE_MS,
            s.began_ms <= onset_ms,
            s.resolved_ms.is_(None),
            s.id.not_in(drops.story_ids()),
            ~_explained(),
        )
    )
    members: dict[int, list[Any]] = defaultdict(list)
    began: dict[int, int] = {}
    for row in rows:
        members[row.id].append(row)
        began[row.id] = row.began_ms
    if not members:
        return []
    # The newest sample's time is the time of a line, where `last_seen_ms` is the pass's, which
    # for a host read late is long after the line.
    latest_line = (
        select(func.max(issue_samples.c.at_ms))
        .where(issue_samples.c.issue_id == issues.c.id)
        .scalar_subquery()
    )
    seen = {
        row.id: row.seen
        for row in await conn.execute(
            select(
                issues.c.id, func.coalesce(latest_line, issues.c.last_seen_ms).label("seen")
            ).where(issues.c.id.in_([r.issue_id for rows_ in members.values() for r in rows_]))
        )
    }
    return [
        Story(
            story_id,
            began[story_id],
            tuple(
                Member(r.issue_id, r.source_id, seen[r.issue_id] >= onset_ms - GOING_MS)
                for r in found
            ),
        )
        for story_id, found in members.items()
    ]


@dataclass(frozen=True)
class Texts:
    """What the hosts an issue names are found in: its title and samples, and the names of the
    hosts, read before the pass's write transaction opens."""

    hosts: dict[int, str]
    texts: dict[int, list[str]]
    host_of: dict[int, int]


def _spans(onsets: Iterable[int]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for onset in sorted(onsets):
        lo, hi = onset - TOGETHER_MS, onset + TOGETHER_MS
        if spans and lo <= spans[-1][1]:
            spans[-1] = (spans[-1][0], hi)
        else:
            spans.append((lo, hi))
    return spans


async def read_texts(conn: AsyncConnection, issue_ids: Collection[int], *, now_ms: int) -> Texts:
    """The texts of `issue_ids` and of every issue that began around one of them, which are the
    issues judging them reads the names of."""
    hosts = await _hosts(conn)
    if not issue_ids:
        return Texts(hosts, {}, {})
    c = issues.c
    began = [
        _issue(row)
        for row in await conn.execute(_issue_query(now_ms).where(c.id.in_(list(set(issue_ids)))))
    ]
    judged = [issue for issue in began if not issue.left_out]
    if not judged:
        return Texts(hosts, {}, {})
    spans = _spans(issue.onset_ms for issue in judged)
    wanted = {issue.id: issue for issue in judged}
    for start in range(0, len(spans), _SPANS):
        rows = await conn.execute(
            _issue_query(now_ms).where(
                or_(*(c.onset_ms.between(lo, hi) for lo, hi in spans[start : start + _SPANS]))
            )
        )
        for row in rows:
            issue = _issue(row)
            if not issue.left_out:
                wanted[issue.id] = issue
    return Texts(
        hosts, await _texts(conn, wanted.values()), {i.id: i.source_id for i in wanted.values()}
    )


def name_hosts(found: Texts) -> dict[int, frozenset[int]]:
    """The hosts each issue names, worked once for each issue with one pattern for every name.
    A host naming itself, as a container's lines often do, is no link to anything."""
    compiled = host_names(found.hosts)
    return {
        i: frozenset(names_in(texts, compiled) - {found.host_of[i]})
        for i, texts in found.texts.items()
    }


# Ranges of onsets in one query, well under SQLite's limit on a statement's terms.
_SPANS = 200


@dataclass
class _Names:
    """The hosts each issue names, as worked before the transaction, and for an issue that began
    since, worked here once."""

    hosts: dict[int, str]
    known: dict[int, frozenset[int]]
    depends: frozenset[tuple[int, int]] = frozenset()
    compiled: HostNames | None = None

    async def of(
        self, conn: AsyncConnection, wanted: Sequence[_Issue]
    ) -> dict[int, frozenset[int]]:
        missing = [issue for issue in wanted if issue.id not in self.known]
        if missing:
            if self.compiled is None:
                self.compiled = host_names(self.hosts)
            host_of = {issue.id: issue.source_id for issue in missing}
            for i, texts in (await _texts(conn, missing)).items():
                self.known[i] = frozenset(names_in(texts, self.compiled) - {host_of[i]})
        return {issue.id: self.known[issue.id] for issue in wanted}


async def _judge_one(
    conn: AsyncConnection, issue: _Issue, names: _Names, now_ms: int
) -> int | None:
    c = issues.c
    already = await conn.scalar(
        select(story_members.c.story_id).where(
            story_members.c.issue_id == issue.id, story_members.c.onset_ms == issue.onset_ms
        )
    )
    if already is not None:
        return None
    around = [
        _issue(row)
        for row in await conn.execute(
            _issue_query(now_ms).where(
                c.onset_ms >= issue.onset_ms - TOGETHER_MS,
                c.onset_ms <= issue.onset_ms + TOGETHER_MS,
                c.id != issue.id,
                # What a drop of the network set off is told by the drop.
                ~select(story_members.c.story_id)
                .where(_current(), story_members.c.story_id.in_(drops.story_ids()))
                .exists(),
            )
        )
    ]
    around = [other for other in around if not other.left_out]
    named = await names.of(conn, [issue, *around])
    their_story = await _story_of(conn, [other.id for other in around])
    others = [
        Began(o.id, o.source_id, o.onset_ms, named[o.id], their_story.get(o.id)) for o in around
    ]
    candidates = await _late_candidates(conn, issue.onset_ms)
    told = {s.id: s for s in candidates}
    for story_id in {b.story_id for b in others if b.story_id is not None} - told.keys():
        began = await conn.scalar(select(stories.c.began_ms).where(stories.c.id == story_id))
        if began is not None:
            told[story_id] = Story(story_id, int(began), ())
    new = Began(issue.id, issue.source_id, issue.onset_ms, named[issue.id])
    decided = judge(new, others, list(told.values()), names.depends)
    if decided is None:
        return None
    return await _write(conn, decided, issue, {o.id: o for o in around}, now_ms)


async def _write(
    conn: AsyncConnection, decided: Join, issue: _Issue, around: dict[int, _Issue], now_ms: int
) -> int:
    s = stories.c
    if decided.story_id is not None:
        story_id = decided.story_id
        await conn.execute(
            update(stories)
            .where(s.id == story_id)
            .values(began_ms=func.min(s.began_ms, issue.onset_ms), resolved_ms=None)
        )
    else:
        # The rule names a partner whenever it names no story.
        partner = around[decided.partner or 0]
        result = await conn.execute(
            insert(stories)
            .values(began_ms=min(issue.onset_ms, partner.onset_ms), created_ms=now_ms)
            .returning(s.id)
        )
        story_id = int(result.scalar_one())
        await _add_member(conn, story_id, partner.id, partner.onset_ms, decided)
    await _add_member(conn, story_id, issue.id, issue.onset_ms, decided)
    return story_id


async def _add_member(
    conn: AsyncConnection, story_id: int, issue_id: int, onset_ms: int, decided: Join
) -> None:
    await conn.execute(
        insert(story_members).values(
            story_id=story_id,
            issue_id=issue_id,
            onset_ms=onset_ms,
            joined_by=decided.joined_by,
            named_source_id=decided.named,
        )
    )


async def judge_began(
    conn: AsyncConnection,
    issue_ids: Collection[int],
    *,
    now_ms: int,
    named: Mapping[int, frozenset[int]] | None = None,
) -> set[int]:
    """Judge each issue at its present onset, earliest first, so that a cascade chains as it
    unrolled; return the stories an issue joined or formed. An issue gone since is skipped.
    `named` is what `name_hosts` worked out before the transaction opened; an issue it lacks has
    its names worked here."""
    if not issue_ids:
        return set()
    rows = await conn.execute(_issue_query(now_ms).where(issues.c.id.in_(list(set(issue_ids)))))
    began = sorted((_issue(row) for row in rows), key=lambda i: (i.onset_ms, i.id))
    names = _Names(await _hosts(conn), dict(named or {}), await dependency_pairs(conn))
    joined: set[int] = set()
    for issue in began:
        if issue.left_out:
            continue
        story_id = await _judge_one(conn, issue, names, now_ms)
        if story_id is not None:
            joined.add(story_id)
    return joined


async def first_pass_ids(conn: AsyncConnection, *, now_ms: int) -> list[int]:
    """The issues the first pass after the upgrade judges, none once it has run."""
    marked = await conn.scalar(select(settings.c.key).where(settings.c.key == FIRST_PASS_KEY))
    if marked is None:
        return []
    c = issues.c
    return list(
        await conn.scalars(
            select(c.id).where(c.status != _RESOLVED, c.onset_ms >= now_ms - LOOKBACK_MS)
        )
    )


async def first_pass(
    conn: AsyncConnection, *, now_ms: int, named: Mapping[int, frozenset[int]] | None = None
) -> set[int]:
    """Once after the upgrade that brought stories: judge the open issues that began in the last
    day, so that the page has its stories at once."""
    marked = await conn.scalar(select(settings.c.key).where(settings.c.key == FIRST_PASS_KEY))
    if marked is None:
        return set()
    ids = await first_pass_ids(conn, now_ms=now_ms)
    joined = await judge_began(conn, ids, now_ms=now_ms, named=named)
    await conn.execute(delete(settings).where(settings.c.key == FIRST_PASS_KEY))
    return joined


async def settle(conn: AsyncConnection, *, now_ms: int) -> None:
    """Mark a story over once no issue whose story it is remains open, and open again one whose
    issue the owner reopened."""
    s = stories.c
    open_member = (
        select(story_members.c.story_id)
        .join(issues, _current())
        .where(story_members.c.story_id == s.id, issues.c.status != _RESOLVED, ~_explained())
        .exists()
    )
    await conn.execute(
        update(stories).where(s.resolved_ms.is_(None), ~open_member).values(resolved_ms=now_ms)
    )
    await conn.execute(
        update(stories).where(s.resolved_ms.is_not(None), open_member).values(resolved_ms=None)
    )


def over_before(before_ms: int) -> Any:
    """The stories housekeeping deletes: over since before `before_ms`."""
    s = stories.c
    return select(s.id).where(s.resolved_ms.is_not(None), s.resolved_ms < before_ms)


# --- reading -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class StoryMember:
    issue_id: int
    title: str
    source: dict[str, Any]
    stream: dict[str, Any] | None
    joined_by: str
    onset_ms: int
    last_seen_ms: int
    # The group of the Issues page the issue is in by its own state; None once resolved.
    bucket: str | None
    # Open and not set aside, so drawn in the story.
    shown: bool
    named: str | None = None
    # A host out of reach or a container stopped, crashing or killed for memory.
    down: bool = False


@dataclass(frozen=True)
class StoryView:
    id: int
    # The model's, when it wrote words and judged the members related and, for a story with no
    # evidence of a cause, states none; else the hub's.
    title: str
    hub_title: str
    # The model's sentence of likely cause, written by a model and so shown only as text, and
    # only for a story with evidence of one.
    cause: str | None
    began_ms: int
    # The most urgent group of its shown members; None for a story with fewer than two shown.
    group: str | None
    hosts: list[str]
    # The facts the rule's sentence is made of, over the members it tells of.
    rule: dict[str, Any]
    resolved_ms: int | None
    members: list[StoryMember] = field(default_factory=list)
    # The member it most likely began with, and why, by `pipeline/stories.py`'s rule.
    cause_issue_id: int | None = None
    cause_by: str | None = None
    # "caused" where something ties the member it most likely began with to another (`evidence`),
    # else "related": its issues began together, and that is all that is known.
    link: Link = "related"
    evidence: EvidenceBy | None = None
    # For a drop of the network, what was seen and where to look, in Panoptes's own sentences,
    # which name hosts; None for any other story.
    drop: tuple[str, ...] | None = None


@dataclass(frozen=True)
class _Found:
    cause: Cause
    evidence: EvidenceBy | None


def _member_query(now_ms: int) -> Any:
    c, m = issues.c, story_members.c
    named = sources.alias("named")
    return (
        select(
            m.story_id,
            m.joined_by,
            c.id,
            c.title,
            c.topic,
            c.source_id,
            sources.c.name.label("source_name"),
            c.stream_id,
            streams.c.name.label("stream_name"),
            c.onset_ms,
            c.last_seen_ms,
            c.kind,
            c.key,
            case((c.status == _RESOLVED, None), else_=bucket_case(now_ms)).label("bucket"),
            named.c.name.label("named"),
        )
        .join(issues, _current())
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .outerjoin(named, named.c.id == m.named_source_id)
        .where(~_explained())
    )


# An observation that says a host or a container is down, which is where a story most likely began.
_DOWN = frozenset({"obs:unreachable", "obs:exited", "obs:oom_killed", "obs:restart_loop"})


def _member(row: Any) -> StoryMember:
    return StoryMember(
        issue_id=row.id,
        # The model's name for the problem where it gave one, as the pages name an issue.
        title=row.topic or row.title,
        source={"id": row.source_id, "name": row.source_name},
        stream=None if row.stream_id is None else {"id": row.stream_id, "name": row.stream_name},
        joined_by=row.joined_by,
        onset_ms=row.onset_ms,
        last_seen_ms=row.last_seen_ms,
        bucket=row.bucket,
        shown=row.bucket in _SHOWN,
        named=row.named,
        down=row.kind == "observation" and row.key in _DOWN,
    )


def _distinct(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


def rule_facts(members: Sequence[StoryMember], began_ms: int) -> dict[str, Any]:
    """What the rule found, over `members` by onset, so that the sentence made of it is true of
    the members shown: how many began together and within how long, which, on which hosts, the
    host they all name, and each that joined late, how long after. The late are counted from the
    first that began together, or from the story's beginning (`began_ms`) when none is among
    them."""
    together = [m for m in members if m.joined_by != "late"]
    first = min(m.onset_ms for m in together) if together else began_ms
    names = {m.named for m in together}
    return {
        "together": len(together),
        "together_ids": [m.issue_id for m in together],
        "within_ms": max(m.onset_ms for m in together) - first if together else 0,
        "began_ms": first,
        "hosts": _distinct(m.source["name"] for m in together),
        "named": next(iter(names)) if len(names) == 1 else None,
        "late": [
            {"issue_id": m.issue_id, "title": m.title, "after_ms": m.onset_ms - first}
            for m in members
            if m.joined_by == "late"
        ],
    }


def _told(members: Sequence[StoryMember]) -> list[StoryMember]:
    """The members a story is told by: those shown, or all of them when fewer than two are."""
    ordered = sorted(members, key=lambda m: (m.onset_ms, m.issue_id))
    shown = [m for m in ordered if m.shown]
    return shown if len(shown) >= 2 else ordered


def _view(
    row: Any,
    members: list[StoryMember],
    found: _Found | None = None,
    drop: drops.DropView | None = None,
) -> StoryView:
    members = sorted(members, key=lambda m: (m.onset_ms, m.issue_id))
    shown = [m for m in members if m.shown]
    told = _told(members)
    hosts = _distinct(m.source["name"] for m in told)
    hub_title = story_title(len(told), hosts) if told else ""
    if drop is not None:
        hub_title = drop.title
    caused = found is not None and found.evidence is not None
    # Judged as the story is read, so that words written before the evidence went, or before
    # Panoptes asked for evidence at all, never claim more than the members now shown bear out.
    worded = (
        row.title is not None
        and row.related is not False
        and (caused or not states_cause(row.title))
    )
    group = (
        min((m.bucket for m in shown if m.bucket), key=lambda b: _URGENCY[b])
        if len(shown) >= 2
        else None
    )
    return StoryView(
        id=row.id,
        title=row.title if worded else hub_title,
        hub_title=hub_title,
        cause=row.cause if worded and row.related and caused else None,
        began_ms=row.began_ms,
        group=group,
        hosts=hosts,
        rule=rule_facts(told, row.began_ms) if told else {},
        resolved_ms=row.resolved_ms,
        members=members,
        cause_issue_id=None if found is None else found.cause.issue_id,
        cause_by=None if found is None else found.cause.by,
        link="caused" if caused else "related",
        evidence=None if found is None else found.evidence,
        drop=None if drop is None else drop.words,
    )


async def _views(conn: AsyncConnection, story_ids: Collection[int], now_ms: int) -> list[StoryView]:
    if not story_ids:
        return []
    s = stories.c
    rows = list(await conn.execute(select(stories).where(s.id.in_(list(story_ids)))))
    found: dict[int, list[StoryMember]] = defaultdict(list)
    for row in await conn.execute(
        _member_query(now_ms).where(story_members.c.story_id.in_(list(story_ids)))
    ):
        found[row.story_id].append(_member(row))
    dropped = await drops.of_stories(conn, story_ids)
    # A drop began with the network and none of its issues, so none of them is pointed at.
    causes = await _causes(
        conn, {story_id: _told(found[story_id]) for story_id in found if story_id not in dropped}
    )
    return [_view(row, found[row.id], causes.get(row.id), dropped.get(row.id)) for row in rows]


async def _causes(
    conn: AsyncConnection, told: Mapping[int, Sequence[StoryMember]]
) -> dict[int, _Found]:
    """Each story's cause and the evidence for it, judged over the members it is told by."""
    members = [m for found in told.values() for m in found]
    if not members:
        return {}
    ids = [m.issue_id for m in members]
    hosts = await _hosts(conn)
    compiled = host_names(hosts)
    texts: dict[int, list[str]] = {m.issue_id: [m.title] for m in members}
    s = issue_samples.c
    for row in await conn.execute(select(s.issue_id, s.text).where(s.issue_id.in_(ids))):
        texts[row.issue_id].append(row.text)
    changed = {
        issue_id
        for issue_id, linked in (await linked_changes(conn, ids)).items()
        if any(change.relation != "named" for change in linked)
    }
    depends = await dependency_pairs(conn)
    found: dict[int, _Found] = {}
    for story_id, story in told.items():
        # The members' own streams by name, so that a line naming another member's container
        # tells an error chain; a stream's name is matched as a host's is.
        streams = host_names({m.stream["id"]: m.stream["name"] for m in story if m.stream})
        facts = [
            CauseFacts(
                m.issue_id,
                m.source["id"],
                m.onset_ms,
                m.down,
                m.issue_id in changed,
                frozenset(names_in(texts[m.issue_id], compiled) - {m.source["id"]}),
                None if m.stream is None else m.stream["id"],
                frozenset(
                    names_in(texts[m.issue_id], streams) - ({m.stream["id"]} if m.stream else set())
                ),
                frozenset(entities_in(texts[m.issue_id])),
            )
            for m in story
        ]
        decided = cause(facts, depends)
        if decided is not None:
            found[story_id] = _Found(decided, evidence(facts, decided, depends))
    return found


async def list_stories(conn: AsyncConnection, *, now_ms: int) -> list[StoryView]:
    """Every story with at least two members open and not set aside, the newest first."""
    s = stories.c
    open_ids = await conn.scalars(
        select(story_members.c.story_id)
        .join(issues, _current())
        .join(stories, s.id == story_members.c.story_id)
        .where(issues.c.status != _RESOLVED, s.resolved_ms.is_(None), ~_explained())
        .group_by(story_members.c.story_id)
        .having(func.count() >= 2)
    )
    views = [v for v in await _views(conn, list(open_ids), now_ms) if v.group is not None]
    return sorted(views, key=lambda v: (-v.began_ms, -v.id))


async def read_stories(
    conn: AsyncConnection, story_ids: Collection[int], *, now_ms: int
) -> list[StoryView]:
    """The stories asked for, in no order, over or not, whatever their members' state."""
    return await _views(conn, story_ids, now_ms)


async def stories_of(conn: AsyncConnection, issue_ids: Collection[int]) -> dict[int, int]:
    """For each of `issue_ids` that belongs to a story at its present onset, that story's id,
    whatever the story's other members."""
    return await _story_of(conn, issue_ids) if issue_ids else {}


def in_story(story_id: int) -> Any:
    """The condition, over `issues`, of being a member of the story at its present onset, as
    `stories_of` reads it."""
    m = story_members.c
    member = select(m.issue_id).where(m.story_id == story_id, _current()).exists()
    return and_(member, ~_explained())


async def read_story(conn: AsyncConnection, story_id: int, *, now_ms: int) -> StoryView | None:
    found = await _views(conn, [story_id], now_ms)
    return found[0] if found else None


@dataclass(frozen=True)
class StoryRef:
    id: int
    # How many of its members are open and not set aside.
    shown: int
    title: str


async def story_refs(
    conn: AsyncConnection, issue_ids: Collection[int], *, now_ms: int
) -> dict[int, StoryRef]:
    """For each of `issue_ids` whose story has two or more members shown, that story."""
    if not issue_ids:
        return {}
    of = await _story_of(conn, issue_ids)
    views = {v.id: v for v in await _views(conn, set(of.values()), now_ms)}
    refs = {}
    for issue_id, story_id in of.items():
        view = views.get(story_id)
        if view is None or view.group is None:
            continue
        refs[issue_id] = StoryRef(view.id, sum(m.shown for m in view.members), view.title)
    return refs


# --- the model's words -------------------------------------------------------------------------

# A request that fails counts a try, and after this many the story keeps the hub's words.
MAX_TRIES = 3


# The words are written when a story forms and once more after it grows, and never again.
MAX_WORDINGS = 2


def shown_members(view: StoryView) -> list[StoryMember]:
    """The members a story's words are written for: those it draws."""
    return [m for m in view.members if m.shown]


async def to_word(
    conn: AsyncConnection, *, created_ms: int, grew: Collection[int], limit: int
) -> list[int]:
    """The stories to ask a model about, the newest first: those not yet worded, formed in the
    pass that began at `created_ms` or left by an earlier one, and those worded once that have
    more members shown than their words were written for and gained none in this pass (`grew`),
    each while it is open, has two members shown and has tries left. Shown members are counted
    as the request counts them, so that words written for every member shown are never asked
    for again."""
    s = stories.c
    wanted = select(s.id).where(
        s.resolved_ms.is_(None),
        s.tries < MAX_TRIES,
        s.wordings < MAX_WORDINGS,
        s.id.not_in(drops.story_ids()),
        or_(
            and_(s.written_ms.is_(None), or_(s.created_ms == created_ms, s.id.not_in(grew))),
            and_(s.written_ms.is_not(None), s.id.not_in(grew)),
        ),
    )
    ids = list(await conn.scalars(wanted))
    views = {v.id: v for v in await _views(conn, ids, created_ms)}
    rows = await conn.execute(
        select(s.id, s.written_members)
        .where(s.id.in_(ids))
        .order_by(s.began_ms.desc(), s.id.desc())
    )
    found = []
    for row in rows:
        shown = len(shown_members(views[row.id]))
        if shown >= 2 and (row.written_members is None or row.written_members < shown):
            found.append(row.id)
    return found[:limit]


@dataclass(frozen=True)
class StoryDetail:
    """What a request for a story's words carries of each member, by onset."""

    view: StoryView
    images: dict[int, str | None]
    kinds: dict[int, str]
    levels: dict[int, int | None]
    titles: dict[int, str]
    said: dict[int, tuple[str | None, str | None]]
    samples: dict[int, str | None]


async def story_detail(conn: AsyncConnection, story_id: int, *, now_ms: int) -> StoryDetail | None:
    view = await read_story(conn, story_id, now_ms=now_ms)
    if view is None:
        return None
    ids = [member.issue_id for member in view.members]
    c = issues.c
    rows = list(
        await conn.execute(
            select(
                c.id,
                c.kind,
                c.level,
                c.title,
                func.json_extract(c.verdict, "$.summary").label("summary"),
                func.json_extract(c.verdict, "$.cause").label("cause"),
                streams.c.image,
            )
            .outerjoin(streams, streams.c.id == c.stream_id)
            .where(c.id.in_(ids))
        )
    )
    newest = (
        select(issue_samples.c.text)
        .where(issue_samples.c.issue_id == c.id)
        .order_by(issue_samples.c.at_ms.desc(), issue_samples.c.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    samples = {
        row.id: row.sample
        for row in await conn.execute(select(c.id, newest.label("sample")).where(c.id.in_(ids)))
    }

    def text(value: Any) -> str | None:
        return value if isinstance(value, str) and value else None

    return StoryDetail(
        view=view,
        images={row.id: row.image for row in rows},
        kinds={row.id: row.kind for row in rows},
        levels={row.id: row.level for row in rows},
        titles={row.id: row.title for row in rows},
        said={row.id: (text(row.summary), text(row.cause)) for row in rows},
        samples=samples,
    )


async def keep_words(
    conn: AsyncConnection,
    story_id: int,
    *,
    title: str | None,
    cause: str | None,
    related: bool,
    members: int,
    now_ms: int,
) -> None:
    await conn.execute(
        update(stories)
        .where(stories.c.id == story_id)
        .values(
            title=title,
            cause=cause,
            related=related,
            written_ms=now_ms,
            written_members=members,
            wordings=stories.c.wordings + 1,
        )
    )


async def count_try(conn: AsyncConnection, story_id: int) -> None:
    await conn.execute(
        update(stories).where(stories.c.id == story_id).values(tries=stories.c.tries + 1)
    )
