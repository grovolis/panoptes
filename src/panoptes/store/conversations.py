"""The owner's conversations with the model: one open thread for an issue, a story, or the
issues of one source that share a topic, and the turns of each."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import ColumnElement, func, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    conversation_turns,
    conversations,
    issue_events,
    issue_samples,
    issues,
    model_calls,
)

Role = Literal["owner", "model", "context"]


@dataclass(frozen=True)
class IssueSubject:
    issue_id: int


@dataclass(frozen=True)
class StorySubject:
    story_id: int


@dataclass(frozen=True)
class TopicSubject:
    source_id: int
    # In lower case, as the Issues table groups a topic.
    topic_key: str


type Subject = IssueSubject | StorySubject | TopicSubject


@dataclass(frozen=True)
class Thread:
    id: int
    member_ids: tuple[int, ...]
    data: str
    privacy: str
    # Token to (kind, value), for each placeholder the data handed out under Strict.
    hidden: Mapping[str, tuple[str, str]]
    model: str
    created_ms: int
    updated_ms: int
    closed_ms: int | None
    turns_used: int
    cost_micro: int


@dataclass(frozen=True)
class TurnRow:
    id: int
    role: Role
    text: str
    at_ms: int
    offer: Mapping[str, Any] | None = None
    offer_state: str | None = None


def _where(subject: Subject) -> ColumnElement[bool]:
    c = conversations.c
    match subject:
        case IssueSubject(issue_id):
            return c.issue_id == issue_id
        case StorySubject(story_id):
            return c.story_id == story_id
        case TopicSubject(source_id, topic_key):
            return (c.source_id == source_id) & (c.topic_key == topic_key)


def _values(subject: Subject) -> dict[str, Any]:
    match subject:
        case IssueSubject(issue_id):
            return {"issue_id": issue_id}
        case StorySubject(story_id):
            return {"story_id": story_id}
        case TopicSubject(source_id, topic_key):
            return {"source_id": source_id, "topic_key": topic_key}


def _hidden(value: object) -> dict[str, tuple[str, str]]:
    if not isinstance(value, dict):
        return {}
    return {
        str(token): (str(pair[0]), str(pair[1]))
        for token, pair in value.items()
        if isinstance(pair, list | tuple) and len(pair) == 2
    }


def _thread(row: Any) -> Thread:
    members = row.member_ids if isinstance(row.member_ids, list) else []
    return Thread(
        id=row.id,
        member_ids=tuple(int(i) for i in members if isinstance(i, int)),
        data=row.data,
        privacy=row.privacy,
        hidden=_hidden(row.hidden),
        model=row.model,
        created_ms=row.created_ms,
        updated_ms=row.updated_ms,
        closed_ms=row.closed_ms,
        turns_used=row.turns_used,
        cost_micro=row.cost_micro,
    )


async def open_thread(conn: AsyncConnection, subject: Subject) -> Thread | None:
    row = (
        await conn.execute(
            select(conversations)
            .where(_where(subject), conversations.c.closed_ms.is_(None))
            .order_by(conversations.c.id.desc())
            .limit(1)
        )
    ).first()
    return None if row is None else _thread(row)


async def closed_threads(conn: AsyncConnection, subject: Subject) -> list[Thread]:
    """The threads Start again closed, newest first."""
    rows = await conn.execute(
        select(conversations)
        .where(_where(subject), conversations.c.closed_ms.is_not(None))
        .order_by(conversations.c.id.desc())
    )
    return [_thread(row) for row in rows]


async def start(
    conn: AsyncConnection,
    subject: Subject,
    *,
    member_ids: Sequence[int],
    data: str,
    privacy: str,
    hidden: Mapping[str, tuple[str, str]],
    model: str,
    now_ms: int,
) -> int:
    result = await conn.execute(
        insert(conversations).values(
            **_values(subject),
            member_ids=list(member_ids),
            data=data,
            privacy=privacy,
            hidden={token: list(pair) for token, pair in hidden.items()},
            model=model,
            created_ms=now_ms,
            updated_ms=now_ms,
        )
    )
    key = result.inserted_primary_key
    if key is None:
        raise RuntimeError("The conversation was not kept.")
    return int(key[0])


async def turns(conn: AsyncConnection, conversation_id: int) -> list[TurnRow]:
    c = conversation_turns.c
    rows = await conn.execute(
        select(c.id, c.role, c.text, c.at_ms, c.offer, c.offer_state)
        .where(c.conversation_id == conversation_id)
        .order_by(c.id)
    )
    return [
        TurnRow(
            row.id,
            row.role,
            row.text,
            row.at_ms,
            row.offer if isinstance(row.offer, dict) else None,
            row.offer_state,
        )
        for row in rows
    ]


OfferState = Literal["accepted", "declined"]


async def decide(
    conn: AsyncConnection, turn_id: int, state: OfferState, now_ms: int
) -> bool | None:
    """Mark an open offer accepted or declined; None when there is no such turn with an offer,
    False when it was decided already."""
    c = conversation_turns.c
    found = await conn.scalar(select(c.offer_state).where(c.id == turn_id, c.offer.is_not(None)))
    if found is None:
        return None
    if found != "open":
        return False
    await conn.execute(
        update(conversation_turns)
        .where(c.id == turn_id)
        .values(offer_state=state, decided_ms=now_ms)
    )
    return True


async def add_exchange(
    conn: AsyncConnection,
    conversation_id: int,
    *,
    question: str,
    answer: str,
    call_id: int,
    now_ms: int,
    offer: Mapping[str, Any] | None = None,
) -> None:
    """The owner's question and the model's answer, kept together: a question that got no answer
    is not kept, so the owner can ask it again as it was."""
    await conn.execute(
        insert(conversation_turns),
        [
            {
                "conversation_id": conversation_id,
                "role": "owner",
                "text": question,
                "at_ms": now_ms,
                # Every row names every column, since a batch takes its columns from the first.
                "call_id": None,
                "offer": None,
                "offer_state": None,
            },
            {
                "conversation_id": conversation_id,
                "role": "model",
                "text": answer,
                "at_ms": now_ms,
                "call_id": call_id,
                "offer": None if offer is None else dict(offer),
                "offer_state": None if offer is None else "open",
            },
        ],
    )
    await conn.execute(
        update(conversations)
        .where(conversations.c.id == conversation_id)
        .values(turns_used=conversations.c.turns_used + 1, updated_ms=now_ms)
    )


async def add_cost(conn: AsyncConnection, conversation_id: int, micro: int) -> None:
    await conn.execute(
        update(conversations)
        .where(conversations.c.id == conversation_id)
        .values(cost_micro=conversations.c.cost_micro + micro)
    )


async def call_cost(conn: AsyncConnection, call_id: int) -> int:
    """What a settled call cost, or nothing for one pruned already."""
    cost = await conn.scalar(select(model_calls.c.cost_micro).where(model_calls.c.id == call_id))
    return int(cost or 0)


async def close(conn: AsyncConnection, subject: Subject, now_ms: int) -> bool:
    """Close the subject's open thread, keeping it; whether there was one."""
    result = await conn.execute(
        update(conversations)
        .where(_where(subject), conversations.c.closed_ms.is_(None))
        .values(closed_ms=now_ms)
    )
    return result.rowcount > 0


