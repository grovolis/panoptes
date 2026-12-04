"""Writing the bursts a pass closed, and the daily cap on a stream's patterns' bursts."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.pipeline.bursts import Burst
from panoptes.store.bursts import add_bursts
from seed import DAY, MIN, Seed

NOW = 1_767_323_045_000
DAY0 = NOW - NOW % DAY


async def test_a_streams_patterns_bursts_past_the_daily_cap_are_counted_not_written(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    stream = await seed.stream(await seed.source(), "app")
    whole = [Burst(DAY0, DAY0 + MIN, 4)]
    patterns = [(f"{n:032x}", Burst(DAY0 + n * MIN, DAY0 + n * MIN, 1)) for n in range(4)]
    # Yesterday's do not count against today.
    yesterday = [("f" * 32, Burst(DAY0 - DAY, DAY0 - DAY, 1))]
    async with engine.begin() as conn:
        dropped = await add_bursts(conn, stream, whole, patterns + yesterday, cap=3)
        assert dropped == 2
        # The stream's own are written past the cap.
        assert await add_bursts(conn, stream, whole, patterns[:1], cap=3) == 1
        rows = (
            await conn.execute(
                sa.select(schema.bursts.c.fingerprint, schema.bursts.c.start_ms).order_by(
                    schema.bursts.c.id
                )
            )
        ).all()
    assert rows == [
        ("", DAY0),
        ("f" * 32, DAY0 - DAY),
        (patterns[0][0], DAY0),
        (patterns[1][0], DAY0 + MIN),
        ("", DAY0),
    ]
