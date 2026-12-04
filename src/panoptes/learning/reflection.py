"""The weekly reflection: once a week, a model compares the last whole week's verdicts with what
the owner did with them, and proposes a few changes to the streams' pins and to the facts, offered
to the owner one by one.

What the week holds is read here without a model. A pin is only ever one the week's own tally
would give, so the model can choose among the pins the owner's actions already support, never
invent one."""

import contextlib
import functools
import hashlib
import json
import logging
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, tzinfo
from time import monotonic
from typing import Any, Literal

from sqlalchemy import Text, and_, cast, exists, func, or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.db.schema import (
    facts,
    issue_events,
    issue_hours,
    issues,
    settings,
    sources,
    stream_read_hours,
    streams,
    suggestions,
)
from panoptes.digest.schedule import _MONTHS, instant
from panoptes.learning import calibration
from panoptes.learning.calibration import _by_owner, _counted, _tally
from panoptes.learning.calls import (
    DEADLINE_MARGIN_S,
    ModelCalls,
    Stop,
    Wording,
    advance_unless_crowded,
    checked_fact,
    closed_sentence,
    in_turn,
    int_or_none,
    log_refused,
    open_additions,
    open_removals,
    write_locked,
)
from panoptes.learning.decisions import (
    ALREADY,
    GONE_HOST,
    IGNORED,
    REFUSED,
    FactAddition,
    _stream_open,
)
from panoptes.learning.forgetting import _cut
from panoptes.learning.producers import Night, Produced
from panoptes.learning.reflection_request import (
    MAX_ISSUES,
    MAX_STREAMS,
    BuiltReflection,
    Idea,
    Parsed,
    build_reflection_request,
    checked_reason,
    labelled,
    parse_reflection,
)
from panoptes.learning.stale_facts import FactDeletion
from panoptes.learning.upgrades import CHANGED, REMOVED, _expire, remove_fact
from panoptes.model.base import Provider
from panoptes.model.spend import Gate, triage_gate
from panoptes.notify.alerts import digest_zone_or_utc
from panoptes.pipeline.redact import Redactor
from panoptes.store import facts as facts_store
from panoptes.store.actions import set_stream_pin
from panoptes.store.facts import FULL, MAX_FACTS, Fact, all_facts, normalised
from panoptes.store.housekeeping import resolved_pruned_before
from panoptes.store.notify import get_notification_settings
from panoptes.store.secrets import held_secrets
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    CAPS,
    DISMISS_MEMORY_MS,
    NotApplicable,
    Proposed,
    Status,
    Suggestion,
    offer_counted,
    retire,
    room,
)
from panoptes.store.triage import source_names
from panoptes.triage import phase
from panoptes.triage.privacy import (
    Placeholders,
    TooManyPlaceholders,
    build_hidden,
    prepare_placeholders,
)

logger = logging.getLogger(__name__)

KIND = "reflection"
# The Monday on which the last week decided ends, in ISO form: a week is known by its date, since
# a change of zone moves its instants by up to a day.
SINCE = "learning.reflection_week"
MAX_IDEAS = 5
KEEP_DAYS = 14
READ_SHARE = 0.8
MIN_ACTED = 2
MIN_QUIETED = 2
QUIET_SHARE = 0.5
MIN_PINNED = 1

JOB = "learning"
# One request a week, up to the model's time-out.
REFLECTION_SECONDS = 1800.0

CAPS[KIND] = MAX_IDEAS

DIGEST_WHY = (
    "In the week of {week}, {alerts} alerts came from {stream} on {host}; after {quieted} of them "
    "you muted or ignored the issue, or lowered its pin. The model suggests the pin from that "
    "week. " + calibration.STILL_ALERT
)
ALERT_WHY = (
    "In the week of {week} you pinned {issues} of {stream} on {host} to alert. The model suggests "
    "the pin from that week."
)
STREAM_ADD_WHY = (
    "Suggested by the model from what you did with {issues} of {stream} on {host} in the week of "
    "{week}. If you accept, triage can be told it when it assesses problems of {stream} on {host}."
)
HOST_ADD_WHY = (
    "Suggested by the model from what you did with {issues} on {host} in the week of {week}. If "
    "you accept, triage can be told it when it assesses problems of {host}."
)
REMOVE_WHY = (
    "Suggested by the model from the week of {week}, as a fact that may no longer hold. If you "
    "accept, triage is no longer told it."
)
NO_MODEL = (
    "The weekly reflection needs a model that Panoptes can call. Check the Model providers page."
)
DRY_RUN = "The weekly reflection is paused while dry run is on."
CAPPED = "The weekly reflection waits while the monthly spending cap is reached."
SKIPPED = (
    "The weekly reflection needs two weeks of history. Keep runs, deliveries and model calls, and "
    "a resolved issue's history, for at least 14 days on the Watching page."
)
PIN_IGNORED = "This stream is ignored, so a pin would change nothing."

