import json
from collections.abc import Collection
from typing import Any

from sqlalchemy import Text, and_, cast, delete, func, insert, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.db.schema import facts, settings, sources, streams, suggestions
from panoptes.learning.calls import write_locked
from panoptes.learning.forgetting import GONE_FIRST, _cut, source_watched, watched
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.model.spend import triage_gate
from panoptes.store.facts import MAX_FACTS
from panoptes.store.facts import count as fact_count
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    DAY_MS,
    UNDO_GONE,
    NotApplicable,
    Proposed,
    Suggestion,
)

KIND = "stale_fact"
GONE_DAYS = 30
UNUSED_DAYS = 60
# {"since": ms, "checked": ms}: since when, without a break, each night has found a model that
# triage could use, and the last night that did. Time without one says nothing about whether a fact
# is needed, since no fact could have been sent.
SINCE = "learning.facts_sendable"
# A night may run late, but a longer gap means nights that never ran, such as a hub that was
# stopped, and nothing is known of whether a model could be used in them.
LAPSE_MS = 36 * 3_600_000

GONE_WHY = (
    "Not seen for {days} days, so none of its problems are assessed and its facts are never sent."
)
UNUSED_WHY = (
    "Not sent to the model in {days} days in which a model was set up. A fact is sent only with "
    "problems of {scope} for triage to assess."
)

DELETED_ONE = "This fact has already been removed."
DELETED_ALL = "These facts have already been removed."
USED_SINCE = "This fact has been sent to the model since this was suggested, so it has been kept."
SEEN_AGAIN = "It has been seen again since this was suggested, so its facts have been kept."
NOT_UNUSED = "This fact no longer looks unused, so it has been kept."
CHANGED = "This fact has been edited since this was suggested, so it has been kept."
CHANGED_SEVERAL = (
    "At least one of these facts has been edited since this was suggested, so they have all been "
    "kept."
)
UNDO_FULL = (
    f"Putting this back would take the hub past {MAX_FACTS} facts, so nothing has been put back. "
    "Remove a fact first."
)


def _gone_title(name: str, count: int) -> str:
    if count == 1:
        return f"Forget the fact about {_cut(name)}"
    return f"Forget the {count} facts about {_cut(name)}"


def _scope(stream: str | None, host: str | None) -> str:
    if host is None:
        return "the whole hub"
    if stream is None:
        return host
    return f"{stream} on {host}"


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def _marker(conn: AsyncConnection) -> tuple[int, int] | None:
    """(since, checked), or None for no marker or one that cannot be read."""
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == SINCE))
    ).scalar()
    try:
        held = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return None
    if not isinstance(held, dict):
        return None
    since, checked = _int(held.get("since")), _int(held.get("checked"))
    if since is None or checked is None:
        return None
    return since, checked


async def _since(conn: AsyncConnection) -> int | None:
    marker = await _marker(conn)
    return None if marker is None else marker[0]


async def _gone(
    conn: AsyncConnection, now_ms: int, *, stream_id: int | None = None
) -> list[Proposed]:
    s, f = streams.c, facts.c
    query = (
        select(s.id, s.source_id, s.name, s.last_listed_ms, f.id.label("fact_id"), f.text)
        .join(facts, f.stream_id == s.id)
        .where(s.gone, s.last_listed_ms <= now_ms - GONE_DAYS * DAY_MS)
        .order_by(s.id, f.id)
    )
    if stream_id is not None:
        query = query.where(s.id == stream_id)
    by_stream: dict[int, list[Any]] = {}
    for row in await conn.execute(query):
        by_stream.setdefault(row.id, []).append(row)
    proposed: list[Proposed] = []
    for held_id, held in by_stream.items():
        first = held[0]
        fact_ids = [row.fact_id for row in held]
        days = (now_ms - first.last_listed_ms) // DAY_MS
        proposed.append(
            Proposed(
                dedupe_key=f"stream:{held_id}",
                title=_gone_title(first.name, len(fact_ids)),
                why=GONE_WHY.format(days=days),
                proposal={
                    "delete_facts": fact_ids,
                    "texts": {str(row.fact_id): row.text for row in held},
                },
                evidence={
                    "stream_id": held_id,
                    "last_listed_ms": first.last_listed_ms,
                    "days": days,
                    "fact_ids": fact_ids,
                },
                strength=GONE_FIRST + days,
                source_id=first.source_id,
                stream_id=held_id,
            )
        )
    return proposed


