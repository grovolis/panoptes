"""What the owner changes by hand: an issue's mute, pin and status, a stream's pin, and the ignore
rules; and what an assistant may add to an issue, a note or an acknowledgement, which changes
none of them.

Each function that reads an issue before it writes takes the write lock first, so that a run
committing between the read and the write can neither be undone by the action nor undo it.
"""

import time
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any, Literal

from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    ignore_rules,
    issue_events,
    issue_samples,
    issues,
    sources,
    stream_changes,
    streams,
)
from panoptes.pipeline import patterns
from panoptes.pipeline.lifecycle import Status, reopen_by_owner, resolve_by_owner
from panoptes.store import pipeline as store
from panoptes.store.triage import refresh_severity
from panoptes.store.views import ASSISTANT_EVENTS, Ref

MAX_LISTED_RULES = 500
# The longest mute short of one until unmuted, a year, for every way a mute is set.
MAX_MUTE_MINUTES = 525_600
MAX_RULE_NOTE_CHARS = 200
CHOOSE_STREAM = "Choose the stream to ignore."
RULE_NOTE_TOO_LONG = f"Keep the note to {MAX_RULE_NOTE_CHARS} characters."
# The events that change an issue's status, which tell whether a resolution is still the one made.
_STATUS_EVENTS = ("created", "escalated", "resolved", "returned", "reopened", "ignored")
BY_OWNER = {"by": "owner"}
BY_ASSISTANT = "assistant"
# A grant's notes on one issue in one episode, so that no assistant can grow an issue's history
# without bound; the issue's page reads assistants' events apart from the hub's, so none can push
# the owner's own history off it either way.
MAX_NOTES = 10
# A stream holds up to `max_patterns_per_stream` issues (5 000 by default) and each keeps up to
# 200 samples, so a rule that read them all could read a million rows in one request. A rule's
# pass looks at this many open log issues, oldest first, in chunks that hold at most
# RULE_CHUNK * 200 samples, and ends at its deadline; what it did not reach stays open until
# the quiet period resolves it, and the runner ignores what the rule matches meanwhile.
MAX_RULE_ISSUES = 2_000
RULE_CHUNK = 25
# What the runner reads of a line when it applies a rule, so that the two agree on a match.
_SAMPLE_CHARS = 4_096
# A name of its own, so that a test can move the clock without moving the event loop's.
_monotonic = time.monotonic


class Ignored(Enum):
    DONE = auto()
    NO_SUCH_ISSUE = auto()
    NOT_A_LOG_PATTERN = auto()


@dataclass(frozen=True)
class IssueRef:
    id: int
    title: str


@dataclass(frozen=True)
class RuleView:
    id: int
    kind: str
    value: str
    stream: Ref | None
    note: str | None
    created_ms: int
    problem: str | None
    # The issue a fingerprint rule was made from, while it is still stored.
    issue: IssueRef | None
    # The name of the stream's host, None for a rule of every stream.
    host: str | None = None
    # The candidate lines it has ignored since `counted_from_ms`, and when a pass last found it
    # ignoring one.
    matches: int = 0
    last_matched_ms: int | None = None
    counted_from_ms: int = 0


async def _lock(conn: AsyncConnection, issue_id: int) -> bool:
    """Take the database's write lock with a write that changes nothing; whether the issue
    exists."""
    result = await conn.execute(
        update(issues).where(issues.c.id == issue_id).values(id=issues.c.id)
    )
    return result.rowcount > 0


async def _event(
    conn: AsyncConnection, issue_id: int, now_ms: int, type_: str, detail: dict[str, Any]
) -> None:
    await conn.execute(
        insert(issue_events).values(issue_id=issue_id, at_ms=now_ms, type=type_, detail=detail)
    )


# Why the owner did it, at one tap, beside any words of their own. The last two say the alert
# was right and is being dealt with, so a mute that carries one is not a quietening.
WHYS = ("expected", "noise", "will_fix", "not_mine")
ACTING_ON_IT = ("will_fix", "not_mine")


def _why(reason: str | None, why: str | None = None) -> dict[str, Any]:
    return ({} if reason is None else {"reason": reason}) | ({} if why is None else {"why": why})


def _from(proposal: int | None) -> dict[str, Any]:
    # The accepted suggestion an action came from, so that its Undo can tell its own work.
    return {} if proposal is None else {"proposal": proposal}