WORDING = Wording(
    one_unanswerable=(
        "The model provider could not answer the week's reflection (%s); it is asked again on a "
        "later night of the week."
    ),
    unreachable=(
        "The model provider could not be reached (%s), so the week's reflection waits for a later "
        "night of the week."
    ),
    spend_busy=(
        "The record of spending was busy, so the week's reflection waits for a later night of the "
        "week."
    ),
    capped="The monthly spending cap left no room for the week's reflection.",
    unreadable="The model's answer in the week's reflection could not be read.",
    out_of_time=(
        "The weekly reflection ran out of time; the week's reflection waits for a later night of "
        "the week."
    ),
    room_used=(
        "Today's suggestions from the weekly reflection are already offered; the week's reflection "
        "waits for a later night of the week."
    ),
    skips_in_a_row=(
        "The model provider refused the week's reflection more than once in a row, so it waits "
        "for a later night of the week."
    ),
    one_failed="the week's reflection",
)

Pin = Literal["digest", "alert"]

_HOUR_MS = 3_600_000
_MIDNIGHT = time(0, 0)
_ACTIONS = ("muted", "ignored", "resolved", "pinned")
_PINS = ("alert", "digest", "ignore")


@dataclass(frozen=True)
class Week:
    from_ms: int
    to_ms: int
    first: date
    last: date


@dataclass(frozen=True)
class WeekIssue:
    issue_id: int
    title: str
    topic: str | None
    severity: str | None
    alerted: bool
    did: tuple[str, ...]


@dataclass(frozen=True)
class Floor:
    alerts: int
    quieted: int
    pinned: int


@dataclass(frozen=True)
class WeekStream:
    stream_id: int
    source_id: int
    host: str
    name: str
    image: str
    pin: str | None
    pin_origin: str | None
    floor: Floor
    may_pin: Pin | None
    issues: tuple[WeekIssue, ...]
    acted: int


@dataclass(frozen=True)
class Gathered:
    week: Week
    streams: tuple[WeekStream, ...]
    facts: tuple[Fact, ...]
    unlabelled: frozenset[int]
    # At `MAX_FACTS`, when no fact may be added.
    full: bool = False


def week_before(now_ms: int, zone: tzinfo) -> Week:
    today = datetime.fromtimestamp(now_ms / 1000, zone).date()
    monday = today - timedelta(days=today.weekday())
    # A midnight the clocks show twice is taken at its second showing, which can be after now.
    if instant(monday, _MIDNIGHT, zone) > now_ms:
        monday -= timedelta(days=7)
    first = monday - timedelta(days=7)
    return Week(
        from_ms=instant(first, _MIDNIGHT, zone),
        to_ms=instant(monday, _MIDNIGHT, zone),
        first=first,
        last=monday - timedelta(days=1),
    )


def week_words(week: Week) -> str:
    first, last = week.first, week.last
    return f"{first.day} {_MONTHS[first.month - 1]} to {last.day} {_MONTHS[last.month - 1]}"


def _ends(week: Week) -> date:
    return week.last + timedelta(days=1)


async def read_marker(conn: AsyncConnection, zone: tzinfo) -> date | None:
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == SINCE))
    ).scalar()
    try:
        held = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return None
    if isinstance(held, str):
        try:
            return date.fromisoformat(held) if len(held) == 10 else None
        except ValueError:
            return None
    # A marker from before held the week's end as an instant.
    ended = int_or_none(held)
    try:
        return None if ended is None else datetime.fromtimestamp(ended / 1000, zone).date()
    except OverflowError, OSError, ValueError:
        return None


def due(held: date | None, week: Week) -> bool:
    return held is None or held < _ends(week)


async def advance(conn: AsyncConnection, week: Week) -> None:
    await set_setting(conn, SINCE, _ends(week).isoformat())


async def retained(conn: AsyncConnection) -> bool:
    # A retry on the week's last night reads the hours of runs and the events of issues 14 days
    # back, which a shorter retention deletes.
    kept = await get_pipeline_settings(conn)
    return kept.keep_runs_days >= KEEP_DAYS and kept.keep_resolved_days >= KEEP_DAYS


async def whole(conn: AsyncConnection, from_ms: int) -> bool:
    """Whether every event from `from_ms` on is still held. An issue whose events were pruned was
    resolved before the cutoff, so with the cutoff no later than the week's start none of the
    week's events can be gone, whatever the retention was or is now."""
    cutoff = await resolved_pruned_before(conn)
    return cutoff is None or cutoff <= from_ms


def _in_week(column: Any, week: Week) -> Any:
    return and_(column >= week.from_ms, column < week.to_ms)


async def _week_streams(conn: AsyncConnection, week: Week) -> list[Any]:
    """The open streams read whole for most of the week: time a stream could not be read says
    nothing about what the owner would have done with what it logged."""
    r, s = stream_read_hours.c, streams.c
    read = (
        select(r.stream_id, func.count().label("hours"))
        .where(_in_week(r.hour_ms, week))
        .group_by(r.stream_id)
        .subquery()
    )
    hours = (week.to_ms - week.from_ms) / _HOUR_MS
    rows = await conn.execute(
        select(
            s.id,
            s.source_id,
            sources.c.name.label("host"),
            s.name,
            s.image,
            s.pin,
            s.pin_origin,
        )
        .join(sources, sources.c.id == s.source_id)
        .join(read, read.c.stream_id == s.id)
        .where(_stream_open(), read.c.hours >= READ_SHARE * hours)
        .order_by(s.id)
    )
    return list(rows)


