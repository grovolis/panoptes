"""The earlier times an issue appeared and what happened each time, read from its own events.
Triage is told them as counts, and the issue's page lists them.

Only the issue's own row is read: one stream, one key. A topic would join more, but a model wrote
it from log text, so a log line could then choose which history a problem inherits."""

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, issues
from panoptes.store.actions import ACTING_ON_IT
from panoptes.store.scorecard import by_owner
from panoptes.triage.request import Before

# Well inside SQLite's limit on the parameters of one statement.
_CHUNK = 500
_MINUTE_MS = 60_000
_WHYS = frozenset(("expected", "noise", "will_fix", "not_mine"))
_READ = ("resolved", "ignored", "reopened", "returned", "alert_sent", "muted")


@dataclass(frozen=True)
class Episode:
    began_ms: int
    ended_ms: int
    # An alert was delivered in it.
    alerted: bool
    muted: bool
    ignored: bool
    # The owner's resolve ended it, not the pipeline's.
    by_owner: bool
    # The reason the owner gave at one tap, the last of the time, if any.
    why: str | None = None


@dataclass
class _Open:
    began_ms: int
    ended_ms: int | None = None
    alerted: bool = False
    muted: bool = False
    ignored: bool = False
    by_owner: bool = False
    why: str | None = None

    def closed(self) -> Episode | None:
        if self.ended_ms is None:
            return None
        return Episode(
            self.began_ms,
            self.ended_ms,
            self.alerted,
            self.muted,
            self.ignored,
            self.by_owner,
            self.why,
        )


@dataclass(frozen=True)
class Times:
    # The earlier times, oldest first, at least one.
    earlier: list[Episode]
    # How long the time going on has lasted, or the latest lasted if it has ended.
    this_time_minutes: int


def summed(times: Times) -> Before:
    """An issue's times as the counts triage is told."""
    episodes = times.earlier
    lengths = sorted(max(0, e.ended_ms - e.began_ms) // _MINUTE_MS for e in episodes)
    return Before(
        episodes=len(episodes),
        alerted=sum(e.alerted for e in episodes),
        muted=sum(e.muted for e in episodes),
        ignored=sum(e.ignored for e in episodes),
        resolved_by_owner=sum(e.by_owner for e in episodes),
        # An ignore is the owner's doing, so a time it ended did not clear by itself.
        cleared_alone=sum(not e.by_owner and not e.ignored for e in episodes),
        # The lower of a middle pair, so that it is a length some time really had.
        usual_minutes=lengths[(len(lengths) - 1) // 2],
        this_time_minutes=times.this_time_minutes,
        said_expected=sum(e.why == "expected" for e in episodes),
        said_noise=sum(e.why == "noise" for e in episodes),
        said_will_fix=sum(e.why == "will_fix" for e in episodes),
        said_not_mine=sum(e.why == "not_mine" for e in episodes),
    )


async def read_times(
    conn: AsyncConnection, issue_ids: Collection[int], now_ms: int
) -> dict[int, Times]:
    """Each issue's earlier times, oldest first, and how long this one has lasted; an issue with
    no earlier time is left out. A time is from when the issue was first seen, or came back, to
    when it was resolved or ignored, and the one going on now, or the latest if the issue is
    resolved, is not an earlier one."""
    e, i = issue_events.c, issues.c
    wanted = list(issue_ids)
    found: dict[int, list[Episode]] = {}
    going: dict[int, _Open] = {}
    for start in range(0, len(wanted), _CHUNK):
        chunk = wanted[start : start + _CHUNK]
        began = {
            row.id: row.first_seen_ms
            for row in await conn.execute(select(i.id, i.first_seen_ms).where(i.id.in_(chunk)))
        }
        rows = await conn.execute(
            select(
                e.issue_id,
                e.type,
                e.at_ms,
                by_owner(e.detail).label("owner"),
                func.json_extract(e.detail, "$.by").label("by"),
                func.json_extract(e.detail, "$.why").label("why"),
            )
            .where(e.issue_id.in_(chunk), e.type.in_(_READ))
            .order_by(e.issue_id, e.at_ms, e.id)
        )
        for row in rows:
            if row.issue_id not in began:
                continue
            now = going.setdefault(row.issue_id, _Open(began[row.issue_id]))
            if row.owner and row.why in _WHYS:
                now.why = row.why
            if row.type == "returned":
                done = now.closed()
                # A return with no end before it is the same time going on.
                if done is not None:
                    found.setdefault(row.issue_id, []).append(done)
                    going[row.issue_id] = _Open(row.at_ms)
            elif row.type == "resolved":
                # Only the owner's resolve says who made it; the pipeline's names a window or
                # quiet hours, or no one.
                now.ended_ms, now.by_owner = row.at_ms, row.by == "owner"
            elif row.type == "reopened":
                now.ended_ms, now.by_owner = None, False
            elif row.type == "alert_sent":
                now.alerted = True
            elif row.owner and row.type == "muted":
                # Not when the owner said they were dealing with it: that time needed them.
                now.muted = now.muted or row.why not in ACTING_ON_IT
            elif row.owner and row.type == "ignored":
                now.ignored, now.ended_ms, now.by_owner = True, row.at_ms, False
    return {
        issue_id: Times(
            episodes,
            max(0, (going[issue_id].ended_ms or now_ms) - going[issue_id].began_ms) // _MINUTE_MS,
        )
        for issue_id, episodes in found.items()
    }


async def told(conn: AsyncConnection, issue_ids: Collection[int], now_ms: int) -> dict[int, Before]:
    """What triage is told of each issue's earlier times; an issue with none is left out."""
    return {
        issue_id: summed(times)
        for issue_id, times in (await read_times(conn, issue_ids, now_ms)).items()
    }