def mute_minutes_ok(minutes: int) -> bool:
    return 1 <= minutes <= MAX_MUTE_MINUTES


async def set_mute(
    conn: AsyncConnection,
    issue_id: int,
    until_ms: int | None,
    *,
    now_ms: int,
    reason: str | None = None,
    why: str | None = None,
    proposal: int | None = None,
) -> bool:
    if not await _lock(conn, issue_id):
        return False
    current = (
        await conn.execute(select(issues.c.muted_until_ms).where(issues.c.id == issue_id))
    ).scalar()
    if current == until_ms:
        return True
    await conn.execute(
        update(issues).where(issues.c.id == issue_id).values(muted_until_ms=until_ms)
    )
    if until_ms is not None:
        await _event(
            conn,
            issue_id,
            now_ms,
            "muted",
            BY_OWNER | {"until_ms": until_ms} | _why(reason, why) | _from(proposal),
        )
    elif current is not None and current > now_ms:
        # A mute that had run out was holding nothing back, so there is nothing to record.
        await _event(conn, issue_id, now_ms, "unmuted", BY_OWNER)
    return True


async def set_pin(conn: AsyncConnection, issue_id: int, pin: str | None, now_ms: int) -> bool:
    if not await _lock(conn, issue_id):
        return False
    current = (await conn.execute(select(issues.c.pin).where(issues.c.id == issue_id))).scalar()
    if current != pin:
        await conn.execute(update(issues).where(issues.c.id == issue_id).values(pin=pin))
        await _event(conn, issue_id, now_ms, "pinned", {"pin": pin, "from": current} | BY_OWNER)
        await refresh_severity(conn, [issue_id])
    return True


@dataclass(frozen=True)
class StreamPinned:
    # The `pinned` stream change written, or None when the stream already had that pin and origin.
    change_id: int | None


async def set_stream_pin(
    conn: AsyncConnection,
    stream_id: int,
    pin: str | None,
    now_ms: int,
    *,
    origin: Literal["owner", "suggestion", "trial"] = "owner",
) -> StreamPinned | None:
    """Pin every issue of a stream, unless the issue has a pin of its own; None when there is no
    such stream. A pin the owner sets by hand takes the place of a suggested one, or of one
    Panoptes set alone on trial, so that what the owner chose is never taken for the hub's."""
    # The write lock first, as `_lock` takes it, so that a commit between the read and the write
    # cannot fail this one.
    locked = await conn.execute(
        update(streams).where(streams.c.id == stream_id).values(id=streams.c.id)
    )
    if locked.rowcount == 0:
        return None
    found = (
        await conn.execute(
            select(streams.c.pin, streams.c.pin_origin).where(streams.c.id == stream_id)
        )
    ).one()
    wanted = None if pin is None else origin
    change_id = None
    if (found.pin, found.pin_origin) != (pin, wanted):
        await conn.execute(
            update(streams).where(streams.c.id == stream_id).values(pin=pin, pin_origin=wanted)
        )
        written = await conn.execute(
            insert(stream_changes)
            .values(
                stream_id=stream_id,
                at_ms=now_ms,
                kind="pinned",
                detail={"pin": pin, "from": found.pin, "by": origin},
            )
            .returning(stream_changes.c.id)
        )
        change_id = int(written.scalar_one())
    triaged = await conn.execute(
        select(issues.c.id).where(issues.c.stream_id == stream_id, issues.c.verdict.is_not(None))
    )
    await refresh_severity(conn, list(triaged.scalars()))
    return StreamPinned(change_id)


async def keep_stream_pin(conn: AsyncConnection, stream_id: int) -> bool:
    """Make a stream's pin on trial a suggestion the owner accepted; whether there was one. The
    pin itself does not change, so no change of the stream is recorded, but it now binds an
    issue that got worse, which a trial does not."""
    kept = await conn.execute(
        update(streams)
        .where(streams.c.id == stream_id, streams.c.pin_origin == "trial")
        .values(pin_origin="suggestion")
    )
    if kept.rowcount == 0:
        return False
    triaged = await conn.execute(
        select(issues.c.id).where(issues.c.stream_id == stream_id, issues.c.verdict.is_not(None))
    )
    await refresh_severity(conn, list(triaged.scalars()))
    return True