def _did(events: Sequence[Any]) -> tuple[str, ...]:
    placed: dict[str, int] = {}
    last_pin: tuple[int, str] | None = None
    for n, one in enumerate(events):
        if one.type != "pinned":
            placed.setdefault(one.type, n)
        elif one.pin is None:
            last_pin = (n, "unpinned")
        elif one.pin in _PINS:
            last_pin = (n, f"pinned {one.pin}")
    order = [(n, word) for word, n in placed.items()]
    if last_pin is not None:
        order.append(last_pin)
    return tuple(word for _, word in sorted(order))


def floor_of(held: calibration._Tally | None) -> Floor:
    if held is None:
        return Floor(0, 0, 0)
    return Floor(held.alerts, sum(held.acted.values()), held.pinned)


def wanted(floor: Floor) -> Pin | None:
    # Two quietened alerts are at least two alerts, so the share never divides by nothing.
    quiet = floor.quieted >= MIN_QUIETED and floor.quieted / floor.alerts >= QUIET_SHARE
    loud = floor.pinned >= MIN_PINNED
    # Both at once is the owner saying two things, and neither is the safer guess.
    if quiet == loud:
        return None
    return "digest" if quiet else "alert"


async def _floors(
    conn: AsyncConnection, stream_ids: Collection[int], from_ms: int, to_ms: int
) -> dict[int, Floor]:
    tally = await _tally(conn, to_ms - 1, stream_ids=stream_ids, since_ms=from_ms)
    return {stream_id: floor_of(tally.get(stream_id)) for stream_id in stream_ids}


def _keyed_id(key: str) -> int | None:
    found = key.partition(":")[2]
    return int(found) if found.isdecimal() else None


async def _remembered(conn: AsyncConnection, now_ms: int) -> tuple[set[int], set[int]]:
    """The streams a pin for which, and the facts a removal of which, the owner dismissed or let
    lapse in the last 90 days: offering one again would be refused by `offer_counted`, after it
    had been paid for."""
    su = suggestions.c
    rows = await conn.execute(
        select(su.kind, su.dedupe_key).where(
            su.status.in_((Status.DISMISSED, Status.LAPSED)),
            su.decided_ms > now_ms - DISMISS_MEMORY_MS,
            or_(
                and_(su.kind == calibration.KIND, su.dedupe_key.startswith("stream:")),
                and_(
                    su.kind == KIND,
                    or_(su.dedupe_key.startswith("pin:"), su.dedupe_key.startswith("fact:")),
                ),
            ),
        )
    )
    pins: set[int] = set()
    removals: set[int] = set()
    for kind, key in rows:
        found = _keyed_id(key)
        if found is None:
            continue
        (removals if kind == KIND and key.startswith("fact:") else pins).add(found)
    return pins, removals


async def _calibrating(conn: AsyncConnection) -> set[int]:
    su = suggestions.c
    found = await conn.scalars(
        select(su.stream_id).where(
            su.kind == calibration.KIND, su.status == Status.OPEN, su.stream_id.is_not(None)
        )
    )
    return {stream_id for stream_id in found if stream_id is not None}


async def _wanting_alert(
    conn: AsyncConnection, stream_ids: Collection[int], from_ms: int
) -> set[int]:
    """The streams of which the owner has pinned an issue to alert since the week began. The
    floor counts only an alert pin that still holds and ends with the week, but one cleared since,
    or made after the week, still says the digest is not what the owner wants."""
    e = issue_events.c
    found = await conn.scalars(
        select(issues.c.stream_id)
        .join(issue_events, e.issue_id == issues.c.id)
        .where(
            _counted(stream_ids),
            e.type == "pinned",
            func.json_extract(e.detail, "$.pin") == "alert",
            _by_owner(e.detail),
            # No upper bound, so that a pin made while the night runs counts too.
            e.at_ms >= from_ms,
        )
        .distinct()
    )
    return {stream_id for stream_id in found if stream_id is not None}


def _may_pin(
    stream: Any, floor: Floor, blocked: Collection[int], wanting_alert: Collection[int]
) -> Pin | None:
    pin = wanted(floor)
    # A pin the owner chose is never second-guessed.
    if pin is None or stream.pin_origin == "owner" or stream.pin == pin or stream.id in blocked:
        return None
    if pin == "digest" and stream.id in wanting_alert:
        return None
    return pin