# What an issue's history tells a conversation, by Panoptes's own words for each.
HISTORY_TYPES = (
    "created",
    "verdict",
    "alert_sent",
    "escalated",
    "muted",
    "unmuted",
    "pinned",
    "ignored",
    "resolved",
    "returned",
    "reopened",
)
_BY = frozenset({"owner", "hub", "assistant", "model", "rule", "night"})
_SEVERITIES = frozenset({"ignore", "digest", "alert"})
HISTORY_LIMIT = 30


@dataclass(frozen=True)
class Happened:
    type: str
    at_ms: int
    by: str | None
    gave_reason: bool
    severity: str | None


async def history(conn: AsyncConnection, issue_id: int) -> list[Happened]:
    """The newest of the issue's events a conversation tells, oldest first, with none of the text
    any of them holds: the owner's reasons go only where the owner typed them."""
    c = issue_events.c
    rows = (
        await conn.execute(
            select(c.type, c.at_ms, c.detail)
            .where(c.issue_id == issue_id, c.type.in_(HISTORY_TYPES))
            .order_by(c.at_ms.desc(), c.id.desc())
            .limit(HISTORY_LIMIT)
        )
    ).all()
    found: list[Happened] = []
    for row in reversed(rows):
        detail = row.detail if isinstance(row.detail, dict) else {}
        by = detail.get("by")
        severity = detail.get("severity")
        found.append(
            Happened(
                type=row.type,
                at_ms=row.at_ms,
                by=by if by in _BY else None,
                gave_reason=bool(detail.get("reason")),
                severity=severity if row.type == "verdict" and severity in _SEVERITIES else None,
            )
        )
    return found


async def calls_in_hour(conn: AsyncConnection, job: str, now_ms: int) -> int:
    """The calls of `job` reserved across the hub in the hour before `now_ms`, answered or not."""
    c = model_calls.c
    count = await conn.scalar(
        select(func.count())
        .select_from(model_calls)
        .where(c.job == job, c.at_ms > now_ms - 3_600_000, c.at_ms <= now_ms)
    )
    return int(count or 0)


