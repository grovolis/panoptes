import json
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Text, and_, cast, delete, func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import issue_events, issues, settings, stream_changes, streams
from panoptes.learning.forgetting import _cut
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.store.actions import set_stream_pin
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    DAY_MS,
    UNDO_GONE,
    NotApplicable,
    Proposed,
    Suggestion,
)

KIND = "calibration"
DAYS = 30
MIN_ALERTS = 3
SHARE = 0.8
MIN_PINNED = 2

SKIPPED = (
    "Calibration needs 30 days of history. Keep a resolved issue's history for at least 30 days "
    "on the Watching page."
)
WAITING = "Calibration starts once it has kept 30 days of history."
# When retention was last found to be at least 30 days, on a night it had not been.
SINCE = "learning.calibration_since_ms"
STILL_ALERT = (
    "Crashes, running out of memory, failing health checks and losing contact will still alert."
)

GONE = "This stream is no longer there."
CHANGED = "Its pin has been changed since this was suggested."
UNDO_CHANGED = "Its pin has been changed since, so it has been left as it is."
STALE = (
    "What this was based on has changed since it was suggested, so the pin has been left as it is."
)

_LOWER = ("digest", "ignore")


@dataclass
class _Tally:
    alerts: int = 0
    acted: Counter[str] = field(default_factory=Counter)
    pinned: int = 0


def _by_owner(detail: Any) -> Any:
    # An event written before events said who acted was always the owner's.
    return func.coalesce(func.json_extract(detail, "$.by"), "owner") == "owner"


def _counted(stream_ids: Collection[int] | None) -> Any:
    # Hard rules alert whatever the stream's suggested pin, so the owner quieting one says nothing
    # about the stream's log issues.
    counted = and_(
        issues.c.kind == "log", issues.c.hard_rule.is_(False), issues.c.stream_id.is_not(None)
    )
    if stream_ids is None:
        return counted
    return and_(counted, issues.c.stream_id.in_(list(stream_ids)))


async def _retained(conn: AsyncConnection) -> bool:
    kept = await get_pipeline_settings(conn)
    # Shorter retention would have deleted the events of some of the window's resolved issues,
    # alerts and owner's actions alike, and the counts would understate what the owner did. An
    # open issue's events are never deleted.
    return kept.keep_resolved_days >= DAYS


async def _since(conn: AsyncConnection) -> int | None:
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == SINCE))
    ).scalar()
    try:
        held = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return None
    return held if isinstance(held, int) and not isinstance(held, bool) else None


async def _kept_since(conn: AsyncConnection, now_ms: int) -> str | None:
    """Mark when the hub began keeping 30 days of history; why calibration cannot run yet."""
    if not await _retained(conn):
        await conn.execute(delete(settings).where(settings.c.key == SINCE))
        return SKIPPED
    since = await _since(conn)
    if since is None:
        await set_setting(conn, SINCE, now_ms)
        since = now_ms
    # Retention set to 30 days keeps nothing that a shorter one had already deleted, so the
    # window is whole only once 30 days have passed since.
    if now_ms - since < DAYS * DAY_MS:
        return WAITING
    return None


async def _ready(conn: AsyncConnection, now_ms: int) -> bool:
    since = await _since(conn)
    return await _retained(conn) and since is not None and now_ms - since >= DAYS * DAY_MS


async def _tally(
    conn: AsyncConnection,
    now_ms: int,
    *,
    stream_ids: Collection[int] | None = None,
    since_ms: int | None = None,
) -> dict[int, _Tally]:
    if since_ms is None:
        since_ms = now_ms - DAYS * DAY_MS
    tally: dict[int, _Tally] = {}
    await _alerts(conn, since_ms, now_ms, tally, stream_ids)
    await _pinned(conn, since_ms, now_ms, tally, stream_ids)
    return tally


def _conditions(held: _Tally) -> tuple[bool, bool]:
    """Whether the stream's alerts were mostly quietened, and whether the owner asked for more."""
    quiet = held.alerts >= MIN_ALERTS and sum(held.acted.values()) / held.alerts >= SHARE
    return quiet, held.pinned >= MIN_PINNED


