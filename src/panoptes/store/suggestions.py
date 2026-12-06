import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import Any, Protocol

from sqlalchemy import Row, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import grants, proposal_submissions, sources, streams, suggestions
from panoptes.store.grants import live, lock_live

DAY_MS = 86_400_000

# How long a dismissed or lapsed key is left alone, and how long every decided row is kept: the
# same stretch serves the memory of a dismissal and the owner's chance to undo an acceptance.
DISMISS_MEMORY_MS = 90 * DAY_MS
# An open suggestion nobody has looked at for this long is more likely stale than wanted.
OPEN_LIFE_MS = 30 * DAY_MS
# What one producer may add in a day, so that a bad night cannot bury the page.
DAILY_CAP = 3
# A kind whose night needs another cap registers it here when its module is imported.
CAPS: dict[str, int] = {}
# The stretch the cap counts back over. The nightly step runs once a day but anywhere in a 30 s
# tick, or later after downtime, so a full day would often still hold last night's suggestions.
CAP_WINDOW_MS = 20 * 3_600_000
# The most the page lists in each of its two parts; the rest of the open ones are counted.
SHOWN = 20
RECENT_MS = 7 * DAY_MS
# The kinds an assistant proposes through `/mcp` begin so. Each is frozen: what the owner reviews is
# what Accept applies, so an open one is never refreshed, and an Undo closes it rather than
# opening it again, since an assistant's proposal stands only once, on the day it was made.
ASSISTANT_PREFIX = "mcp_"
# The caps on assistants' proposals: those still open for one grant, and those made in a day
# across every grant, counted in `proposal_submissions` so that deciding one frees no room.
OPEN_PER_GRANT = 10
SUBMISSIONS_PER_DAY = 20
SUBMISSIONS_KEPT_MS = 7 * DAY_MS

WRONG_STATE_ACCEPT = "This suggestion has already been decided."
WRONG_STATE_UNDO = "There is no decision on this suggestion to undo."
NO_APPLIER = "Panoptes no longer knows how to apply this suggestion."
UNDO_GONE = "This can no longer be undone."
NOTHING_LEFT = "Undone, though nothing of it was left to take back: it had changed since."
NOT_REOPENED = (
    "An assistant's proposal is not opened again once decided; ask the assistant for it again."
)


class Status(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    DISMISSED = "dismissed"
    EXPIRED = "expired"
    # Nobody looked at it for OPEN_LIFE_MS. Unlike EXPIRED, whose evidence is gone and which may be
    # offered again at once, it is remembered like a dismissal and never shown as a decision.
    LAPSED = "lapsed"
    SUPERSEDED = "superseded"
    # An assistant's proposal whose acceptance the owner took back: closed, never open again.
    UNDONE = "undone"


@dataclass(frozen=True)
class Proposed:
    dedupe_key: str
    title: str
    why: str
    proposal: Mapping[str, Any]
    evidence: Mapping[str, Any]
    strength: float = 0.0
    source_id: int | None = None
    stream_id: int | None = None
    issue_id: int | None = None
    rule_id: int | None = None


@dataclass(frozen=True)
class Suggestion:
    id: int
    kind: str
    dedupe_key: str
    title: str
    why: str
    proposal: dict[str, Any]
    evidence: dict[str, Any]
    status: Status
    created_ms: int
    decided_ms: int | None
    applied: dict[str, Any] | None
    revision: int
    source_id: int | None
    stream_id: int | None
    issue_id: int | None
    rule_id: int | None
    # The grant whose assistant proposed it, while that grant is kept.
    grant_id: int | None = None


def by_assistant(kind: str) -> bool:
    return kind.startswith(ASSISTANT_PREFIX)


@dataclass(frozen=True)
class Listing:
    open: list[Suggestion]
    open_total: int
    recent: list[Suggestion]


class NotApplicable(Exception):
    def __init__(self, sentence: str) -> None:
        super().__init__(sentence)
        self.sentence = sentence


# What every kind's applier must keep to. It runs on the connection of the accept or undo
# transaction, so it opens no transaction of its own and calls no store function that takes an
# engine, or its writes would escape the rollback. `apply` returns JSON-serialisable data that is
# enough for `undo`. A proposal that can no longer apply raises NotApplicable with a fixed
# sentence for the owner; anything else is a server error and leaves the suggestion open. `undo`
# runs long after `apply`, so it must cope with the subject having changed since; it may say
# whether it reverted anything, False when nothing of the change was left to take back.
class Applier(Protocol):
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]: ...

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> bool | None: ...