async def gather(conn: AsyncConnection, week: Week, now_ms: int) -> Gathered | None:
    found = await _week_streams(conn, week)
    if not found:
        return None
    ids = [stream.id for stream in found]
    i, e, ih = issues.c, issue_events.c, issue_hours.c
    counted = and_(_counted(ids), i.verdict.is_not(None))

    events = await conn.execute(
        select(
            e.issue_id,
            e.type,
            e.at_ms,
            func.json_extract(e.detail, "$.pin").label("pin"),
            _by_owner(e.detail).label("owner"),
        )
        .join(issues, i.id == e.issue_id)
        .where(counted, e.type.in_((*_ACTIONS, "alert_sent")), _in_week(e.at_ms, week))
        .order_by(e.at_ms, e.id)
    )
    alerted: set[int] = set()
    done: dict[int, list[Any]] = {}
    for one in events:
        if one.type == "alert_sent":
            alerted.add(one.issue_id)
        elif one.owner:
            done.setdefault(one.issue_id, []).append(one)

    seen = exists().where(ih.issue_id == i.id, _in_week(ih.hour_ms, week))
    acted_on = exists().where(
        e.issue_id == i.id,
        e.type.in_(_ACTIONS),
        _by_owner(e.detail),
        _in_week(e.at_ms, week),
    )
    held: dict[int, list[tuple[Any, WeekIssue]]] = {}
    for row in await conn.execute(
        select(
            i.id,
            i.stream_id,
            i.title,
            i.topic,
            i.last_seen_ms,
            func.json_extract(i.verdict, "$.base").label("base"),
        ).where(counted, or_(seen, acted_on))
    ):
        did = done.get(row.id, [])
        latest = did[-1].at_ms if did else 0
        key = (not did, -latest, row.id not in alerted, -row.last_seen_ms, row.id)
        issue = WeekIssue(
            issue_id=row.id,
            title=row.title,
            topic=row.topic,
            severity=row.base if isinstance(row.base, str) else None,
            alerted=row.id in alerted,
            did=_did(did),
        )
        held.setdefault(row.stream_id, []).append((key, issue))

    acted = {
        stream_id: sum(1 for _, issue in found_issues if issue.issue_id in done)
        for stream_id, found_issues in held.items()
    }
    # A stream the owner did nothing about has nothing to compare.
    sent = [stream for stream in found if acted.get(stream.id, 0) > 0]
    if sum(acted[stream.id] for stream in sent) < MIN_ACTED:
        return None

    floors = await _floors(conn, [stream.id for stream in sent], week.from_ms, week.to_ms)
    pins_dismissed, removals_dismissed = await _remembered(conn, now_ms)
    blocked = pins_dismissed | await _calibrating(conn)
    wanting_alert = await _wanting_alert(conn, [stream.id for stream in sent], week.from_ms)
    week_streams = sorted(
        (
            WeekStream(
                stream_id=stream.id,
                source_id=stream.source_id,
                host=stream.host,
                name=stream.name,
                image=stream.image,
                pin=stream.pin,
                pin_origin=stream.pin_origin,
                floor=floors[stream.id],
                may_pin=_may_pin(stream, floors[stream.id], blocked, wanting_alert),
                issues=tuple(issue for _, issue in sorted(held[stream.id], key=lambda p: p[0])),
                acted=acted[stream.id],
            )
            for stream in sent
        ),
        key=lambda one: (-one.acted, one.stream_id),
    )
    found_week = Gathered(
        week=week,
        streams=tuple(week_streams),
        facts=tuple(await all_facts(conn)),
        # A removal the reflection itself has open stays labelled, so that the model can give it
        # again rather than have a read answer expire it.
        unlabelled=frozenset(await open_removals(conn, except_kind=KIND) | removals_dismissed),
        full=await facts_store.count(conn) >= MAX_FACTS,
    )
    # With no fact to add, no pin to give and no fact to forget, an answer could offer nothing.
    if (
        found_week.full
        and not any(stream.may_pin for stream in found_week.streams[:MAX_STREAMS])
        and not labelled(found_week)
    ):
        return None
    return found_week


async def pin_stands(
    conn: AsyncConnection, stream_id: int, pin: str, *, from_ms: int, to_ms: int
) -> bool:
    # The week by its instants, since a card keeps those and not the zone they were found in.
    floor = (await _floors(conn, [stream_id], from_ms, to_ms))[stream_id]
    if wanted(floor) != pin:
        return False
    return pin != "digest" or not await _wanting_alert(conn, [stream_id], from_ms)


def _shown(stream: WeekStream) -> int:
    """How many of the stream's issues acted on the model was shown, which a why may count."""
    return min(stream.acted, MAX_ISSUES)


def _issues(n: int) -> str:
    return "1 issue" if n == 1 else f"{n} issues"