async def _alerts(
    conn: AsyncConnection,
    since_ms: int,
    now_ms: int,
    tally: dict[int, _Tally],
    stream_ids: Collection[int] | None,
) -> None:
    e = issue_events.c
    # An alert is counted when a channel first delivered it, since one that was planned and never
    # delivered asked nothing of the owner; the notifier writes one event per issue it named.
    sent = list(
        await conn.execute(
            select(e.issue_id, issues.c.stream_id, e.at_ms)
            .join(issues, issues.c.id == e.issue_id)
            .where(
                e.type == "alert_sent",
                e.at_ms >= since_ms,
                e.at_ms <= now_ms,
                _counted(stream_ids),
            )
        )
    )
    if not sent:
        return
    pin = func.json_extract(e.detail, "$.pin")
    quieting = await conn.execute(
        select(e.issue_id, e.type, e.at_ms)
        .where(
            e.issue_id.in_(list({row.issue_id for row in sent})),
            e.at_ms >= since_ms,
            e.at_ms <= now_ms,
            (e.type.in_(("muted", "ignored")) | ((e.type == "pinned") & pin.in_(_LOWER))),
            _by_owner(e.detail),
        )
        .order_by(e.at_ms, e.id)
    )
    events: dict[int, list[Any]] = {}
    for row in quieting:
        events.setdefault(row.issue_id, []).append(row)
    for row in sent:
        held = tally.setdefault(row.stream_id, _Tally())
        held.alerts += 1
        # Each alert is credited to the first thing the owner did about it, and to nothing else.
        first = next((ev for ev in events.get(row.issue_id, []) if ev.at_ms >= row.at_ms), None)
        if first is not None:
            held.acted[first.type] += 1


async def _pinned(
    conn: AsyncConnection,
    since_ms: int,
    now_ms: int,
    tally: dict[int, _Tally],
    stream_ids: Collection[int] | None,
) -> None:
    e = issue_events.c
    latest = (
        select(e.issue_id, func.max(e.id).label("event_id"))
        .where(e.type == "pinned", e.at_ms >= since_ms, e.at_ms <= now_ms)
        .group_by(e.issue_id)
        .subquery()
    )
    rows = await conn.execute(
        select(issues.c.stream_id, func.count())
        .select_from(latest)
        .join(issue_events, e.id == latest.c.event_id)
        .join(issues, issues.c.id == latest.c.issue_id)
        .where(
            func.json_extract(e.detail, "$.pin") == "alert",
            _by_owner(e.detail),
            # An alert pin the owner has since cleared or changed is no longer what they want.
            issues.c.pin == "alert",
            _counted(stream_ids),
        )
        .group_by(issues.c.stream_id)
    )
    for stream_id, count in rows:
        tally.setdefault(stream_id, _Tally()).pinned = count


def _either(parts: list[str]) -> str:
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " or " + parts[-1]


def _digest(stream: Any, held: _Tally) -> Proposed:
    muted, ignored, lowered = held.acted["muted"], held.acted["ignored"], held.acted["pinned"]
    acted = muted + ignored + lowered
    # The counts are of alerts, not of the owner's actions, since one mute can follow several
    # alerts of the same issue; so the sentence names only the kinds of action.
    verbs = _either(
        [
            text
            for count, text in (
                (muted, "muted"),
                (ignored, "ignored"),
                (lowered, "lowered the pin of"),
            )
            if count
        ]
    )
    return Proposed(
        dedupe_key=f"stream:{stream.id}",
        title=f"Send the log issues of {_cut(stream.name)} to the digest only",
        why=(
            f"{held.alerts} alerts in 30 days; after {acted} of them you {verbs} the issue. "
            f"{STILL_ALERT}"
        ),
        proposal={"pin": "digest"},
        evidence={
            "stream_id": stream.id,
            "pin_before": stream.pin,
            "origin_before": stream.pin_origin,
            "alerts": held.alerts,
            "muted": muted,
            "ignored": ignored,
            "lowered": lowered,
        },
        strength=acted,
        source_id=stream.source_id,
        stream_id=stream.id,
    )


