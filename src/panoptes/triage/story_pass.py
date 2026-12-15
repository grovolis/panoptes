"""The step of a pass that asks a model for the words of the stories the pass told: after triage
and the alerts it planned, so that it never holds an alert back, under triage's spending cap and
with triage's provider and model, as the topic tidy-up asks. Its words are a title and a sentence
kept on the story and shown as text on the Issues page; no notification carries them."""

import contextlib
import functools
import logging
from collections.abc import Collection
from dataclasses import dataclass, field

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.errors import log_unexpected
from panoptes.model.base import Provider, ProviderError, Usage
from panoptes.model.spend import Budget, Gate, cost_micro, reservation_micro, triage_gate
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.types import Level
from panoptes.store import stories as store
from panoptes.store.triage import source_names
from panoptes.triage import phase
from panoptes.triage.phase import DryRunSink, Renew
from panoptes.triage.privacy import Placeholders, TooManyPlaceholders, build_hidden
from panoptes.triage.request import BuiltRequest
from panoptes.triage.response import InvalidVerdicts
from panoptes.triage.story_request import (
    StoryFacts,
    StoryIssue,
    StoryRequest,
    StoryWords,
    build_story_request,
    parse_story,
)

logger = logging.getLogger(__name__)

# At most this many stories are asked about in a pass, the newest first; the rest wait.
MAX_STORIES = 5
JOB = "story"

UNREADABLE = "The model's words for a story could not be read, so it keeps Panoptes's own."
CUT_SHORT = (
    "The model's words for a story were cut short at its limit on output, so it keeps "
    "Panoptes's own."
)
CAPPED = "The monthly spending cap was reached, so stories keep Panoptes's own words for now."
BUSY = "The record of spending was busy, so stories keep Panoptes's own words for now."
TAKEN_OVER = "Another run took over, so this run kept no words for its stories."
TOO_MANY_PLACEHOLDERS = (
    "There were too many addresses and hostnames to hide, so a story keeps Panoptes's own words."
)


def provider_sentence(kind: str) -> str:
    return (
        f"The model provider could not be reached ({kind}), so stories keep Panoptes's own words "
        "for now."
    )


@dataclass(frozen=True)
class StoryTally:
    worded: int
    cost_micro: int
    errors: tuple[str, ...]
    calls: tuple[int, ...]


@dataclass
class _Count:
    worded: int = 0
    cost_micro: int = 0
    errors: list[str] = field(default_factory=list)
    calls: list[int] = field(default_factory=list)

    def tally(self) -> StoryTally:
        return StoryTally(self.worded, self.cost_micro, tuple(self.errors), tuple(self.calls))


class _Stop(Exception):
    """Nothing more is to be sent in this pass; the sentence is already in the errors."""


@dataclass(frozen=True)
class _Asked:
    story_id: int
    members: int
    built: StoryRequest
    placeholders: Placeholders | None
    # Whether the story has evidence of a cause, which the answer's words may then state.
    caused: bool


async def story_pass(
    engine: AsyncEngine,
    box: SecretBox,
    *,
    now_ms: int,
    run_id: int | None,
    grew: Collection[int],
    redactor: Redactor,
    dry_run_sink: DryRunSink | None,
    dry_run: bool,
    renew: Renew,
) -> StoryTally:
    """Ask for the words of the stories formed in the pass that began at `now_ms`, of those
    still unworded, and of those that grew and have stopped growing (`grew` are the stories that
    gained a member in this pass). Never raises: each failure is a sentence in its errors, and the
    story keeps the hub's words."""
    count = _Count()
    try:
        await _tell(
            engine, box, now_ms, run_id, grew, redactor, dry_run_sink, dry_run, renew, count
        )
    except Exception as exc:
        log_unexpected(logger, "the words of stories", exc)
        count.errors.append(
            f"Stories were not worded. An unexpected error ({type(exc).__name__}) stopped it; "
            "the hub's log says where it happened."
        )
    return count.tally()


def _level(level: int | None) -> str | None:
    try:
        return None if level is None else Level(level).name.lower()
    except ValueError:
        return None


def facts_of(detail: store.StoryDetail) -> StoryFacts:
    view = detail.view
    members = []
    for m in store.shown_members(view):
        summary, cause = detail.said.get(m.issue_id, (None, None))
        members.append(
            StoryIssue(
                host=m.source["name"],
                stream=None if m.stream is None else m.stream["name"],
                image=detail.images.get(m.issue_id),
                kind=detail.kinds.get(m.issue_id, "log"),
                level=_level(detail.levels.get(m.issue_id)),
                title=detail.titles.get(m.issue_id, m.title),
                onset_ms=m.onset_ms,
                last_seen_ms=m.last_seen_ms,
                going=m.bucket in ("needs", "live"),
                summary=summary,
                cause=cause,
                sample=detail.samples.get(m.issue_id),
                joined_by=m.joined_by,
            )
        )
    shown = [m.issue_id for m in store.shown_members(view)]
    index = shown.index(view.cause_issue_id) if view.cause_issue_id in shown else None
    return StoryFacts(
        members=members,
        named=view.rule.get("named"),
        began_ms=view.began_ms,
        cause_index=index,
        cause_by=view.cause_by if index is not None else None,
        evidence=view.evidence if index is not None else None,
    )