async def _resolve(conn: AsyncConnection, issue_id: int, now_ms: int) -> Status | None:
    """Resolve a locked issue; the status it had, or None when it was resolved already."""
    stored = await store.get_issue(conn, issue_id)
    if stored is None:
        return None
    resolved, transitions = resolve_by_owner(stored.state, now_ms=now_ms)
    if not transitions:
        return None
    await store.update_issue(conn, issue_id, resolved)
    return stored.state.status


async def resolve(
    conn: AsyncConnection,
    issue_id: int,
    now_ms: int,
    reason: str | None = None,
    *,
    why: str | None = None,
    proposal: int | None = None,
) -> bool:
    if not await _lock(conn, issue_id):
        return False
    before = await _resolve(conn, issue_id, now_ms)
    if before is not None:
        # The status it had is kept, so that a reopen can put it back.
        await _event(
            conn,
            issue_id,
            now_ms,
            "resolved",
            BY_OWNER | {"from": str(before)} | _why(reason, why) | _from(proposal),
        )
    return True


async def give_reason(
    conn: AsyncConnection, issue_id: int, reason: str | None, why: str | None = None
) -> bool | None:
    """Keep a reason, in the owner's words or at one tap, with their latest resolve, mute or
    ignore of an issue, given after it; whether there was one, None when there is no such
    issue."""
    if not await _lock(conn, issue_id):
        return None
    e = issue_events.c
    latest = (
        await conn.execute(
            select(e.id, e.type, e.detail)
            # An assistant's note or acknowledgement says nothing of what the owner did, so one
            # written after the owner's action must not take the reason away from it.
            .where(e.issue_id == issue_id, e.type.not_in(ASSISTANT_EVENTS))
            .order_by(e.at_ms.desc(), e.id.desc())
            .limit(1)
        )
    ).first()
    if (
        latest is None
        or latest.type not in ("resolved", "muted", "ignored")
        or not isinstance(latest.detail, dict)
        or latest.detail.get("by") != BY_OWNER["by"]
    ):
        return False
    await conn.execute(
        update(issue_events)
        .where(e.id == latest.id)
        .values(detail=latest.detail | _why(reason, why))
    )
    return True


class NoteRefused(Enum):
    NO_SUCH_ISSUE = auto()
    FULL = auto()


@dataclass(frozen=True)
class Noted:
    at_ms: int
    # Kept already under its key, at `at_ms`.
    again: bool


@dataclass(frozen=True)
class Acknowledgement:
    at_ms: int
    # The episode acknowledged, by when it began.
    episode_ms: int
    again: bool


def _assistant(grant_id: int, name: str) -> dict[str, Any]:
    # The grant's id alone tells its events apart: grants are numbered without reuse
    # (AUTOINCREMENT), and a restore brings back the counter with the events it numbered. Its name
    # is kept as it was, since a restore deletes grants while the history stays.
    return {"by": BY_ASSISTANT, "grant": grant_id, "name": name}


async def _episode(conn: AsyncConnection, issue_id: int) -> int:
    found = await conn.execute(select(issues.c.episode_started_ms).where(issues.c.id == issue_id))
    return int(found.scalar_one())


async def add_assistant_note(
    conn: AsyncConnection,
    issue_id: int,
    grant_id: int,
    key: str,
    text: str,
    *,
    name: str,
    now_ms: int,
) -> Noted | NoteRefused:
    """Add a grant's note to an issue, once for each key the grant gives it there, so that a
    note sent again after a lost answer is not kept twice. `text` is kept as given, redacted by
    the caller as a log line is."""
    if not await _lock(conn, issue_id):
        return NoteRefused.NO_SUCH_ISSUE
    e = issue_events.c
    mine = (
        e.issue_id == issue_id,
        e.type == "noted",
        func.json_extract(e.detail, "$.grant") == grant_id,
    )
    kept = await conn.scalar(
        select(e.at_ms)
        .where(*mine, func.json_extract(e.detail, "$.key") == key)
        .order_by(e.id)
        .limit(1)
    )
    if kept is not None:
        return Noted(int(kept), again=True)
    episode = await _episode(conn, issue_id)
    held = await conn.scalar(
        select(func.count())
        .select_from(issue_events)
        .where(*mine, func.json_extract(e.detail, "$.episode") == episode)
    )
    if (held or 0) >= MAX_NOTES:
        return NoteRefused.FULL
    detail = _assistant(grant_id, name) | {"key": key, "episode": episode, "text": text}
    await _event(conn, issue_id, now_ms, "noted", detail)
    return Noted(now_ms, again=False)