async def pin_premise(
    conn: AsyncConnection, proposal: Mapping[str, Any], evidence: Mapping[str, Any]
) -> str | None:
    """Why a pin card no longer holds, or None while it does. Accept, the nightly sweep and the
    offer itself ask this one question, so that none can keep what another would refuse."""
    stream_id = int_or_none(evidence.get("stream_id"))
    from_ms, to_ms = int_or_none(evidence.get("from_ms")), int_or_none(evidence.get("to_ms"))
    pin = proposal.get("pin")
    if (
        stream_id is None
        or from_ms is None
        or to_ms is None
        or pin not in ("digest", "alert")
        or int_or_none(proposal.get("stream_id")) != stream_id
    ):
        return calibration.STALE
    s = streams.c
    found = (
        await conn.execute(select(s.pin, s.pin_origin, s.gone).where(s.id == stream_id))
    ).one_or_none()
    if found is None or found.gone:
        return calibration.GONE
    # A pin set since, by the owner or by a calibration card accepted first, is not the pin the
    # card was offered over. Asked before whether the stream is open, since a pin to ignore set
    # by hand closes it, and Accept would replace that pin, not leave it doing nothing.
    if (found.pin, found.pin_origin) != (evidence.get("pin_before"), evidence.get("origin_before")):
        return calibration.CHANGED
    if await conn.scalar(select(s.id).where(s.id == stream_id, _stream_open())) is None:
        return PIN_IGNORED
    if not await whole(conn, from_ms) or not await pin_stands(
        conn, stream_id, pin, from_ms=from_ms, to_ms=to_ms
    ):
        return calibration.STALE
    return None


async def addition_premise(conn: AsyncConnection, proposal: Mapping[str, Any]) -> str | None:
    """Why a fact card no longer holds, or None while it does."""
    text = proposal.get("text")
    source_id = int_or_none(proposal.get("source_id"))
    stream_id = int_or_none(proposal.get("stream_id"))
    if not isinstance(text, str) or source_id is None:
        return REFUSED
    if stream_id is not None:
        found = (
            await conn.execute(
                select(streams.c.source_id, streams.c.gone).where(streams.c.id == stream_id)
            )
        ).one_or_none()
        if found is None or found.gone or found.source_id != source_id:
            return calibration.GONE
        still = select(streams.c.id).where(streams.c.id == stream_id, _stream_open())
        if await conn.scalar(still) is None:
            return IGNORED
    elif await conn.scalar(select(sources.c.id).where(sources.c.id == source_id)) is None:
        return GONE_HOST
    if await facts_store.exists_same(conn, text, source_id, stream_id):
        return ALREADY
    # Asked here too, so that the sweep expires what Accept would refuse.
    if await facts_store.count(conn) >= MAX_FACTS:
        return FULL
    return None


async def removal_premise(conn: AsyncConnection, proposal: Mapping[str, Any]) -> str | None:
    """Why a forget card no longer holds, or None while it does."""
    fact_id, text = int_or_none(proposal.get("fact_id")), proposal.get("text")
    if fact_id is None or not isinstance(text, str):
        return REFUSED
    row = (
        await conn.execute(
            select(facts.c.text, facts.c.source_id, facts.c.stream_id).where(facts.c.id == fact_id)
        )
    ).one_or_none()
    if row is None:
        return REMOVED
    if (row.text, row.source_id, row.stream_id) != (
        text,
        int_or_none(proposal.get("source_id")),
        int_or_none(proposal.get("stream_id")),
    ):
        return CHANGED
    return None


async def expire_unfounded(conn: AsyncConnection, at_ms: int) -> None:
    """Expire the open reflection cards whose premise no longer holds, or whose subject another
    producer now has. The caller holds the write lock."""
    su = suggestions.c
    rows = list(
        await conn.execute(
            select(su.id, su.proposal, su.evidence).where(su.kind == KIND, su.status == Status.OPEN)
        )
    )
    if not rows:
        return
    # Calibration's card is the one kept, as it was offered on firmer ground: 30 days.
    calibrating = await _calibrating(conn)
    removing = await open_removals(conn, except_kind=KIND)
    stale: list[int] = []
    for row in rows:
        proposal = row.proposal if isinstance(row.proposal, dict) else {}
        evidence = row.evidence if isinstance(row.evidence, dict) else {}
        action = proposal.get("action")
        if action == "pin":
            unfounded = (
                int_or_none(evidence.get("stream_id")) in calibrating
                or await pin_premise(conn, proposal, evidence) is not None
            )
        elif action == "add":
            unfounded = await addition_premise(conn, proposal) is not None
        elif action == "remove":
            unfounded = (
                int_or_none(proposal.get("fact_id")) in removing
                or await removal_premise(conn, proposal) is not None
            )
        else:
            unfounded = True
        if unfounded:
            stale.append(row.id)
    await _expire(conn, stale, at_ms)


def _without_reason(proposal: Mapping[str, Any]) -> Any:
    plain = json.loads(json.dumps(proposal))
    plain.pop("reason", None)
    return plain