# Each kind's module registers its applier here when it is imported.
APPLIERS: dict[str, Applier] = {}


class Outcome(Enum):
    DONE = "done"
    NO_SUCH = "no_such"
    WRONG_STATE = "wrong_state"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True)
class Decided:
    outcome: Outcome
    sentence: str | None = None
    # The row as the decision left it, read in its own transaction, so that what the owner is
    # shown, and an Undo built from it, is that decision and never a later one. Only when DONE.
    suggestion: Suggestion | None = None


def _suggestion(row: Row[Any]) -> Suggestion:
    return Suggestion(
        id=row.id,
        kind=row.kind,
        dedupe_key=row.dedupe_key,
        title=row.title,
        why=row.why,
        proposal=row.proposal,
        evidence=row.evidence,
        status=Status(row.status),
        created_ms=row.created_ms,
        decided_ms=row.decided_ms,
        applied=row.applied,
        revision=row.revision,
        source_id=row.source_id,
        stream_id=row.stream_id,
        issue_id=row.issue_id,
        rule_id=row.rule_id,
        grant_id=row.grant_id,
    )


# Every change of status takes the next revision; refreshing an open row's wording does not, so
# that a page left open across the night can still decide what it shows.
_NEXT = suggestions.c.revision + 1


def _plain(value: Mapping[str, Any]) -> dict[str, Any]:
    """The value as the database gives it back, so that a proposal is compared with what was
    stored rather than with the types a producer happened to build it from."""
    plain: dict[str, Any] = json.loads(json.dumps(value))
    return plain


@dataclass(frozen=True)
class Offered:
    taken: int
    # New proposals the cap had no room for, which are not stored anywhere.
    crowded: int


async def room(conn: AsyncConnection, kind: str, now_ms: int) -> int:
    """How many more of the kind the cap lets in at `now_ms`."""
    made_today = await conn.scalar(
        select(func.count())
        .select_from(suggestions)
        .where(suggestions.c.kind == kind, suggestions.c.created_ms > now_ms - CAP_WINDOW_MS)
    )
    return max(CAPS.get(kind, DAILY_CAP) - (made_today or 0), 0)


async def offer(conn: AsyncConnection, kind: str, proposed: Sequence[Proposed], now_ms: int) -> int:
    return (await offer_counted(conn, kind, proposed, now_ms)).taken