async def acknowledge(
    conn: AsyncConnection, issue_id: int, grant_id: int, *, name: str, now_ms: int
) -> Acknowledgement | None:
    """Record that a grant has seen an issue, once for each of its episodes: a return begins a
    new one, which is news again. None when there is no such issue."""
    if not await _lock(conn, issue_id):
        return None
    episode = await _episode(conn, issue_id)
    e = issue_events.c
    kept = await conn.scalar(
        select(e.at_ms)
        .where(
            e.issue_id == issue_id,
            e.type == "acknowledged",
            func.json_extract(e.detail, "$.grant") == grant_id,
            func.json_extract(e.detail, "$.episode") == episode,
        )
        .order_by(e.id)
        .limit(1)
    )
    if kept is not None:
        return Acknowledgement(int(kept), episode, again=True)
    detail = _assistant(grant_id, name) | {"episode": episode}
    await _event(conn, issue_id, now_ms, "acknowledged", detail)
    return Acknowledgement(now_ms, episode, again=False)


async def reopen(conn: AsyncConnection, issue_id: int, now_ms: int) -> bool | None:
    """Take back a resolution: the issue as it was before the owner resolved it, or open when it
    was resolved some other way. True when it was reopened, False when it was not resolved,
    None when there is no such issue."""
    if not await _lock(conn, issue_id):
        return None
    stored = await store.get_issue(conn, issue_id)
    if stored is None or stored.state.status is not Status.RESOLVED:
        return False
    e = issue_events.c
    detail = (
        await conn.execute(
            select(e.detail)
            .where(e.issue_id == issue_id, e.type == "resolved")
            .order_by(e.at_ms.desc(), e.id.desc())
            .limit(1)
        )
    ).scalar()
    before = _before(detail.get("from") if isinstance(detail, dict) else None)
    await store.update_issue(conn, issue_id, reopen_by_owner(stored.state, before))
    await _event(conn, issue_id, now_ms, "reopened", BY_OWNER)
    return True


def _before(raw: object) -> Status:
    try:
        before = Status(raw) if isinstance(raw, str) else Status.OPEN
    except ValueError:
        before = Status.OPEN
    return Status.OPEN if before is Status.RESOLVED else before


async def reopen_if_latest(
    conn: AsyncConnection, issue_id: int, now_ms: int, *, type_: str, key: str, value: int
) -> bool:
    """Reopen an issue as the owner's reopen does, but only while the resolution it holds is still
    the one a `type_` event whose detail has `key` set to `value` made: not once it has returned,
    been reopened, or been resolved again some other way since. Whether it was reopened."""
    if not await _lock(conn, issue_id):
        return False
    stored = await store.get_issue(conn, issue_id)
    if stored is None or stored.state.status is not Status.RESOLVED:
        return False
    e = issue_events.c
    latest = (
        await conn.execute(
            select(e.type, e.detail)
            .where(e.issue_id == issue_id, e.type.in_(_STATUS_EVENTS))
            .order_by(e.at_ms.desc(), e.id.desc())
            .limit(1)
        )
    ).first()
    if (
        latest is None
        or latest.type != type_
        or not isinstance(latest.detail, dict)
        or latest.detail.get(key) != value
    ):
        return False
    before = _before(latest.detail.get("from"))
    await store.update_issue(conn, issue_id, reopen_by_owner(stored.state, before))
    await _event(conn, issue_id, now_ms, "reopened", BY_OWNER)
    return True


