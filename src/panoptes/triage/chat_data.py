"""The data section of a conversation's thread: what the model is told about the issue, the story
or the topic group it is asked about.

Each member is put through triage's own `build_request`, one stream at a time, so that every
string is redacted, hidden and cut by the one set of rules; the groups are then put together in one
document, labelled `g1` onwards in the order of the thread's members. A member that is only there
to show what began beside the issue asked about is marked `"role": "context"`. Every string added
here that came from logs or a model (an assessment's words, a story's or a topic's name) goes
through the same redaction and hiding; what is Panoptes's own (severities, actions, the history's
events) does not."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import issues
from panoptes.model.spend import Gate
from panoptes.pipeline.redact import Redactor
from panoptes.store import conversations as store
from panoptes.store import facts as facts_store
from panoptes.store import precedents
from panoptes.store import triage as triage_store
from panoptes.store.conversations import IssueSubject, StorySubject, Subject, TopicSubject
from panoptes.store.facts import FACTS_BYTES
from panoptes.store.maintenance import MAINTENANCE_LOOKBACK_MS, recent_events
from panoptes.store.stories import read_story, story_refs
from panoptes.store.triage import PendingIssue
from panoptes.triage.actions import Action
from panoptes.triage.phase import _rate
from panoptes.triage.privacy import build_hidden
from panoptes.triage.request import (
    FACT_SENT_BYTES,
    REQUEST_BYTES,
    SAMPLE_BYTES,
    TOPIC_BYTES,
    Sample,
    StreamRef,
    TriageGroup,
    build_request,
    hidden_with_names,
    iso_utc,
    redact_for_model,
)
from panoptes.triage.response import CAUSE_LIMIT, NEXT_STEP_LIMIT, SUMMARY_LIMIT

# As many as a story's words are written for.
MAX_MEMBERS = 12
# The issue asked about is given more of its lines than a member of a group is.
ISSUE_SAMPLES = 10
MEMBER_SAMPLES = 5
CONTEXT_SAMPLES = 2
# Each member's history, and the issue's alone when it is asked about by itself.
MEMBER_HISTORY = 10
# Facts from several hosts, measured as sent.
GROUP_FACTS_BYTES = 2 * FACTS_BYTES

Role = Literal["asked", "context"]


@dataclass(frozen=True)
class Member:
    issue_id: int
    role: Role


@dataclass(frozen=True)
class Members:
    """A thread's members in the order they are labelled, and what the data says of the whole."""

    members: tuple[Member, ...]
    # How many issues share the topic, when more do than are sent.
    total: int = 0


async def members_of(conn: AsyncConnection, subject: Subject, now_ms: int) -> Members | None:
    """None when the subject is not there to ask about."""
    match subject:
        case IssueSubject(issue_id):
            if await triage_store.issue_for_triage(conn, issue_id, 0) is None:
                return None
            asked = [Member(issue_id, "asked")]
            ref = (await story_refs(conn, [issue_id], now_ms=now_ms)).get(issue_id)
            if ref is None:
                return Members(tuple(asked))
            story = await read_story(conn, ref.id, now_ms=now_ms)
            beside = [
                Member(m.issue_id, "context")
                for m in (story.members if story is not None else [])
                if m.shown and m.issue_id != issue_id
            ]
            return Members(tuple(asked + beside[: MAX_MEMBERS - 1]))
        case StorySubject(story_id):
            story = await read_story(conn, story_id, now_ms=now_ms)
            if story is None or not story.members:
                return None
            shown = [m for m in story.members if m.shown] or story.members
            return Members(tuple(Member(m.issue_id, "asked") for m in shown[:MAX_MEMBERS]))
        case TopicSubject(source_id, topic_key):
            ids, total = await topic_members(conn, source_id, topic_key)
            if not ids:
                return None
            return Members(tuple(Member(i, "asked") for i in ids), total if total > len(ids) else 0)