async def offer_counted(
    conn: AsyncConnection, kind: str, proposed: Sequence[Proposed], now_ms: int
) -> Offered:
    if by_assistant(kind):
        # This path refreshes an open row's words, which a frozen proposal must never have.
        raise ValueError("An assistant's proposal is offered with offer_frozen.")
    best: dict[str, Proposed] = {}
    for candidate in proposed:
        held = best.get(candidate.dedupe_key)
        if held is None or candidate.strength > held.strength:
            best[candidate.dedupe_key] = candidate
    if not best:
        return Offered(taken=0, crowded=0)
    keys = list(best)
    forgotten = now_ms - DISMISS_MEMORY_MS
    dismissed = set(
        await conn.scalars(
            select(suggestions.c.dedupe_key).where(
                suggestions.c.kind == kind,
                suggestions.c.dedupe_key.in_(keys),
                suggestions.c.status.in_((Status.DISMISSED, Status.LAPSED)),
                suggestions.c.decided_ms > forgotten,
            )
        )
    )
    open_rows = {
        row.dedupe_key: row
        for row in await conn.execute(
            select(suggestions.c.id, suggestions.c.dedupe_key, suggestions.c.proposal).where(
                suggestions.c.kind == kind,
                suggestions.c.dedupe_key.in_(keys),
                suggestions.c.status == Status.OPEN,
            )
        )
    }
    fresh: list[Proposed] = []
    outdated: list[int] = []
    for key, candidate in best.items():
        if key in dismissed:
            continue
        held_row = open_rows.get(key)
        if held_row is None or held_row.proposal != _plain(candidate.proposal):
            fresh.append(candidate)
            if held_row is not None:
                outdated.append(held_row.id)
            continue
        # The same change on firmer or newer facts: the owner should read the latest account of
        # it, but it keeps its age and takes no room under the cap.
        await conn.execute(
            update(suggestions)
            .where(suggestions.c.id == held_row.id)
            .values(title=candidate.title, why=candidate.why, evidence=_plain(candidate.evidence))
        )
    # The producer no longer proposes these changes, so none stays acceptable, even when the cap
    # leaves its replacement for another night.
    if outdated:
        await conn.execute(
            update(suggestions)
            .where(suggestions.c.id.in_(outdated))
            .values(status=Status.SUPERSEDED, decided_ms=now_ms, revision=_NEXT)
        )
    # The sort is stable, so that proposals of equal strength keep the order the producer gave.
    taken = sorted(fresh, key=lambda candidate: -candidate.strength)[
        : await room(conn, kind, now_ms)
    ]
    for candidate in taken:
        await conn.execute(
            insert(suggestions).values(
                kind=kind,
                dedupe_key=candidate.dedupe_key,
                title=candidate.title,
                why=candidate.why,
                proposal=_plain(candidate.proposal),
                evidence=_plain(candidate.evidence),
                status=Status.OPEN,
                created_ms=now_ms,
                source_id=candidate.source_id,
                stream_id=candidate.stream_id,
                issue_id=candidate.issue_id,
                rule_id=candidate.rule_id,
            )
        )
    return Offered(taken=len(taken), crowded=len(fresh) - len(taken))


async def retire(conn: AsyncConnection, kind: str, holding: Collection[str], now_ms: int) -> int:
    result = await conn.execute(
        update(suggestions)
        .where(
            suggestions.c.kind == kind,
            suggestions.c.status == Status.OPEN,
            suggestions.c.dedupe_key.not_in(list(holding)),
        )
        .values(status=Status.EXPIRED, decided_ms=now_ms, revision=_NEXT)
    )
    return result.rowcount


class Submitted(Enum):
    TAKEN = "taken"
    # The grant has the same proposal open already, which is answered and not counted again.
    AGAIN = "again"
    # The grant was revoked or ran out between its call being let in and now.
    ENDED = "ended"
    OPEN_FULL = "open_full"
    DAY_FULL = "day_full"


@dataclass(frozen=True)
class Submission:
    outcome: Submitted
    suggestion_id: int | None = None


async def offer_frozen(
    conn: AsyncConnection, kind: str, proposed: Proposed, *, grant_id: int, now_ms: int
) -> Submission:
    """Store an assistant's proposal for the owner, within the caps, or say why not.

    The grant's row is written first, so that this transaction holds the write lock before it
    counts: two calls at once, or a revocation beside one, are taken one after the other, and the
    counts read are still the counts when the row goes in.
    """
    if not by_assistant(kind):
        raise ValueError(f"{kind} is not an assistant's kind.")
    if not await lock_live(conn, grant_id, now_ms):
        return Submission(Submitted.ENDED)
    s = suggestions.c
    held = await conn.scalar(
        select(s.id).where(
            s.kind == kind, s.dedupe_key == proposed.dedupe_key, s.status == Status.OPEN
        )
    )
    if held is not None:
        return Submission(Submitted.AGAIN, int(held))
    still_open = await conn.scalar(
        select(func.count())
        .select_from(suggestions)
        .where(s.grant_id == grant_id, s.status == Status.OPEN)
    )
    if (still_open or 0) >= OPEN_PER_GRANT:
        return Submission(Submitted.OPEN_FULL)
    if await _made_today(conn, now_ms) >= SUBMISSIONS_PER_DAY:
        return Submission(Submitted.DAY_FULL)
    made = await conn.execute(
        insert(suggestions)
        .values(
            kind=kind,
            dedupe_key=proposed.dedupe_key,
            title=proposed.title,
            why=proposed.why,
            proposal=_plain(proposed.proposal),
            evidence=_plain(proposed.evidence),
            status=Status.OPEN,
            created_ms=now_ms,
            source_id=proposed.source_id,
            stream_id=proposed.stream_id,
            issue_id=proposed.issue_id,
            rule_id=proposed.rule_id,
            grant_id=grant_id,
        )
        .returning(s.id)
    )
    suggestion_id = int(made.scalar_one())
    await conn.execute(
        insert(proposal_submissions).values(grant_id=grant_id, kind=kind, at_ms=now_ms)
    )
    return Submission(Submitted.TAKEN, suggestion_id)