async def ignore(
    conn: AsyncConnection,
    issue_id: int,
    now_ms: int,
    reason: str | None = None,
    why: str | None = None,
    *,
    proposal: int | None = None,
) -> tuple[Ignored, int | None]:
    """Ignore a log issue's pattern from now on, on its stream, and resolve it; with the id of
    the rule this call added, None when the rule was already there or nothing was done, so that
    taking the ignore back removes only what it made. `proposal` is the accepted suggestion it
    was done for, whose Undo reopens the issue as it was."""
    if not await _lock(conn, issue_id):
        return Ignored.NO_SUCH_ISSUE, None
    c = issues.c
    kind, key, stream_id = (
        await conn.execute(select(c.kind, c.key, c.stream_id).where(c.id == issue_id))
    ).one()
    if kind != "log" or stream_id is None:
        return Ignored.NOT_A_LOG_PATTERN, None
    r = ignore_rules.c
    # A log issue's key is its fingerprint.
    existing = (
        await conn.execute(
            select(r.id).where(r.kind == "fingerprint", r.value == key, r.stream_id == stream_id)
        )
    ).first()
    rule_id: int | None = None
    if existing is None:
        rule_id = (
            await conn.execute(
                insert(ignore_rules)
                .values(
                    kind="fingerprint",
                    stream_id=stream_id,
                    value=key,
                    created_ms=now_ms,
                    note=reason,
                )
                .returning(ignore_rules.c.id)
            )
        ).scalar_one()
    # With the rule already there, an issue still open (one the owner reopened, or that a run
    # wrote just before the rule) is resolved all the same.
    before = await _resolve(conn, issue_id, now_ms)
    if before is not None or existing is None:
        made_by = {} if before is None else {"from": str(before)}
        detail = BY_OWNER | _why(reason, why) | (made_by if proposal else {}) | _from(proposal)
        await _event(conn, issue_id, now_ms, "ignored", detail)
    return Ignored.DONE, rule_id


async def stream_exists(conn: AsyncConnection, stream_id: int) -> bool:
    found = await conn.execute(select(streams.c.id).where(streams.c.id == stream_id))
    return found.first() is not None


def rule_problem(*, kind: str, stream_id: int | None, value: str, note: str | None) -> str | None:
    """What is wrong with a rule as given, short of its stream, which only the database can be
    asked about: a fixed sentence, or the pattern's own problem, which never repeats it."""
    if kind == "stream" and stream_id is None:
        return CHOOSE_STREAM
    if kind == "regex":
        try:
            patterns.compile_user_pattern(value)
        except patterns.PatternProblem as problem:
            return str(problem)
    if note is not None and len(note) > MAX_RULE_NOTE_CHARS:
        return RULE_NOTE_TOO_LONG
    return None


async def add_rule(
    conn: AsyncConnection,
    *,
    kind: str,
    stream_id: int | None,
    value: str,
    note: str | None,
    now_ms: int,
    proposal: int | None = None,
) -> tuple[RuleView, int]:
    """Add a rule and resolve the open log issues it ignores, in one transaction; the rule and
    how many issues it resolved."""
    view, resolved = await add_rule_resolving(
        conn,
        kind=kind,
        stream_id=stream_id,
        value=value,
        note=note,
        now_ms=now_ms,
        proposal=proposal,
    )
    return view, len(resolved)


async def add_rule_resolving(
    conn: AsyncConnection,
    *,
    kind: str,
    stream_id: int | None,
    value: str,
    note: str | None,
    now_ms: int,
    proposal: int | None = None,
) -> tuple[RuleView, list[int]]:
    """Add a rule and resolve the open log issues it ignores, in one transaction; the rule and
    the issues it resolved.

    A rule is also met at the next run, which stops counting what it ignores, but an issue
    already open would stay open with its count frozen. A pattern that is broader than the
    owner meant resolves more than they wanted, and one the pattern found only in the issue's
    title can open again if it happens again.
    """
    rule_id = await store.insert_rule(
        conn, kind=kind, stream_id=stream_id, value=value, note=note, now_ms=now_ms
    )
    resolved: list[int] = []
    # A stream rule without a stream is refused by the route; read here as every stream, it
    # would resolve every open log issue.
    if kind == "stream" and stream_id is not None:
        resolved = await _resolve_matching(conn, stream_id, None, now_ms, proposal)
    elif kind == "regex":
        resolved = await _resolve_matching(conn, stream_id, value, now_ms, proposal)
    view = _view((await conn.execute(_rules_query().where(ignore_rules.c.id == rule_id))).one())
    return view, resolved


