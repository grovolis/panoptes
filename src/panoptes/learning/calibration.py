import dataclasses
import json
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import Text, cast, delete, func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import issue_events, issues, settings, stream_changes, streams
from panoptes.learning.forgetting import _cut
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.store.actions import keep_stream_pin, set_stream_pin
from panoptes.store.scorecard import by_owner, mostly_quietened, read_alerts, tunable
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    DAY_MS,
    UNDO_GONE,
    NotApplicable,
    Proposed,
    Suggestion,
    offer_counted,
    open_of,
)

KIND = "calibration"
DAYS = 30
MIN_PINNED = 2

SKIPPED = (
    "Calibration needs 30 days of history. Keep a resolved issue's history for at least 30 days "
    "on the Watching page."
)
WAITING = "Calibration starts once it has kept 30 days of history."
# When retention was last found to be at least 30 days, on a night it had not been.
SINCE = "learning.calibration_since_ms"

GONE = "This stream is no longer there."
CHANGED = "Its pin has been changed since this was suggested."
UNDO_CHANGED = "Its pin has been changed since, so it has been left as it is."
STALE = (
    "What this was based on has changed since it was suggested, so the pin has been left as it is."
)


@dataclass
class _Tally:
    alerts: int = 0
    acted: Counter[str] = field(default_factory=Counter)
    pinned: int = 0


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
    quiet = mostly_quietened(held.alerts, sum(held.acted.values()))
    return quiet, held.pinned >= MIN_PINNED


async def _alerts(
    conn: AsyncConnection,
    since_ms: int,
    now_ms: int,
    tally: dict[int, _Tally],
    stream_ids: Collection[int] | None,
) -> None:
    # The scorecard's own read, so that the page and this producer count the same alerts.
    for alert in await read_alerts(
        conn, since_ms, now_ms, stream_ids=stream_ids, tunable_only=True
    ):
        if alert.stream_id is None:
            continue
        held = tally.setdefault(alert.stream_id, _Tally())
        held.alerts += 1
        if alert.by is not None:
            held.acted[alert.by] += 1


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
            by_owner(e.detail),
            # An alert pin the owner has since cleared or changed is no longer what they want.
            issues.c.pin == "alert",
            tunable(stream_ids),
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
        why=(f"{held.alerts} alerts in 30 days; after {acted} of them you {verbs} the issue."),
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

# Marks a suggestion offered at the moment the owner's own action made it true, which is
# accepted without the wait for a month of kept history.
IN_CONTEXT = "in_context"


async def offer_now(conn: AsyncConnection, stream_id: int, now_ms: int) -> Suggestion | None:
    """The suggestion to send a stream's log issues to the digest, stored now if what the owner
    has just done makes the producer's condition true, so that it can be asked where they are
    and not the morning after. None when the condition does not hold, when the owner dismissed
    the same within the time a dismissal is remembered, or when the day's cap is full.

    It asks the producer's question without its wait for 30 days of kept history: with less kept,
    fewer of the stream's alerts are counted, which can only make the offer rarer."""
    held = (await _tally(conn, now_ms, stream_ids=[stream_id])).get(stream_id)
    if held is None:
        return None
    quiet, loud = _conditions(held)
    if not quiet or loud:
        return None
    s = streams.c
    stream = (
        await conn.execute(
            select(s.id, s.source_id, s.name, s.pin, s.pin_origin).where(
                s.id == stream_id,
                s.gone.is_(False),
                # A pin the owner chose is never second-guessed.
                s.pin_origin.is_distinct_from("owner"),
            )
        )
    ).one_or_none()
    if stream is None or stream.pin == "digest":
        return None
    asked = _digest(stream, held)
    asked = dataclasses.replace(asked, evidence={**asked.evidence, IN_CONTEXT: True})
    await offer_counted(conn, KIND, [asked], now_ms)
    return await open_of(conn, KIND, asked.dedupe_key)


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
        # One asked of the owner the moment their own action made it true does not wait.
        if evidence.get(IN_CONTEXT) is not True and not await _ready(conn, now_ms):
            raise NotApplicable(STALE)
        held = (await _tally(conn, now_ms, stream_ids=[stream_id])).get(stream_id, _Tally())
        quiet, loud = _conditions(held)
        if (quiet, loud) != (pin == "digest", pin == "alert"):
            raise NotApplicable(STALE)
        # A change Panoptes made alone on trial is marked as one, which the ladder reads.
        origin: Literal["suggestion", "trial"] = (
            "suggestion" if suggestion.trial_until_ms is None else "trial"
        )
        pinned = await set_stream_pin(conn, stream_id, pin, now_ms, origin=origin)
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
        if not _ours(found, suggestion) or latest is None or latest != applied.get("change_id"):
            raise NotApplicable(UNDO_CHANGED)
        before, was = applied.get("pin"), applied.get("origin")
        # A pin that was on trial had its trial ended by this change, so nothing is left to end
        # it if it were put back.
        if was == "trial":
            before = None
        origin: Literal["owner", "suggestion"] = "suggestion" if was == "suggestion" else "owner"
        await set_stream_pin(conn, stream_id, before, now_ms, origin=origin)

    async def standing(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any]
    ) -> bool:
        stream_id = int(suggestion.evidence["stream_id"])
        s, c = streams.c, stream_changes.c
        found = (
            await conn.execute(select(s.pin, s.pin_origin).where(s.id == stream_id))
        ).one_or_none()
        latest = await conn.scalar(
            select(func.max(c.id)).where(c.stream_id == stream_id, c.kind == "pinned")
        )
        return (
            found is not None
            and (found.pin, found.pin_origin) == (suggestion.proposal["pin"], "trial")
            and latest == applied.get("change_id")
        )

    async def keep(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        await keep_stream_pin(conn, int(suggestion.evidence["stream_id"]))


def _ours(found: Any, suggestion: Suggestion) -> bool:
    """Whether the stream's pin is still the one this suggestion set, on trial or kept."""
    return found.pin == suggestion.proposal["pin"] and found.pin_origin in ("suggestion", "trial")


APPLIERS[KIND] = PinStream()