async def count_refusal(
    conn: AsyncConnection, kind: str, *, grant_id: int, now_ms: int
) -> Submitted:
    """Count a proposal refused for what only the hub could tell, as a submission of the day, so
    that guesses of that kind are bounded with the rest; ENDED or DAY_FULL when not counted."""
    if not await lock_live(conn, grant_id, now_ms):
        return Submitted.ENDED
    if await _made_today(conn, now_ms) >= SUBMISSIONS_PER_DAY:
        return Submitted.DAY_FULL
    await conn.execute(
        insert(proposal_submissions).values(grant_id=grant_id, kind=kind, at_ms=now_ms)
    )
    return Submitted.TAKEN


async def _made_today(conn: AsyncConnection, now_ms: int) -> int:
    today = await conn.scalar(
        select(func.count())
        .select_from(proposal_submissions)
        .where(proposal_submissions.c.at_ms > now_ms - DAY_MS)
    )
    return int(today or 0)


async def tidy(conn: AsyncConnection, now_ms: int) -> None:
    # A grant that ran out was never revoked, which would have expired these with it.
    ended = select(grants.c.id).where(~live(now_ms))
    await conn.execute(
        update(suggestions)
        .where(suggestions.c.status == Status.OPEN, suggestions.c.grant_id.in_(ended))
        .values(status=Status.EXPIRED, decided_ms=now_ms, revision=_NEXT)
    )
    await conn.execute(
        update(suggestions)
        .where(
            suggestions.c.status == Status.OPEN,
            suggestions.c.created_ms < now_ms - OPEN_LIFE_MS,
        )
        .values(status=Status.LAPSED, decided_ms=now_ms, revision=_NEXT)
    )
    await conn.execute(
        delete(suggestions).where(suggestions.c.decided_ms < now_ms - DISMISS_MEMORY_MS)
    )
    await conn.execute(
        delete(proposal_submissions).where(
            proposal_submissions.c.at_ms < now_ms - SUBMISSIONS_KEPT_MS
        )
    )


async def get(conn: AsyncConnection, suggestion_id: int) -> Suggestion | None:
    row = (
        await conn.execute(select(suggestions).where(suggestions.c.id == suggestion_id))
    ).one_or_none()
    return None if row is None else _suggestion(row)


async def open_count(conn: AsyncConnection) -> int:
    count = await conn.scalar(
        select(func.count()).select_from(suggestions).where(suggestions.c.status == Status.OPEN)
    )
    return count or 0


async def listing(conn: AsyncConnection, now_ms: int) -> Listing:
    opened = await conn.execute(
        select(suggestions)
        .where(suggestions.c.status == Status.OPEN)
        .order_by(suggestions.c.created_ms.desc(), suggestions.c.id.desc())
        .limit(SHOWN)
    )
    recent = await conn.execute(
        select(suggestions)
        .where(
            suggestions.c.status.in_(
                (Status.ACCEPTED, Status.DISMISSED, Status.EXPIRED, Status.UNDONE)
            ),
            suggestions.c.decided_ms > now_ms - RECENT_MS,
        )
        .order_by(suggestions.c.decided_ms.desc(), suggestions.c.id.desc())
        .limit(SHOWN)
    )
    return Listing(
        open=[_suggestion(row) for row in opened],
        open_total=await open_count(conn),
        recent=[_suggestion(row) for row in recent],
    )


