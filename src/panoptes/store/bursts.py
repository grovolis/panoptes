"""The closed bursts of a stream's lines, written by the pass and read by routines."""

from collections.abc import Sequence

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import bursts
from panoptes.pipeline.bursts import WHOLE, Burst

_DAY_MS = 86_400_000

# A stream whose patterns come and go more often than this in a day has no routine to find among
# them, so its patterns' bursts past it are counted rather than written. The stream's own, at most
# one in each gap, are always written.
DAILY_CAP = 500


async def add_bursts(
    conn: AsyncConnection,
    stream_id: int,
    whole: Sequence[Burst],
    by_pattern: Sequence[tuple[str, Burst]],
    *,
    cap: int = DAILY_CAP,
) -> int:
    """Write a batch's closed bursts; return how many of its patterns' were past the cap."""
    rows = [(WHOLE, burst) for burst in whole]
    days = {burst.start_ms // _DAY_MS for _, burst in by_pattern}
    held: dict[int, int] = {}
    c = bursts.c
    for day in days:
        held[day] = int(
            (
                await conn.execute(
                    select(func.count()).where(
                        c.stream_id == stream_id,
                        c.start_ms >= day * _DAY_MS,
                        c.start_ms < (day + 1) * _DAY_MS,
                    )
                )
            ).scalar_one()
        )
    for burst in whole:
        day = burst.start_ms // _DAY_MS
        if day in held:
            held[day] += 1
    dropped = 0
    for fp, burst in sorted(by_pattern, key=lambda pair: pair[1].start_ms):
        day = burst.start_ms // _DAY_MS
        if held[day] >= cap:
            dropped += 1
            continue
        held[day] += 1
        rows.append((fp, burst))
    if rows:
        await conn.execute(
            insert(bursts),
            [
                {
                    "stream_id": stream_id,
                    "fingerprint": fp,
                    "start_ms": burst.start_ms,
                    "end_ms": burst.end_ms,
                    "lines": burst.lines,
                }
                for fp, burst in rows
            ],
        )
    return dropped
