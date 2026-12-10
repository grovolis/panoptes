"""Reading spikes: the one an issue began in, and those a digest's period saw."""

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store import spikes
from seed import DAY, H, Seed


async def spike(seed: Seed, stream: int, start: int, last: int, end: int | None, times: int) -> int:
    return await seed.insert(
        schema.spikes,
        stream_id=stream,
        start_ms=start,
        last_ms=last,
        end_ms=end,
        lines=times * 10,
        usual=10,
        times_usual=times,
        top=[],
        created_ms=start,
    )


async def test_an_issue_began_during_the_spike_its_onset_falls_in(engine: AsyncEngine) -> None:
    seed = Seed(engine, 1_767_323_045_000)
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    now = seed.now_ms
    await spike(seed, app, now - 10 * H, now - 8 * H, now - 8 * H, 50)
    going = await spike(seed, app, now - 2 * H, now, None, 80)
    during = await seed.issue(nas, app, "ERROR a", onset_ms=now - H)
    between = await seed.issue(nas, app, "ERROR b", onset_ms=now - 5 * H)
    whole = await seed.issue(nas, None, "host down", onset_ms=now - H)

    async with engine.connect() as conn:
        found = await spikes.for_issues(conn, [during, between, whole])

    assert list(found) == [during]
    assert found[during].id == going


async def test_a_period_lists_the_spikes_going_in_it_the_busiest_first(engine: AsyncEngine) -> None:
    seed = Seed(engine, 1_767_323_045_000)
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    db = await seed.stream(nas, "db")
    now = seed.now_ms
    await spike(seed, app, now - 3 * DAY, now - 3 * DAY + H, now - 3 * DAY + H, 500)
    await spike(seed, app, now - 10 * H, now - 9 * H, now - 9 * H, 20)
    await spike(seed, db, now - 2 * H, now, None, 90)

    async with engine.connect() as conn:
        found = await spikes.in_period(conn, now - DAY, now)

    assert [(s.stream, s.source, s.spike.times_usual) for s in found] == [
        ("db", "nas", 90),
        ("app", "nas", 20),
    ]
