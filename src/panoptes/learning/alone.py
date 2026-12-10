"""What Panoptes changes by itself. Each night, after the producers have stored what they
propose, it accepts the proposals a mistake in which is cheap and can be taken back, and it keeps
an account of the ones it made on trial.

A change that makes Panoptes louder costs one unneeded alert; one that makes it quieter can hide
a problem. So a louder or neutral change is applied; a quieter one that spares hard rules and
ends by itself is applied on trial; and one that could hide a problem for good, or whose words a
model chose, asks the owner as before. Which of the three a suggestion is follows from its kind
here in code, and never from what a producer or a model wrote."""

import json
import logging
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Text, and_, cast, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import issue_events, issues, settings, suggestions
from panoptes.errors import log_unexpected
from panoptes.learning.calibration import KIND as CALIBRATION
from panoptes.learning.forgetting import KIND as STALE_RULE
from panoptes.learning.producers import Producer, run_producers
from panoptes.learning.rhythms import KIND as QUIET_HOURS
from panoptes.learning.routines import KIND as ROUTINE
from panoptes.learning.stale_facts import KIND as STALE_FACT
from panoptes.notify.alerts import digest_zone_or_utc
from panoptes.store import spot_checks
from panoptes.store.notify import get_notification_settings
from panoptes.store.scorecard import tunable
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    DAY_MS,
    PANOPTES,
    Outcome,
    Status,
    Suggestion,
    TrialApplier,
    TrialEnd,
    accept,
    end_trial,
    get,
    trials,
)

logger = logging.getLogger(__name__)

TRIAL_MS = 14 * DAY_MS
# What one night may change alone, over and above each kind's own cap on what it offers; the
# rest stay open for the owner, or for the next night.
MAX_ALONE = 5

# Whether Panoptes makes changes alone: on unless the owner turned it off.
ON = "learning.applies_alone"
# When the first night came that it could have: that night applies nothing and only says so.
SINCE = "learning.alone_since_ms"
# Whether the owner has put away the notice that says what it does alone.
NOTICED = "learning.alone_noticed"

APPLY = "apply"
TRIAL = "trial"
ASK = "ask"

# Removing a silence, or adding a report: at worst one message too many.
_APPLIED = frozenset({STALE_RULE, STALE_FACT, ROUTINE})
# What ends a trial as worse on a hard-rule issue of its stream: it began, came back or grew.
_FIRED = ("created", "returned", "escalated")


def manner(kind: str, proposal: Mapping[str, Any]) -> str:
    """How a suggestion of the kind comes to be: applied, applied on trial, or asked of the
    owner, which is the answer for every kind not named here."""
    if kind in _APPLIED:
        return APPLY
    if kind == QUIET_HOURS:
        return TRIAL
    if kind == CALIBRATION:
        # To alert is louder. To the digest is quieter, but spares hard rules and what gets
        # worse. Calibration proposes no other pin; one to ignore would hide for good.
        return {"alert": APPLY, "digest": TRIAL}.get(str(proposal.get("pin")), ASK)
    return ASK


@dataclass(frozen=True)
class State:
    on: bool
    since_ms: int | None
    noticed: bool


async def _held(conn: AsyncConnection, key: str) -> object:
    # As text, so that a row that is not valid JSON is ignored like any other bad row.
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == key))
    ).scalar()
    try:
        return None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return None


async def state(conn: AsyncConnection) -> State:
    on, since, noticed = [await _held(conn, key) for key in (ON, SINCE, NOTICED)]
    return State(
        # Only the owner's own "off" turns it off.
        on=on is not False,
        since_ms=since if type(since) is int else None,
        noticed=noticed is True,
    )


async def set_on(conn: AsyncConnection, on: bool) -> None:
    await set_setting(conn, ON, on)


async def set_noticed(conn: AsyncConnection) -> None:
    await set_setting(conn, NOTICED, True)


@dataclass(frozen=True)
class Night:
    # The first night, which changes nothing and from which the digest says what begins.
    announced: bool = False
    applied: int = 0
    trials: int = 0
    # How many trials ended each way.
    ended: dict[str, int] = field(default_factory=dict)


def _stream_of(suggestion: Suggestion) -> int | None:
    if suggestion.stream_id is not None:
        return suggestion.stream_id
    held = suggestion.evidence.get("stream_id")
    return held if type(held) is int else None


async def _got_worse(conn: AsyncConnection, trial: Suggestion) -> bool:
    """Whether, since the trial began, a log issue it could hold got worse or a hard rule fired
    on its stream. Read from the events, since an issue that came back has forgotten that it got
    worse the time before."""
    stream_id = _stream_of(trial)
    if stream_id is None or trial.decided_ms is None:
        return False
    e, i = issue_events.c, issues.c
    found = await conn.scalar(
        select(
            exists().where(
                e.issue_id == i.id,
                i.stream_id == stream_id,
                e.at_ms >= trial.decided_ms,
                or_(
                    and_(tunable(), e.type == "escalated"),
                    and_(i.hard_rule, e.type.in_(_FIRED)),
                ),
            )
        )
    )
    return bool(found)