async def _as_offered(conn: AsyncConnection, proposed: Sequence[Proposed]) -> list[Proposed]:
    """`proposed`, each given again with the proposal of its open card when the two differ only
    in the model's reason: reworded, it is the same change, which keeps its card and its age and
    takes no room."""
    su = suggestions.c
    held = {
        row.dedupe_key: row.proposal
        for row in await conn.execute(
            select(su.dedupe_key, su.proposal).where(
                su.kind == KIND,
                su.status == Status.OPEN,
                su.dedupe_key.in_([p.dedupe_key for p in proposed]),
            )
        )
        if isinstance(row.proposal, dict)
    }
    return [
        replace(p, proposal=held[p.dedupe_key])
        if p.dedupe_key in held
        and _without_reason(held[p.dedupe_key]) == _without_reason(p.proposal)
        else p
        for p in proposed
    ]


def _log_dropped(dropped: Counter[str]) -> None:
    if not dropped:
        return
    total = sum(dropped.values())
    # Counts and fixed words only: the model's answer may have been steered by a log line.
    logger.info(
        "Left out %d suggestion%s the model made in the week's reflection: %s.",
        total,
        "" if total == 1 else "s",
        ", ".join(f"{reason} {n}" for reason, n in sorted(dropped.items())),
    )


class Reflection:
    name = "reflection"
    kind = KIND
    timeout_s = REFLECTION_SECONDS
    # A night asks about at most one week, and most nights about none, so it says nothing of the
    # cards offered before; the sweep and a read answer expire those.
    retires = False

    def __init__(self, box: SecretBox) -> None:
        self.box = box
        self.clock: Callable[[], float] = monotonic
        self.night: Night | None = None

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        deadline = self.clock() + self.timeout_s
        stamps = self.night or Night(self.clock, self.clock())
        at = functools.partial(stamps.at, now_ms)
        # Every night, since a card's premise can change on any day of the week.
        async with write_locked(engine) as conn:
            await expire_unfounded(conn, at())
        async with engine.connect() as conn:
            zone = digest_zone_or_utc(await get_notification_settings(conn))
            week = week_before(now_ms, zone)
            if not due(await read_marker(conn, zone), week):
                return Produced()
            if not await retained(conn):
                return Produced(skipped=SKIPPED)
            # A week whose record was pruned can never be whole again, and time not kept is not
            # evidence, so it is decided without asking.
            gathered = await gather(conn, week, now_ms) if await whole(conn, week.from_ms) else None
        if gathered is None:
            async with write_locked(engine) as conn:
                await advance(conn, week)
            return Produced()
        async with engine.connect() as conn:
            gate = await triage_gate(conn, self.box, now_ms)
            if not gate.available:
                return Produced(
                    skipped=closed_sentence(gate, no_model=NO_MODEL, dry_run=DRY_RUN, capped=CAPPED)
                )
            held = await held_secrets(conn, self.box)
            names = await source_names(conn)
        if gate.preset is None or gate.job is None or gate.model is None:
            raise ValueError("The gate names no provider.")
        asking = _Week(
            engine,
            gate,
            gate.model,
            # Made as triage makes it, so that a test that stands in for one stands in for both.
            phase.build_provider(gate.preset, gate.job, gate.key),
            Redactor(literals=held.whole, token_literals=held.parts),
            names,
            gathered,
            now_ms,
            at,
        )

        async def has_room() -> bool:
            async with engine.connect() as conn:
                return await room(conn, KIND, at()) != 0

        try:
            await in_turn(
                [week],
                asking.ask,
                clock=self.clock,
                deadline=deadline,
                needed=gate.settings.timeout_seconds + DEADLINE_MARGIN_S,
                has_room=has_room,
                wording=WORDING,
            )
        finally:
            with contextlib.suppress(Exception):
                await asking.provider.aclose()
        return Produced()