def _alert(stream: Any, held: _Tally) -> Proposed:
    return Proposed(
        dedupe_key=f"stream:{stream.id}",
        title=f"Alert on every log issue from {_cut(stream.name)}",
        why=f"You pinned {held.pinned} of its issues to alert in the last 30 days.",
        proposal={"pin": "alert"},
        evidence={
            "stream_id": stream.id,
            "pin_before": stream.pin,
            "origin_before": stream.pin_origin,
            "pinned": held.pinned,
        },
        strength=held.pinned,
        source_id=stream.source_id,
        stream_id=stream.id,
    )


class Calibration:
    name = "calibration"
    kind = KIND
    timeout_s = PRODUCER_SECONDS
    retires = True

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        async with engine.begin() as conn:
            waiting = await _kept_since(conn, now_ms)
        if waiting is not None:
            return Produced(skipped=waiting)
        async with engine.connect() as conn:
            tally = await _tally(conn, now_ms)
            if not tally:
                return Produced()
            s = streams.c
            rows = await conn.execute(
                select(s.id, s.source_id, s.name, s.pin, s.pin_origin).where(
                    s.id.in_(list(tally)),
                    s.gone.is_(False),
                    # A pin the owner chose is never second-guessed.
                    s.pin_origin.is_distinct_from("owner"),
                )
            )
            found = list(rows)
        proposed: list[Proposed] = []
        for stream in found:
            held = tally[stream.id]
            quiet, loud = _conditions(held)
            # Both at once is the owner saying two things, and neither is the safer guess.
            if quiet and not loud and stream.pin != "digest":
                proposed.append(_digest(stream, held))
            elif loud and not quiet and stream.pin != "alert":
                proposed.append(_alert(stream, held))
        return Produced(proposed=proposed)


CALIBRATION = Calibration()


class PinStream:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        evidence = suggestion.evidence
        stream_id = int(evidence["stream_id"])
        s = streams.c
        found = (
            await conn.execute(select(s.pin, s.pin_origin, s.gone).where(s.id == stream_id))
        ).one_or_none()
        if found is None or found.gone:
            raise NotApplicable(GONE)
        before = (evidence.get("pin_before"), evidence.get("origin_before"))
        if (found.pin, found.pin_origin) != before:
            raise NotApplicable(CHANGED)
        # The producer's own question, asked again now: the owner may have acted on the stream's
        # issues, its alerts aged out of the window, or retention been shortened since the night
        # it was asked, and a skipped producer leaves its suggestions open. Accept leaves the
        # nightly mark of kept history alone and only reads it.
        pin = suggestion.proposal["pin"]
        if not await _ready(conn, now_ms):
            raise NotApplicable(STALE)
        held = (await _tally(conn, now_ms, stream_ids=[stream_id])).get(stream_id, _Tally())
        quiet, loud = _conditions(held)
        if (quiet, loud) != (pin == "digest", pin == "alert"):
            raise NotApplicable(STALE)
        pinned = await set_stream_pin(conn, stream_id, pin, now_ms, origin="suggestion")
        if pinned is None:
            raise NotApplicable(GONE)
        # Undo takes back only this change, so that it never clears a later acceptance's pin.
        return {"pin": before[0], "origin": before[1], "change_id": pinned.change_id}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        stream_id = int(suggestion.evidence["stream_id"])
        s = streams.c
        found = (
            await conn.execute(select(s.pin, s.pin_origin).where(s.id == stream_id))
        ).one_or_none()
        if found is None:
            raise NotApplicable(UNDO_GONE)
        c = stream_changes.c
        latest = (
            await conn.execute(
                select(func.max(c.id)).where(c.stream_id == stream_id, c.kind == "pinned")
            )
        ).scalar()
        # The pin and origin alone cannot tell this acceptance's pin from the same pin set by a
        # later one after the owner cleared it in between, which Undo must leave alone.
        if (found.pin, found.pin_origin) != (suggestion.proposal["pin"], "suggestion") or (
            latest is None or latest != applied.get("change_id")
        ):
            raise NotApplicable(UNDO_CHANGED)
        await set_stream_pin(
            conn, stream_id, applied.get("pin"), now_ms, origin=applied.get("origin") or "owner"
        )


APPLIERS[KIND] = PinStream()