async def topic_members(
    conn: AsyncConnection, source_id: int, topic_key: str, limit: int = MAX_MEMBERS
) -> tuple[list[int], int]:
    """The issues of one source whose topic is `topic_key` in any case, open ones first and then
    the most recently seen, at most `limit`, and how many there are."""
    c = issues.c
    where = (c.source_id == source_id) & (func.lower(c.topic) == topic_key)
    rows = await conn.execute(
        select(c.id)
        .where(where)
        .order_by(case((c.status == "resolved", 1), else_=0), c.last_seen_ms.desc(), c.id)
        .limit(limit)
    )
    total = await conn.scalar(select(func.count()).select_from(issues).where(where))
    return [row.id for row in rows], int(total or 0)


@dataclass(frozen=True)
class _Gathered:
    issue: PendingIssue
    role: Role
    samples: Sequence[Any]
    changes: Sequence[Any]
    facts: Sequence[str]
    before: Any
    held: store.Held | None
    history: Sequence[store.Happened]


@dataclass(frozen=True)
class Built:
    text: str
    hidden: dict[str, tuple[str, str]]
    # The issues labelled g1 onwards, in that order.
    members: tuple[int, ...] = ()


TOO_LARGE = "This data is too large to send, even with one sample of each issue."


async def build_data(
    engine: AsyncEngine,
    gate: Gate,
    subject: Subject,
    found: Members,
    now_ms: int,
    redactor: Redactor,
    *,
    strict: bool,
) -> Built | str:
    """The data section as it is sent, with the placeholders it handed out under Strict, or why
    it cannot be sent."""
    hour_ms = now_ms - now_ms % 3_600_000
    alone = len(found.members) == 1
    gathered: list[_Gathered] = []
    async with engine.connect() as conn:
        everything = await facts_store.all_facts(conn)
        ids = [m.issue_id for m in found.members]
        before = await precedents.told(conn, ids, now_ms)
        for member in found.members:
            issue = await triage_store.issue_for_triage(conn, member.issue_id, hour_ms)
            if issue is None:
                continue
            wanted = (
                ISSUE_SAMPLES
                if alone or (member.role == "asked" and isinstance(subject, IssueSubject))
                else CONTEXT_SAMPLES
                if member.role == "context"
                else MEMBER_SAMPLES
            )
            samples = (await triage_store.recent_samples(conn, [issue.id], wanted)).get(
                issue.id, []
            )
            changes: list[Any] = []
            if issue.stream_id is not None:
                changes = (await triage_store.recent_changes(conn, {issue.stream_id}, 10)).get(
                    issue.stream_id, []
                )
            history = await store.history(conn, issue.id)
            gathered.append(
                _Gathered(
                    issue=issue,
                    role=member.role,
                    samples=samples,
                    changes=changes,
                    facts=[
                        f.text
                        for f in facts_store.chosen(everything, issue.source_id, issue.stream_id)
                    ],
                    before=before.get(issue.id),
                    held=await store.held(conn, issue.id),
                    history=history if alone else history[-MEMBER_HISTORY:],
                )
            )
        topics = await triage_store.open_topics(conn)
        names = await triage_store.source_names(conn)
        maintenance = await recent_events(conn, since_ms=now_ms - MAINTENANCE_LOOKBACK_MS)
        story = (
            await read_story(conn, subject.story_id, now_ms=now_ms)
            if isinstance(subject, StorySubject)
            else None
        )
    if not gathered:
        return TOO_LARGE
    every_name = {*names, *(g.issue.source_name for g in gathered)}

    def build(
        lean: bool,
        hide: Callable[[str], str] = lambda value: value,
        hide_name: Callable[[str], str] | None = None,
    ) -> str:
        def words(value: str, limit: int) -> str:
            return hidden_with_names(
                value,
                every_name,
                lambda text: redact_for_model(text, redactor),
                hide,
                hide_name,
                limit,
            )

        document: dict[str, Any] = {}
        groups: list[dict[str, Any]] = []
        facts: list[str] = []
        streams = {(g.issue.source_id, g.issue.stream_id) for g in gathered}
        for number, one in enumerate(gathered, start=1):
            issue = one.issue
            kept = list(one.samples)
            if lean:
                kept = [Sample(s.at_ms, s.text) for s in kept[-1:]]
            built = build_request(
                StreamRef(issue.source_name, issue.stream_name, issue.image),
                [
                    TriageGroup(
                        issue_id=issue.id,
                        kind=issue.kind,
                        title=issue.title,
                        level=issue.level,
                        count=issue.count,
                        first_seen_ms=issue.first_seen_ms,
                        last_seen_ms=issue.last_seen_ms,
                        rate_vs_baseline=_rate(issue),
                        reason="asked",
                        samples=kept,
                        changes=one.changes,
                        before=one.before,
                    )
                ],
                about=gate.settings.about_setup if number == 1 else "",
                model=str(gate.model),
                timeout_s=float(gate.settings.timeout_seconds),
                redactor=redactor,
                hide=hide,
                hide_name=hide_name,
                topics=topics if number == 1 else (),
                hide_names=names,
                maintenance=maintenance if number == 1 else (),
                facts=one.facts,
            )
            part: dict[str, Any] = json.loads(built.request.data)
            if number == 1:
                document = {k: v for k, v in part.items() if k not in ("groups", "facts")}
            for fact in part.get("facts", []):
                if fact not in facts:
                    facts.append(fact)
            [group] = part["groups"]
            group["id"] = f"g{number}"
            if len(streams) > 1:
                group["where"] = part["stream"]
            if one.role == "context":
                group["role"] = "context"
            elif one.held is not None:
                group["verdict"] = _verdict(one.held, words)
            if one.role != "context":
                group["history"] = [_happened(event) for event in one.history]
            groups.append(group)
        kept_facts: list[str] = []
        used = 0
        for fact in facts:
            size = len(fact.encode())
            if used + size <= GROUP_FACTS_BYTES:
                kept_facts.append(fact)
                used += size
        if kept_facts:
            document["facts"] = kept_facts
        if isinstance(subject, StorySubject) and story is not None:
            document["story"] = {
                "title": words(story.hub_title, SAMPLE_BYTES),
                "began": iso_utc(story.began_ms),
                "issues": len(story.members),
            }
        if isinstance(subject, TopicSubject):
            document["topic"] = {
                "name": words(subject.topic_key, TOPIC_BYTES),
                "issues": found.total or len(gathered),
                "sent": len(gathered),
            }
        document["groups"] = groups
        return json.dumps(document, ensure_ascii=False, allow_nan=False)

    labelled = tuple(one.issue.id for one in gathered)

    async def made(lean: bool) -> Built:
        if not strict:
            return Built(build(lean), {}, labelled)
        text, placeholders = await build_hidden(
            engine, lambda **kw: build(lean, **kw), now_ms=now_ms
        )
        return Built(text, dict(placeholders.used), labelled)

    result = await made(lean=False)
    if len(result.text.encode()) > REQUEST_BYTES:
        result = await made(lean=True)
    if len(result.text.encode()) > REQUEST_BYTES:
        return TOO_LARGE
    return result


def _verdict(held: store.Held, words: Callable[[str, int], str]) -> dict[str, Any]:
    return {
        "severity": held.severity,
        "action": held.action if held.action in set(Action) else None,
        # A model's words, so hidden and cut as any text from outside.
        "summary": words(held.summary, min(SUMMARY_LIMIT * 4, FACT_SENT_BYTES)),
        "cause": words(held.cause, min(CAUSE_LIMIT * 4, SAMPLE_BYTES)),
        "next_step": words(held.next_step, min(NEXT_STEP_LIMIT * 4, SAMPLE_BYTES)),
    }


def _happened(event: store.Happened) -> dict[str, Any]:
    told: dict[str, Any] = {"what": event.type, "at": iso_utc(event.at_ms)}
    if event.by is not None:
        told["by"] = event.by
    if event.severity is not None:
        told["severity"] = event.severity
    if event.gave_reason:
        told["the_owner_gave_a_reason"] = True
    return told