class _Week:
    def __init__(
        self,
        engine: AsyncEngine,
        gate: Gate,
        model: str,
        provider: Provider,
        redactor: Redactor,
        names: Sequence[str],
        gathered: Gathered,
        now_ms: int,
        at: Callable[[], int],
    ) -> None:
        self.engine = engine
        self.gate = gate
        self.model = model
        self.provider = provider
        self.redactor = redactor
        self.names = names
        self.gathered = gathered
        self.streams = {stream.stream_id: stream for stream in gathered.streams}
        self.now_ms = now_ms
        # The time of an offer, later than the night's by however long it has run, so that a
        # digest made meanwhile does not leave out what is offered after it.
        self.at = at
        self.calls = ModelCalls(engine, gate, provider, now_ms, job=JOB, wording=WORDING)

    async def ask(self, week: Week) -> None:
        """Send the week's request and offer what it gives. Raises `Stop` when nothing is to be
        sent, and `Skip` when the request failed in a way that may be its own."""
        async with self.engine.connect() as conn:
            left = await room(conn, KIND, self.at())
        if left == 0:
            raise Stop
        build = functools.partial(
            build_reflection_request,
            gathered=self.gathered,
            most=min(left, MAX_IDEAS),
            model=self.model,
            timeout_s=float(self.gate.settings.timeout_seconds),
            redactor=self.redactor,
            # Every source's, since a model may have written any of them into a title or a fact.
            hide_names=self.names,
        )
        placeholders: Placeholders | None = None
        if self.gate.settings.privacy != "strict":
            built = build()
        else:
            try:
                # Numbered and committed before anything is sent, as triage's are.
                built, placeholders = await build_hidden(
                    self.engine, build, prepare_placeholders, now_ms=self.now_ms
                )
            except TooManyPlaceholders:
                logger.warning(
                    "There were too many addresses and hostnames to hide, so the week's reflection "
                    "was not sent."
                )
                return
        parsed, call_id = await self.calls.send(
            built.request, functools.partial(parse_reflection, built=built)
        )
        try:
            await self._keep(week, built, parsed, call_id, placeholders)
        except OperationalError:
            logger.warning(
                "What the week's reflection gave could not be recorded; the week is asked about "
                "again on a later night of the week."
            )
            raise Stop from None

    async def _keep(
        self,
        week: Week,
        built: BuiltReflection,
        parsed: Parsed | None,
        call_id: int,
        placeholders: Placeholders | None,
    ) -> None:
        """Offer what passes the checks and move the marker, in one transaction."""
        refused: Counter[str] = Counter()
        at = self.at()
        async with write_locked(self.engine) as conn:
            proposed: list[Proposed] = []
            if parsed is not None:
                # Its own open cards are left out, so that one given again stays as it is.
                adding = await open_additions(conn, except_kind=KIND)
                removing = await open_removals(conn, except_kind=KIND)
                for idea in parsed.ideas:
                    made = await self._checked(
                        conn, week, idea, built, call_id, placeholders, refused, adding, removing
                    )
                    if made is not None:
                        proposed.append(made)
                proposed = await _as_offered(conn, proposed)
                # What the answer gives replaces last week's cards, so that a week's answer leaves
                # at most five open. A card it does not give again goes even when the model never
                # saw its subject, a stream not acted on this week or a fact past the budget: the
                # price of the bound is that a card left undecided for a week goes unless given
                # again. An answer that could not be read says nothing of them.
                await retire(conn, KIND, {p.dedupe_key for p in proposed}, at)
            outcome = await offer_counted(conn, KIND, proposed, at)
            await advance_unless_crowded(
                outcome,
                lambda: advance(conn, week),
                "The room for the weekly reflection's suggestions ran out, so the week is asked "
                "about again on a later night of the week.",
            )
        if parsed is not None:
            _log_dropped(parsed.dropped)
        log_refused(refused, " in the week's reflection")

    async def _checked(
        self,
        conn: AsyncConnection,
        week: Week,
        idea: Idea,
        built: BuiltReflection,
        call_id: int,
        placeholders: Placeholders | None,
        refused: Counter[str],
        adding: set[tuple[int | None, str, int | None]],
        removing: set[int],
    ) -> Proposed | None:
        """The suggestion an idea makes, asked again now, since the owner may have changed its
        subject while the request was out; None when it cannot be offered."""
        reason = checked_reason(idea.reason, placeholders, self.redactor)
        given = {} if reason is None else {"reason": reason}
        made = _Made(week, given, {"from_ms": week.from_ms, "to_ms": week.to_ms}, call_id)
        if idea.kind == "pin" and idea.stream_id is not None and idea.pin is not None:
            return await self._pin(conn, made, self.streams[idea.stream_id], idea.pin)
        if idea.kind == "add" and idea.text is not None and idea.source_id is not None:
            text = checked_fact(idea.text, placeholders, self.redactor, refused)
            if text is None:
                return None
            same = (idea.source_id, normalised(text), idea.stream_id)
            if same in adding:
                return None
            found = await self._add(conn, made, built, text, idea.source_id, idea.stream_id)
            if found is not None:
                adding.add(same)
            return found
        if idea.kind == "remove" and idea.fact_id is not None and idea.fact_id not in removing:
            return await self._remove(conn, made, built, idea.fact_id)
        return None

    async def _pin(
        self, conn: AsyncConnection, made: _Made, stream: WeekStream, pin: str
    ) -> Proposed | None:
        proposal: dict[str, Any] = {"action": "pin", "pin": pin, "stream_id": stream.stream_id}
        evidence: dict[str, Any] = {
            "stream_id": stream.stream_id,
            "source_id": stream.source_id,
            # As gathered, so that a pin set while the request was out is refused, and so that
            # `PinStream.undo` can put back what Accept replaced.
            "pin_before": stream.pin,
            "origin_before": stream.pin_origin,
            **made.span,
            "alerts": stream.floor.alerts,
            "quieted": stream.floor.quieted,
            "pinned": stream.floor.pinned,
            "call_id": made.call_id,
        }
        if await pin_premise(conn, proposal, evidence) is not None:
            return None
        name = _cut(stream.name)
        words = {
            "week": week_words(made.week),
            "stream": name,
            "host": _cut(stream.host),
            "alerts": stream.floor.alerts,
            "quieted": stream.floor.quieted,
            "issues": _issues(stream.floor.pinned),
        }
        digest = pin == "digest"
        return Proposed(
            dedupe_key=f"pin:{stream.stream_id}",
            title=(
                f"Send the log issues of {name} to the digest only"
                if digest
                else f"Alert on every log issue from {name}"
            ),
            why=(DIGEST_WHY if digest else ALERT_WHY).format(**words),
            proposal=proposal | made.given,
            evidence=evidence,
            strength=0,
            source_id=stream.source_id,
            stream_id=stream.stream_id,
        )

    async def _add(
        self,
        conn: AsyncConnection,
        made: _Made,
        built: BuiltReflection,
        text: str,
        source_id: int,
        stream_id: int | None,
    ) -> Proposed | None:
        proposal: dict[str, Any] = {
            "action": "add",
            "text": text,
            "source_id": source_id,
            "stream_id": stream_id,
        }
        if await addition_premise(conn, proposal) is not None:
            return None
        if stream_id is not None:
            about = [self.streams[stream_id]]
        else:
            about = [
                self.streams[sent]
                for sent, of_source in built.stream_sources.items()
                if of_source == source_id
            ]
        words = {
            "week": week_words(made.week),
            "stream": _cut(about[0].name),
            "host": _cut(about[0].host),
            "issues": _issues(sum(_shown(stream) for stream in about)),
        }
        digest = hashlib.sha256(normalised(text).encode()).hexdigest()[:16]
        named = words["stream"] if stream_id is not None else words["host"]
        return Proposed(
            dedupe_key=(
                f"stream:{stream_id}:{digest}"
                if stream_id is not None
                else f"source:{source_id}:{digest}"
            ),
            title=f"Remember a fact about {named}",
            why=(STREAM_ADD_WHY if stream_id is not None else HOST_ADD_WHY).format(**words),
            # The fact is only ever in the proposal; the title and why are Panoptes's own words.
            proposal=proposal | made.given,
            evidence={
                "source_id": source_id,
                "stream_id": stream_id,
                **made.span,
                # A stream's issues come acted on first.
                "issue_ids": [
                    issue.issue_id for stream in about for issue in stream.issues[: _shown(stream)]
                ],
                "call_id": made.call_id,
            },
            strength=0,
            source_id=source_id,
            stream_id=stream_id,
        )

    async def _remove(
        self, conn: AsyncConnection, made: _Made, built: BuiltReflection, fact_id: int
    ) -> Proposed | None:
        row = (
            await conn.execute(
                select(facts.c.text, facts.c.source_id, facts.c.stream_id).where(
                    facts.c.id == fact_id
                )
            )
        ).one_or_none()
        # The owner may have edited or removed it while the request was out, and a removal is
        # offered only of the words the model was shown.
        if row is None or row.text != built.sent_texts.get(fact_id):
            return None
        return Proposed(
            dedupe_key=f"fact:{fact_id}",
            title=f"Forget “{_cut(row.text)}”",
            why=REMOVE_WHY.format(week=week_words(made.week)),
            proposal={
                "action": "remove",
                "fact_id": fact_id,
                "text": row.text,
                "source_id": row.source_id,
                "stream_id": row.stream_id,
            }
            | made.given,
            evidence={
                "fact_id": fact_id,
                "source_id": row.source_id,
                "stream_id": row.stream_id,
                **made.span,
                "call_id": made.call_id,
            },
            strength=0,
            source_id=row.source_id,
            stream_id=row.stream_id,
        )