async def _unused(
    conn: AsyncConnection,
    now_ms: int,
    since_ms: int | None,
    *,
    fact_ids: Collection[int] | None = None,
) -> list[Proposed]:
    if since_ms is None:
        return []
    f = facts.c
    # SQLite's many-argument max is null if any argument is.
    unused_since = func.max(
        f.created_ms, func.coalesce(f.last_used_ms, 0), f.counted_from_ms, literal(since_ms)
    )
    query = (
        select(
            f.id,
            f.text,
            f.source_id,
            f.stream_id,
            f.last_used_ms,
            unused_since.label("unused_since_ms"),
            streams.c.name.label("stream_name"),
            sources.c.name.label("host"),
        )
        .select_from(
            facts.outerjoin(streams, streams.c.id == f.stream_id).outerjoin(
                sources, sources.c.id == f.source_id
            )
        )
        .where(
            unused_since <= now_ms - UNUSED_DAYS * DAY_MS,
            or_(
                f.source_id.is_(None),
                and_(f.stream_id.is_(None), source_watched()),
                and_(f.stream_id.is_not(None), watched()),
            ),
        )
        .order_by(f.id)
    )
    if fact_ids is not None:
        query = query.where(f.id.in_(list(fact_ids)))
    proposed: list[Proposed] = []
    for row in await conn.execute(query):
        days = (now_ms - row.unused_since_ms) // DAY_MS
        proposed.append(
            Proposed(
                dedupe_key=f"fact:{row.id}",
                title=f"Forget “{_cut(row.text)}”",
                why=UNUSED_WHY.format(
                    days=days,
                    scope=_scope(
                        row.stream_name if row.stream_id is not None else None,
                        row.host if row.source_id is not None else None,
                    ),
                ),
                proposal={"delete_facts": [row.id], "texts": {str(row.id): row.text}},
                evidence={
                    "fact_id": row.id,
                    "last_used_ms": row.last_used_ms,
                    "unused_since_ms": row.unused_since_ms,
                    "days": days,
                },
                strength=days,
                source_id=row.source_id,
                stream_id=row.stream_id,
            )
        )
    return proposed


async def _mark(engine: AsyncEngine, box: SecretBox, now_ms: int) -> int | None:
    """Keep the marker and give its start: restarted on a night a model can be used after a gap,
    deleted on one it cannot. It reads the gate only, and nothing is sent to a model."""
    async with write_locked(engine) as conn:
        if not (await triage_gate(conn, box, now_ms)).available:
            await conn.execute(delete(settings).where(settings.c.key == SINCE))
            return None
        marker = await _marker(conn)
        lapsed = marker is None or now_ms - marker[1] > LAPSE_MS
        since = now_ms if marker is None or lapsed else marker[0]
        await set_setting(conn, SINCE, {"since": since, "checked": now_ms})
        return since


class StaleFacts:
    name = "stale_facts"
    kind = KIND
    timeout_s = PRODUCER_SECONDS
    retires = True

    def __init__(self, box: SecretBox) -> None:
        self.box = box

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        since = await _mark(engine, self.box, now_ms)
        async with engine.connect() as conn:
            gone = await _gone(conn, now_ms)
            unused = await _unused(conn, now_ms, since)
        return Produced(proposed=gone + unused)


class FactDeletion:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        whole_stream = suggestion.dedupe_key.startswith("stream:")
        wanted = [int(fact_id) for fact_id in suggestion.proposal.get("delete_facts", [])]
        rows = list(await conn.execute(select(facts).where(facts.c.id.in_(wanted))))
        if not rows:
            raise NotApplicable(DELETED_ALL if whole_stream else DELETED_ONE)
        # The owner decided on the words the card was made from; a fact rewritten since is a fact
        # they have not been asked about. In the proposal, so that the next night offers a fresh
        # card rather than bringing this one up to date unseen. A card from before the words were
        # kept has none to compare, and is taken as it was.
        texts = suggestion.proposal.get("texts")
        if isinstance(texts, dict) and any(
            isinstance(texts.get(str(row.id)), str) and texts[str(row.id)] != row.text
            for row in rows
        ):
            raise NotApplicable(CHANGED if len(wanted) == 1 else CHANGED_SEVERAL)
        if any(
            row.last_used_ms is not None and row.last_used_ms > suggestion.created_ms
            for row in rows
        ):
            raise NotApplicable(USED_SINCE)
        # The producer's own test, asked again now with tonight's marker as it stands: the stream
        # may have come back, or a night without a model have started the count again.
        if whole_stream:
            stream_id = int(suggestion.dedupe_key.removeprefix("stream:"))
            if not await _gone(conn, now_ms, stream_id=stream_id):
                raise NotApplicable(SEEN_AGAIN)
        else:
            unused = await _unused(conn, now_ms, await _since(conn), fact_ids=wanted)
            still = {int(p.proposal["delete_facts"][0]) for p in unused}
            if any(row.id not in still for row in rows):
                raise NotApplicable(NOT_UNUSED)
        await conn.execute(delete(facts).where(facts.c.id.in_([row.id for row in rows])))
        return {"facts": [dict(row._mapping) for row in rows]}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        columns = set(facts.c.keys())
        wanted: list[dict[str, Any]] = []
        for held in applied.get("facts", []):
            values = {k: v for k, v in held.items() if k in columns}
            stream_id, source_id = values.get("stream_id"), values.get("source_id")
            if stream_id is not None and (
                await conn.scalar(select(streams.c.id).where(streams.c.id == stream_id)) is None
            ):
                continue
            if source_id is not None and (
                await conn.scalar(select(sources.c.id).where(sources.c.id == source_id)) is None
            ):
                continue
            made_by = values.get("suggestion_id")
            if made_by is not None and (
                await conn.scalar(select(suggestions.c.id).where(suggestions.c.id == made_by))
                is None
            ):
                # The suggestion that proposed it has been tidied away; the fact stands without it.
                values["suggestion_id"] = None
            wanted.append(values)
        if not wanted:
            raise NotApplicable(UNDO_GONE)
        # All of them or none, so that an Undo never puts back part of what it took.
        if await fact_count(conn) + len(wanted) > MAX_FACTS:
            raise NotApplicable(UNDO_FULL)
        for values in wanted:
            await conn.execute(insert(facts).values(values))


APPLIERS[KIND] = FactDeletion()