async def _move(
    conn: AsyncConnection,
    suggestion_id: int,
    expected: Status,
    revision: int,
    **values: Any,
) -> Suggestion | None:
    """Change a row only if it is still as the caller saw it, and return it as changed, so that of
    two tabs deciding the same suggestion only one wins. The status alone cannot tell: the row may
    have been undone and decided again since, even within the same millisecond, so the caller also
    names the revision it saw."""
    row = (
        await conn.execute(
            update(suggestions)
            .where(
                suggestions.c.id == suggestion_id,
                suggestions.c.status == expected,
                suggestions.c.revision == revision,
            )
            .values(revision=_NEXT, **values)
            .returning(*suggestions.c)
        )
    ).one_or_none()
    return None if row is None else _suggestion(row)


async def accept(engine: AsyncEngine, suggestion_id: int, revision: int, now_ms: int) -> Decided:
    try:
        async with engine.begin() as conn:
            found = await get(conn, suggestion_id)
            if found is None:
                return Decided(Outcome.NO_SUCH)
            applier = APPLIERS.get(found.kind)
            if applier is None:
                if await _move(
                    conn,
                    suggestion_id,
                    Status.OPEN,
                    revision,
                    status=Status.EXPIRED,
                    decided_ms=now_ms,
                ):
                    return Decided(Outcome.NOT_APPLICABLE, NO_APPLIER)
                return Decided(Outcome.WRONG_STATE, WRONG_STATE_ACCEPT)
            if not await _move(
                conn,
                suggestion_id,
                Status.OPEN,
                revision,
                status=Status.ACCEPTED,
                decided_ms=now_ms,
            ):
                return Decided(Outcome.WRONG_STATE, WRONG_STATE_ACCEPT)
            applied = await applier.apply(conn, found, now_ms)
            # Read back after the applier, whose own writes may have changed the row.
            row = (
                await conn.execute(
                    update(suggestions)
                    .where(suggestions.c.id == suggestion_id)
                    .values(applied=applied)
                    .returning(*suggestions.c)
                )
            ).one()
            return Decided(Outcome.DONE, suggestion=_suggestion(row))
    except NotApplicable as refused:
        sentence = refused.sentence
    # Whatever the applier wrote went with the rolled-back transaction; the suggestion itself is
    # stale, so it leaves the open list rather than failing again on the next try.
    async with engine.begin() as conn:
        if not await _move(
            conn, suggestion_id, Status.OPEN, revision, status=Status.EXPIRED, decided_ms=now_ms
        ):
            return Decided(Outcome.WRONG_STATE, WRONG_STATE_ACCEPT)
    return Decided(Outcome.NOT_APPLICABLE, sentence)


async def dismiss(conn: AsyncConnection, suggestion_id: int, revision: int, now_ms: int) -> Decided:
    moved = await _move(
        conn, suggestion_id, Status.OPEN, revision, status=Status.DISMISSED, decided_ms=now_ms
    )
    if moved is not None:
        return Decided(Outcome.DONE, suggestion=moved)
    if await get(conn, suggestion_id) is None:
        return Decided(Outcome.NO_SUCH)
    return Decided(Outcome.WRONG_STATE, WRONG_STATE_ACCEPT)


class _Reoffered(Exception):
    pass


async def undo(engine: AsyncEngine, suggestion_id: int, revision: int, now_ms: int) -> Decided:
    try:
        async with engine.begin() as conn:
            return await _undo(conn, suggestion_id, revision, now_ms)
    except NotApplicable as refused:
        return Decided(Outcome.NOT_APPLICABLE, refused.sentence)
    except _Reoffered:
        return Decided(Outcome.WRONG_STATE, WRONG_STATE_UNDO)


async def _reopen(conn: AsyncConnection, found: Suggestion, now_ms: int) -> bool:
    # The owner's touch restarts the suggestion's life, so that tidy does not expire it at once.
    try:
        moved = await _move(
            conn,
            found.id,
            found.status,
            found.revision,
            status=Status.OPEN,
            created_ms=now_ms,
            decided_ms=None,
            applied=None,
        )
    except IntegrityError as clash:
        # A producer offered the key again after undo looked for one: the open row it made wins,
        # and raising rolls back the whole undo.
        raise _Reoffered from clash
    return moved is not None


