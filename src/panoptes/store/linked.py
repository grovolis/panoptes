"""The changes linked to issues by `pipeline/linked.py`'s rule, read from what the passes recorded:
each stream's changes, and the end of each period a host could not be read."""

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_samples, issues, outages, sources, stream_changes, streams
from panoptes.pipeline.linked import KINDS, LOOKBACK_MS, Relation, Seen, linked
from panoptes.pipeline.stories import host_names, names_in
from panoptes.triage.request import Nearby

_STREAM_KINDS = sorted(KINDS - {"host_back"})


@dataclass(frozen=True)
class LinkedChange:
    at_ms: int
    # How long before the issue last began.
    before_ms: int
    kind: str
    relation: Relation
    host_id: int
    host: str
    stream_id: int | None
    stream: str | None
    # As recorded, short facts such as an image or a version; never log text.
    detail: dict[str, str]


async def linked_changes(
    conn: AsyncConnection, issue_ids: Collection[int]
) -> dict[int, list[LinkedChange]]:
    """For each issue, the changes linked to its present onset, in the rule's order."""
    if not issue_ids:
        return {}
    i = issues.c
    rows = (
        await conn.execute(
            select(i.id, i.source_id, i.stream_id, i.onset_ms, i.title).where(
                i.id.in_(list(issue_ids))
            )
        )
    ).all()
    if not rows:
        return {}
    hosts = {r.id: r.name for r in await conn.execute(select(sources.c.id, sources.c.name))}
    compiled = host_names(hosts)
    texts: dict[int, list[str]] = {r.id: [r.title] for r in rows}
    s = issue_samples.c
    for sample in await conn.execute(select(s.issue_id, s.text).where(s.issue_id.in_(list(texts)))):
        texts[sample.issue_id].append(sample.text)
    looked = {row.id: names_in(texts[row.id], compiled) - {row.source_id} for row in rows}
    # One read of every host's changes over the lookbacks of all the issues, shared out below,
    # rather than one for each issue: a page of stories asks for many at once.
    every, names = await _seen(
        conn,
        {source for row in rows for source in (row.source_id, *looked[row.id])},
        min(row.onset_ms for row in rows) - LOOKBACK_MS,
        max(row.onset_ms for row in rows),
    )
    found: dict[int, list[LinkedChange]] = {}
    for row in rows:
        named = looked[row.id]
        hosts_of = {row.source_id, *named}
        since_ms = row.onset_ms - LOOKBACK_MS
        seen = [
            one
            for one in every
            if one.source_id in hosts_of and since_ms <= one.at_ms <= row.onset_ms
        ]
        found[row.id] = [
            LinkedChange(
                one.change.at_ms,
                row.onset_ms - one.change.at_ms,
                one.change.kind,
                one.relation,
                one.change.source_id,
                hosts.get(one.change.source_id, ""),
                one.change.stream_id,
                None if one.change.stream_id is None else names.get(one.change.stream_id),
                dict(one.change.detail),
            )
            for one in linked(row.onset_ms, row.source_id, row.stream_id, named=named, seen=seen)
        ]
    return found


async def nearby_changes(
    conn: AsyncConnection, issue_ids: Collection[int]
) -> dict[int, list[Nearby]]:
    """For each issue, its linked changes on other streams of its host or on hosts it names,
    which a triage request tells beside the stream's own changes."""
    return {
        issue_id: [
            Nearby(
                c.at_ms,
                c.kind,
                "host" if c.relation == "host" else "named",
                c.host,
                c.stream,
                c.detail,
            )
            for c in found
            if c.relation != "stream"
        ]
        for issue_id, found in (await linked_changes(conn, issue_ids)).items()
    }


async def _seen(
    conn: AsyncConnection, source_ids: set[int], since_ms: int, onset_ms: int
) -> tuple[list[Seen], dict[int, str]]:
    """The changes on these hosts between `since_ms` and `onset_ms`, and their streams' names."""
    c, st = stream_changes.c, streams.c
    seen: list[Seen] = []
    names: dict[int, str] = {}
    for row in await conn.execute(
        select(c.at_ms, c.kind, c.detail, c.stream_id, st.source_id, st.name)
        .join(streams, st.id == c.stream_id)
        .where(
            st.source_id.in_(source_ids),
            c.kind.in_(_STREAM_KINDS),
            c.at_ms.between(since_ms, onset_ms),
        )
    ):
        detail = row.detail if isinstance(row.detail, dict) else {}
        seen.append(
            Seen(
                row.at_ms,
                row.kind,
                row.source_id,
                row.stream_id,
                {str(k): str(v) for k, v in detail.items()},
            )
        )
        names[row.stream_id] = row.name
    o = outages.c
    for back in await conn.execute(
        select(o.source_id, o.start_ms, o.end_ms).where(
            o.source_id.in_(source_ids), o.end_ms.between(since_ms, onset_ms)
        )
    ):
        lasted = str((back.end_ms - back.start_ms) // 60_000)
        seen.append(Seen(back.end_ms, "host_back", back.source_id, None, {"minutes_out": lasted}))
    return seen, names