async def _tell(
    engine: AsyncEngine,
    box: SecretBox,
    now_ms: int,
    run_id: int | None,
    grew: Collection[int],
    redactor: Redactor,
    sink: DryRunSink | None,
    force_dry_run: bool,
    renew: Renew,
    count: _Count,
) -> None:
    async with engine.connect() as conn:
        wanted = await store.to_word(conn, created_ms=now_ms, grew=grew, limit=MAX_STORIES)
        if not wanted:
            return
        gate = await triage_gate(conn, box, now_ms, dry_run=force_dry_run)
        dry = gate.reason == "dry_run" and sink is not None
        # Without a model, or at the cap, nothing is sent and nothing counts as a try: the story
        # is asked about again once a model can be.
        if not gate.available and not dry:
            return
        if gate.model is None:
            raise ValueError("The gate names no model.")
        names = await source_names(conn)
        details = [await store.story_detail(conn, story_id, now_ms=now_ms) for story_id in wanted]
    asked: list[_Asked] = []
    for detail in details:
        if detail is None:
            continue
        facts = facts_of(detail)
        if len(facts.members) < 2:
            continue
        caused = facts.evidence is not None
        build = functools.partial(
            build_story_request,
            facts,
            model=gate.model,
            timeout_s=float(gate.settings.timeout_seconds),
            redactor=redactor,
            hide_names=names,
        )
        if gate.settings.privacy != "strict":
            asked.append(_Asked(detail.view.id, len(facts.members), build(), None, caused))
            continue
        try:
            built, placeholders = await build_hidden(engine, build, now_ms=now_ms)
        except TooManyPlaceholders:
            if TOO_MANY_PLACEHOLDERS not in count.errors:
                count.errors.append(TOO_MANY_PLACEHOLDERS)
            continue
        asked.append(_Asked(detail.view.id, len(facts.members), built, placeholders, caused))
    if dry:
        if sink is not None:
            for one in asked:
                sink(None, BuiltRequest(one.built.request, {}))
        return
    if not asked:
        return
    if gate.preset is None or gate.job is None:
        raise ValueError("The gate names no provider.")
    provider = phase.build_provider(gate.preset, gate.job, gate.key)
    budget = Budget()
    try:
        for one in asked:
            if not await renew():
                count.errors.append(TAKEN_OVER)
                return
            try:
                await _ask(engine, gate, provider, budget, one, run_id, now_ms, count)
            except _Stop:
                return
    finally:
        with contextlib.suppress(Exception):
            await provider.aclose()


async def _ask(
    engine: AsyncEngine,
    gate: Gate,
    provider: Provider,
    budget: Budget,
    one: _Asked,
    run_id: int | None,
    now_ms: int,
    count: _Count,
) -> None:
    sent = one.built.request
    request_bytes = sent.size_bytes
    try:
        async with engine.connect() as conn:
            call_id = await budget.reserve(
                conn,
                job=JOB,
                gate=gate,
                request_bytes=request_bytes,
                max_tokens=sent.max_tokens,
                stream_id=None,
                run_id=run_id,
                now_ms=now_ms,
            )
    except OperationalError:
        count.errors.append(BUSY)
        raise _Stop from None
    if call_id is None:
        # Triage has said so for the pass already; the story is asked about again later.
        logger.info(CAPPED)
        raise _Stop
    count.calls.append(call_id)
    reserved = reservation_micro(request_bytes, sent.max_tokens, gate.price)
    body = sent.data if gate.settings.keep_request_bodies else None
    try:
        reply = await provider.complete(sent)
    except ProviderError as error:
        await _settle(engine, budget, gate, call_id, error.kind, error.usage, body, reserved, count)
        await _tried(engine, one.story_id)
        count.errors.append(provider_sentence(error.kind))
        raise _Stop from None
    except Exception:
        await _settle(engine, budget, gate, call_id, "error", None, body, reserved, count)
        raise
    words: StoryWords | None = None
    if reply.stop == "done":
        reveal = str if one.placeholders is None else one.placeholders.reveal_in_words
        try:
            words = parse_story(reply.text, one.built.labels, caused=one.caused, reveal=reveal)
        except InvalidVerdicts as exc:
            # The parser's sentence is Panoptes's own and quotes nothing of the answer.
            logger.debug("A story's words were not used: %s", exc)
            words = None
    outcome = reply.stop if reply.stop != "done" else ("ok" if words is not None else "invalid")
    await _settle(engine, budget, gate, call_id, outcome, reply.usage, body, reserved, count)
    if words is None:
        await _tried(engine, one.story_id)
        count.errors.append(CUT_SHORT if reply.stop == "truncated" else UNREADABLE)
        return
    async with engine.begin() as conn:
        await store.keep_words(
            conn,
            one.story_id,
            title=words.title,
            cause=words.cause,
            related=words.related,
            members=one.members,
            now_ms=now_ms,
        )
    count.worded += 1


async def _tried(engine: AsyncEngine, story_id: int) -> None:
    async with engine.begin() as conn:
        await store.count_try(conn, story_id)


async def _settle(
    engine: AsyncEngine,
    budget: Budget,
    gate: Gate,
    call_id: int,
    outcome: str,
    usage: Usage | None,
    body: str | None,
    reserved: int,
    count: _Count,
) -> None:
    for attempt in range(2):
        try:
            async with engine.connect() as conn:
                await budget.settle(conn, call_id, outcome=outcome, usage=usage, body=body)
        except OperationalError:
            if attempt == 0:
                continue
            # The reservation stays as the call's cost, which is never less than it was.
            logger.warning("A call to the model could not be settled; its reservation stays.")
            count.cost_micro += reserved
            return
        break
    count.cost_micro += reserved if usage is None else cost_micro(usage, gate.price)[0]