@dataclass(frozen=True)
class Held:
    """The assessment an issue holds now: its severity under the pins, and the verdict's words."""

    severity: str | None
    action: str | None
    summary: str
    cause: str
    next_step: str


async def held(conn: AsyncConnection, issue_id: int) -> Held | None:
    row = (
        await conn.execute(
            select(issues.c.severity, issues.c.verdict).where(issues.c.id == issue_id)
        )
    ).first()
    if row is None or not isinstance(row.verdict, dict):
        return None
    verdict = row.verdict

    def words(key: str) -> str:
        value = verdict.get(key)
        return value if isinstance(value, str) else ""

    action = verdict.get("action")
    return Held(
        severity=row.severity if row.severity in _SEVERITIES else None,
        action=action if isinstance(action, str) else None,
        summary=words("summary"),
        cause=words("cause"),
        next_step=words("next_step"),
    )


async def topic_key(conn: AsyncConnection, topic: str) -> str:
    """A topic as a thread is keyed by it: in lower case as SQLite folds it, which is how the
    Issues table groups topics, and not as Python folds it."""
    return str(await conn.scalar(select(func.lower(literal(topic.strip())))))


async def follow_merge(conn: AsyncConnection, merged: str, into: str) -> None:
    """Move every topic group's thread on `merged` to `into`, both keyed as `topic_key` keys
    them, as the tidy-up merges the topics; a thread that meets an open one on the same host's
    `into` is closed, kept and listed under it, as Start again would leave it."""
    c = conversations.c
    rows = (
        await conn.execute(
            select(c.id, c.source_id, c.closed_ms, c.updated_ms).where(c.topic_key == merged)
        )
    ).all()
    for row in rows:
        values: dict[str, Any] = {"topic_key": into}
        if row.closed_ms is None:
            other = await conn.scalar(
                select(c.id).where(
                    c.source_id == row.source_id, c.topic_key == into, c.closed_ms.is_(None)
                )
            )
            if other is not None:
                values["closed_ms"] = row.updated_ms
        await conn.execute(update(conversations).where(c.id == row.id).values(**values))


async def has_context(conn: AsyncConnection, conversation_id: int) -> bool:
    c = conversation_turns.c
    found = await conn.scalar(
        select(c.id).where(c.conversation_id == conversation_id, c.role == "context").limit(1)
    )
    return found is not None


async def add_context(conn: AsyncConnection, conversation_id: int, text: str, now_ms: int) -> bool:
    """Lines Panoptes sends on the owner's word, which go with the next question and every one
    after it, once in a conversation: False when it has some. A question is not counted for them."""
    c = conversation_turns.c
    # In one statement, since a question and the button for the logs may both be adding some.
    already = (
        select(literal(1)).where(c.conversation_id == conversation_id, c.role == "context").exists()
    )
    added = await conn.execute(
        insert(conversation_turns).from_select(
            ["conversation_id", "role", "text", "at_ms"],
            select(
                literal(conversation_id), literal("context"), literal(text), literal(now_ms)
            ).where(~already),
        )
    )
    if added.rowcount == 0:
        return False
    await conn.execute(
        update(conversations).where(conversations.c.id == conversation_id).values(updated_ms=now_ms)
    )
    return True


async def newest_sample_ms(conn: AsyncConnection, issue_id: int) -> int | None:
    c = issue_samples.c
    found = await conn.scalar(select(func.max(c.at_ms)).where(c.issue_id == issue_id))
    return None if found is None else int(found)


async def offered(conn: AsyncConnection, turn_id: int, issue_id: int, actions: set[str]) -> bool:
    """Whether the turn offered one of `actions` for the issue, so that the owner's taking it
    can be told as done after a conversation."""
    offer = await conn.scalar(
        select(conversation_turns.c.offer).where(conversation_turns.c.id == turn_id)
    )
    if not isinstance(offer, dict) or offer.get("kind") != "action":
        return False
    ids = offer.get("issue_ids")
    return offer.get("action") in actions and isinstance(ids, list) and issue_id in ids


async def mark_after(conn: AsyncConnection, issue_id: int, event_type: str) -> None:
    """Say on the issue's newest event of `event_type`, just written, that the owner took it
    from a conversation's offer."""
    e = issue_events.c
    newest = await conn.scalar(
        select(e.id)
        .where(e.issue_id == issue_id, e.type == event_type)
        .order_by(e.id.desc())
        .limit(1)
    )
    if newest is not None:
        await conn.execute(
            update(issue_events)
            .where(e.id == newest)
            .values(detail=func.json_set(e.detail, "$.after", "conversation"))
        )