async def _resolve_matching(
    conn: AsyncConnection,
    stream_id: int | None,
    pattern: str | None,
    now_ms: int,
    proposal: int | None,
) -> list[int]:
    """Resolve the open log issues of a stream, or those a pattern finds in their title or any
    stored sample (on the stream, or on any when `stream_id` is None); which.

    An observation is never resolved by a rule: it says what a system did, not what it logged.
    The whole pass, reads and resolves and matching alike, has the one deadline of
    `patterns.RULE_BUDGET_S`, checked before every chunk, issue and line. It holds the write
    lock, which a run waits for no longer than the engine's 5 s busy timeout, so a second is
    well inside it even with the last line's own 50 ms limit and the commit.
    """
    c = issues.c
    where = [c.kind == "log", c.stream_id.is_not(None), c.status != str(Status.RESOLVED)]
    if stream_id is not None:
        where.append(c.stream_id == stream_id)
    deadline = _monotonic() + patterns.RULE_BUDGET_S
    resolved: list[int] = []
    if pattern is None:
        rows = await conn.execute(
            select(c.id).where(*where).order_by(c.id).limit(store.MAX_OPEN_ISSUES)
        )
        for issue_id in list(rows.scalars()):
            if _monotonic() > deadline:
                break
            if await _ignored(conn, issue_id, now_ms, proposal):
                resolved.append(issue_id)
        return resolved
    try:
        compiled = patterns.compile_user_pattern(pattern)
    except patterns.PatternProblem:
        return []
    last_id, looked_at = 0, 0
    while looked_at < MAX_RULE_ISSUES and _monotonic() <= deadline:
        chunk = list(
            await conn.execute(
                select(c.id, c.title)
                .where(*where, c.id > last_id)
                .order_by(c.id)
                .limit(min(RULE_CHUNK, MAX_RULE_ISSUES - looked_at))
            )
        )
        if not chunk:
            break
        last_id, looked_at = chunk[-1].id, looked_at + len(chunk)
        texts: dict[int, list[str]] = {row.id: [row.title] for row in chunk}
        s = issue_samples.c
        for issue_id, text in await conn.execute(
            select(s.issue_id, func.substr(s.text, 1, _SAMPLE_CHARS))
            .where(s.issue_id.in_(texts))
            .order_by(s.issue_id, s.id)
        ):
            texts[issue_id].append(text)
        for issue_id, candidates in texts.items():
            found = False
            for text in candidates:
                if _monotonic() > deadline:
                    return resolved
                try:
                    found = patterns.search(compiled, text)
                except TimeoutError:
                    # The line is passed over, as the runner passes one over: it is neither a
                    # match nor a reason to refuse the rule.
                    found = False
                if found:
                    break
            if found and await _ignored(conn, issue_id, now_ms, proposal):
                resolved.append(issue_id)
    return resolved


async def _ignored(conn: AsyncConnection, issue_id: int, now_ms: int, proposal: int | None) -> bool:
    before = await _resolve(conn, issue_id, now_ms)
    if before is None:
        return False
    # For a rule an accepted proposal added, the status it had, so that the proposal's Undo can
    # reopen what the rule resolved, as it was.
    detail = BY_OWNER | ({} if proposal is None else {"from": str(before), "proposal": proposal})
    await _event(conn, issue_id, now_ms, "ignored", detail)
    return True


async def delete_rule(conn: AsyncConnection, rule_id: int) -> bool:
    result = await conn.execute(delete(ignore_rules).where(ignore_rules.c.id == rule_id))
    return result.rowcount > 0


def _rules_query() -> Any:
    r = ignore_rules.c
    made_from = and_(
        r.kind == "fingerprint",
        issues.c.kind == "log",
        issues.c.stream_id == r.stream_id,
        issues.c.key == r.value,
    )
    return (
        select(
            r.id,
            r.kind,
            r.value,
            r.stream_id,
            streams.c.name.label("stream_name"),
            sources.c.name.label("host"),
            r.note,
            r.created_ms,
            r.problem,
            r.matches,
            r.last_matched_ms,
            func.coalesce(r.counted_from_ms, r.created_ms).label("counted_from_ms"),
            issues.c.id.label("issue_id"),
            issues.c.title,
        )
        .outerjoin(streams, streams.c.id == r.stream_id)
        .outerjoin(sources, sources.c.id == streams.c.source_id)
        .outerjoin(issues, made_from)
    )


def _view(row: Any) -> RuleView:
    return RuleView(
        id=row.id,
        kind=row.kind,
        value=row.value,
        stream=None if row.stream_id is None else Ref(row.stream_id, row.stream_name),
        note=row.note,
        created_ms=row.created_ms,
        problem=row.problem,
        issue=None if row.issue_id is None else IssueRef(row.issue_id, row.title),
        host=row.host,
        matches=row.matches,
        last_matched_ms=row.last_matched_ms,
        counted_from_ms=row.counted_from_ms,
    )


async def list_rules(conn: AsyncConnection) -> list[RuleView]:
    rows = await conn.execute(_rules_query().order_by(ignore_rules.c.id).limit(MAX_LISTED_RULES))
    return [_view(row) for row in rows]