async def _how(conn: AsyncConnection, trial: Suggestion, now_ms: int) -> TrialEnd | None:
    applier = APPLIERS.get(trial.kind)
    if trial.applied is None or not isinstance(applier, TrialApplier):
        return None
    if not await applier.standing(conn, trial, trial.applied):
        return TrialEnd.CHANGED
    if await _got_worse(conn, trial):
        return TrialEnd.WORSE
    if trial.trial_until_ms is not None and now_ms >= trial.trial_until_ms:
        return TrialEnd.CLEAN
    return None


async def _end_trials(engine: AsyncEngine, now_ms: int) -> tuple[dict[str, int], set[int]]:
    """End each trial that is over, each in a transaction of its own, and say how many ended
    each way and which streams' trials did."""
    async with engine.connect() as conn:
        going = await trials(conn)
    ended: Counter[str] = Counter()
    streams: set[int] = set()
    for one in going:
        try:
            async with engine.begin() as conn:
                # Read again under the write, so that the owner's Keep or Undo meanwhile wins.
                trial = await get(conn, one.id)
                if trial is None or not trial.on_trial:
                    continue
                how = await _how(conn, trial, now_ms)
                if how is None:
                    continue
                decided = await end_trial(conn, trial, how, now_ms)
            if decided.outcome is Outcome.DONE and decided.suggestion is not None:
                ended[str(decided.suggestion.trial_end)] += 1
                stream_id = _stream_of(one)
                if stream_id is not None:
                    streams.add(stream_id)
        except Exception as exc:
            # One trial's bad data must not leave the others unended. Only its kind is logged,
            # since the error may quote what it read.
            log_unexpected(logger, f"the end of a trial of {one.kind}", exc)
    return dict(ended), streams


async def _candidates(conn: AsyncConnection, ran: Collection[str]) -> list[Suggestion]:
    """The open suggestions of the kinds whose producers stored tonight. Each of those kinds
    retires what it no longer proposes, so what is open of them is what tonight affirmed."""
    kinds = sorted(set(ran) & (_APPLIED | {CALIBRATION, QUIET_HOURS}))
    if not kinds:
        return []
    s = suggestions.c
    rows = await conn.execute(
        select(s.id).where(s.status == Status.OPEN, s.kind.in_(kinds)).order_by(s.created_ms, s.id)
    )
    found = [await get(conn, suggestion_id) for suggestion_id in rows.scalars()]
    return [one for one in found if one is not None]


async def night(engine: AsyncEngine, now_ms: int, ran: Collection[str]) -> Night:
    """The night's own changes, after the producers of the kinds in `ran` have stored theirs."""
    # Whatever the switch says, so that turning it off leaves no trial without an end.
    ended, rested = await _end_trials(engine, now_ms)
    async with engine.connect() as conn:
        held = await state(conn)
        if held.on and held.since_ms is not None:
            open_now = await _candidates(conn, ran)
            busy = {stream for t in await trials(conn) if (stream := _stream_of(t)) is not None}
    if not held.on:
        return Night(ended=ended)
    if held.since_ms is None:
        # Not on the night of an upgrade itself: first the owner is told what begins.
        async with engine.begin() as conn:
            await set_setting(conn, SINCE, now_ms)
        return Night(announced=True, ended=ended)
    # A stream whose trial ended tonight is left alone until tomorrow.
    busy |= rested
    counts = {APPLY: 0, TRIAL: 0}
    sorted_now = sorted(
        ((manner(one.kind, one.proposal), one) for one in open_now),
        # The louder first, since they are the safer; each in the order they were offered.
        key=lambda pair: (pair[0] != APPLY, pair[1].created_ms, pair[1].id),
    )
    for how, one in sorted_now:
        if sum(counts.values()) >= MAX_ALONE:
            break
        if how == ASK:
            continue
        stream_id = _stream_of(one)
        if how == TRIAL and (stream_id is None or stream_id in busy):
            # One trial at a time for a stream, so that what ends one is known to be its doing.
            continue
        try:
            decided = await accept(
                engine,
                one.id,
                one.revision,
                now_ms,
                by=PANOPTES,
                trial_until_ms=now_ms + TRIAL_MS if how == TRIAL else None,
            )
        except Exception as exc:
            log_unexpected(logger, f"a change of {one.kind} made alone", exc)
            continue
        # One that no longer applies has been let go by the accept, and takes no room.
        if decided.outcome is Outcome.DONE:
            counts[how] += 1
            if how == TRIAL and stream_id is not None:
                busy.add(stream_id)
    return Night(applied=counts[APPLY], trials=counts[TRIAL], ended=ended)


async def run_night(engine: AsyncEngine, now_ms: int, producers: Sequence[Producer]) -> None:
    """The nightly suggestions, and then what Panoptes does with them alone."""
    ran = await run_producers(engine, now_ms, producers)
    await night(engine, now_ms, ran)
    try:
        # Whatever the switch says: looking at what was kept from the owner changes nothing.
        async with engine.begin() as conn:
            zone = digest_zone_or_utc(await get_notification_settings(conn))
            await spot_checks.draw(conn, spot_checks.week_of(now_ms, zone), now_ms)
    except Exception as exc:
        log_unexpected(logger, "the week's spot check", exc)