@dataclass(frozen=True)
class _Made:
    """What every suggestion of one answer shares."""

    week: Week
    given: dict[str, str]
    span: Mapping[str, int]
    call_id: int


_PIN = calibration.PinStream()
_ADD = FactAddition()
_DELETE = FactDeletion()


class Reflected:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        proposal, evidence = suggestion.proposal, suggestion.evidence
        action = proposal.get("action")
        if action == "pin":
            refusal = await pin_premise(conn, proposal, evidence)
            if refusal is not None:
                raise NotApplicable(refusal)
            pinned = await set_stream_pin(
                conn, int(evidence["stream_id"]), proposal["pin"], now_ms, origin="suggestion"
            )
            if pinned is None:
                raise NotApplicable(calibration.GONE)
            # The shape `PinStream.undo` reads, so that Undo takes back only this change.
            return {
                "pin": evidence.get("pin_before"),
                "origin": evidence.get("origin_before"),
                "change_id": pinned.change_id,
            }
        if action == "add":
            refusal = await addition_premise(conn, proposal)
            if refusal is not None:
                raise NotApplicable(refusal)
            return await _ADD.apply(conn, suggestion, now_ms)
        if action == "remove":
            refusal = await removal_premise(conn, proposal)
            if refusal is not None:
                raise NotApplicable(refusal)
            return await remove_fact(conn, proposal)
        raise NotApplicable(REFUSED)

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        action = suggestion.proposal.get("action")
        if action == "pin":
            await _PIN.undo(conn, suggestion, applied, now_ms)
        elif action == "add":
            await _ADD.undo(conn, suggestion, applied, now_ms)
        else:
            await _DELETE.undo(conn, suggestion, applied, now_ms)


APPLIERS[KIND] = Reflected()