async def _undo(conn: AsyncConnection, suggestion_id: int, revision: int, now_ms: int) -> Decided:
    found = await get(conn, suggestion_id)
    if found is None:
        return Decided(Outcome.NO_SUCH)
    if found.status not in (Status.ACCEPTED, Status.DISMISSED) or found.revision != revision:
        return Decided(Outcome.WRONG_STATE, WRONG_STATE_UNDO)
    if by_assistant(found.kind):
        return await _undo_proposal(conn, found, now_ms)
    reoffered = await conn.scalar(
        select(suggestions.c.id).where(
            suggestions.c.kind == found.kind,
            suggestions.c.dedupe_key == found.dedupe_key,
            suggestions.c.status == Status.OPEN,
            suggestions.c.id != suggestion_id,
        )
    )
    if reoffered is not None:
        return Decided(Outcome.WRONG_STATE, WRONG_STATE_UNDO)
    if found.status is Status.ACCEPTED:
        applier = APPLIERS.get(found.kind)
        if applier is None or found.applied is None:
            return Decided(Outcome.NOT_APPLICABLE, UNDO_GONE)
        # Claiming the row first means the applier only ever undoes the decision that was read.
        if not await _reopen(conn, found, now_ms):
            return Decided(Outcome.WRONG_STATE, WRONG_STATE_UNDO)
        await applier.undo(conn, found, found.applied, now_ms)
    elif not await _reopen(conn, found, now_ms):
        return Decided(Outcome.WRONG_STATE, WRONG_STATE_UNDO)
    # Read after the applier, whose own writes may have changed the row.
    return Decided(Outcome.DONE, suggestion=await get(conn, suggestion_id))


def undoable(suggestion: Suggestion) -> bool:
    """Whether Undo is offered: for an acceptance, or for a dismissal of anything but an
    assistant's proposal, which is never opened again."""
    if suggestion.status is Status.ACCEPTED:
        return True
    return suggestion.status is Status.DISMISSED and not by_assistant(suggestion.kind)


async def _undo_proposal(conn: AsyncConnection, found: Suggestion, now_ms: int) -> Decided:
    """Take back what accepting an assistant's proposal did, and close it for good. Opening it
    again would let a proposal outlive the grant that made it, and stand again outside the caps
    that counted it once."""
    if found.status is not Status.ACCEPTED:
        return Decided(Outcome.WRONG_STATE, NOT_REOPENED)
    applier = APPLIERS.get(found.kind)
    if applier is None or found.applied is None:
        return Decided(Outcome.NOT_APPLICABLE, UNDO_GONE)
    # Claimed first, as an Undo of any acceptance is, so that only the decision read is undone.
    if not await _move(
        conn, found.id, Status.ACCEPTED, found.revision, status=Status.UNDONE, decided_ms=now_ms
    ):
        return Decided(Outcome.WRONG_STATE, WRONG_STATE_UNDO)
    reverted = await applier.undo(conn, found, found.applied, now_ms)
    return Decided(
        Outcome.DONE,
        NOTHING_LEFT if reverted is False else None,
        suggestion=await get(conn, found.id),
    )


async def names(
    conn: AsyncConnection, shown: Sequence[Suggestion]
) -> tuple[dict[int, str], dict[int, str]]:
    """The names of the sources and streams that suggestions are about, by id."""
    source_ids = {s.source_id for s in shown if s.source_id is not None}
    stream_ids = {s.stream_id for s in shown if s.stream_id is not None}
    source_names = {
        row.id: row.name
        for row in await conn.execute(
            select(sources.c.id, sources.c.name).where(sources.c.id.in_(source_ids))
        )
    }
    stream_names = {
        row.id: row.name
        for row in await conn.execute(
            select(streams.c.id, streams.c.name).where(streams.c.id.in_(stream_ids))
        )
    }
    return source_names, stream_names
