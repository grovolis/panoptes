import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from test_learning_forgetting import listed

from panoptes.db import schema
from panoptes.store import pipeline as store
from seed import DAY, Seed

NOW = 1_800_000_000_000


async def test_get_ignore_rules_reads_titles_for_their_own_stream_only(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    first = await seed.stream(source_id, "app")
    second = await seed.stream(source_id, "web")
    await seed.insert(
        schema.ignore_rules,
        kind="title",
        stream_id=first,
        value="ERROR job <n> failed",
        created_ms=NOW,
    )
    await seed.insert(
        schema.ignore_rules, kind="title", stream_id=second, value="ERROR other", created_ms=NOW
    )
    async with engine.connect() as conn:
        mine = await store.get_ignore_rules(conn, first)
        theirs = await store.get_ignore_rules(conn, second)
        unstored = await store.get_ignore_rules(conn, None)
    assert set(mine.titles) == {"ERROR job <n> failed"}
    assert set(theirs.titles) == {"ERROR other"}
    assert not unstored.titles
    assert not mine.whole_stream and not mine.fingerprints


async def test_rules_carry_their_ids(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    first = await seed.stream(source_id, "app")
    second = await seed.stream(source_id, "web")
    fingerprint = await seed.insert(
        schema.ignore_rules, kind="fingerprint", stream_id=first, value="abc", created_ms=NOW
    )
    # Two rules holding one value report the lowest id.
    await seed.insert(
        schema.ignore_rules, kind="fingerprint", stream_id=None, value="abc", created_ms=NOW
    )
    title = await seed.insert(
        schema.ignore_rules, kind="title", stream_id=first, value="ERROR job", created_ms=NOW
    )
    whole = await seed.insert(
        schema.ignore_rules, kind="stream", stream_id=first, value="", created_ms=NOW
    )
    await seed.insert(schema.ignore_rules, kind="stream", stream_id=first, value="", created_ms=NOW)
    regex = await seed.insert(schema.ignore_rules, kind="regex", value="deprecated", created_ms=NOW)
    async with engine.connect() as conn:
        mine = await store.get_ignore_rules(conn, first)
        theirs = await store.get_ignore_rules(conn, second)
    assert mine.fingerprints["abc"] == fingerprint
    assert mine.titles["ERROR job"] == title
    assert mine.whole_stream == whole
    assert [r.id for r in mine.regexes] == [regex]
    assert theirs.whole_stream is None and not theirs.titles


async def test_note_rule_matches_adds_and_stamps(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    rule = await seed.insert(schema.ignore_rules, kind="regex", value="x", created_ms=NOW)
    other = await seed.insert(schema.ignore_rules, kind="regex", value="y", created_ms=NOW)
    async with engine.begin() as conn:
        await store.note_rule_matches(conn, {rule: 3}, NOW + 1)
    async with engine.begin() as conn:
        await store.note_rule_matches(conn, {rule: 2, rule + 100: 7}, NOW + 2)
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(
                schema.ignore_rules.c.id,
                schema.ignore_rules.c.matches,
                schema.ignore_rules.c.last_matched_ms,
            ).order_by(schema.ignore_rules.c.id)
        )
        assert list(rows) == [(rule, 5, NOW + 2), (other, 0, None)]


async def _counted_from(engine: AsyncEngine) -> dict[int, int | None]:
    r = schema.ignore_rules.c
    async with engine.connect() as conn:
        return {
            row.id: row.counted_from_ms
            for row in await conn.execute(sa.select(r.id, r.counted_from_ms))
        }


async def test_a_stream_back_from_gone_restarts_its_rules_count(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    back = await seed.stream(source_id, "app", gone=True)
    other = await seed.stream(source_id, "web", gone=True)
    mine = await seed.insert(
        schema.ignore_rules, kind="regex", value="x", stream_id=back, created_ms=0
    )
    theirs = await seed.insert(
        schema.ignore_rules, kind="regex", value="x", stream_id=other, created_ms=0
    )
    async with engine.begin() as conn:
        await store.save_stream(conn, source_id, *listed("app"), NOW)
    async with engine.begin() as conn:
        await store.save_stream(conn, source_id, *listed("app"), NOW + 1)
    assert await _counted_from(engine) == {mine: NOW, theirs: None}


async def test_a_source_reachable_again_restarts_its_rules_count(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    down = await seed.source("down", unreachable_since_ms=NOW - DAY)
    up = await seed.source("up")
    mine = await seed.insert(
        schema.ignore_rules,
        kind="regex",
        value="x",
        stream_id=await seed.stream(down, "app"),
        created_ms=0,
    )
    theirs = await seed.insert(
        schema.ignore_rules,
        kind="regex",
        value="x",
        stream_id=await seed.stream(up, "app"),
        created_ms=0,
    )
    async with engine.begin() as conn:
        await store.mark_reachable(conn, down, NOW)
        await store.mark_reachable(conn, up, NOW)
    async with engine.begin() as conn:
        await store.mark_reachable(conn, down, NOW + 1)
    assert await _counted_from(engine) == {mine: NOW, theirs: None}


async def test_a_short_outage_leaves_its_rules_count(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    blip = await seed.source("blip", unreachable_since_ms=NOW - DAY + 1)
    held = await seed.insert(
        schema.ignore_rules,
        kind="regex",
        value="x",
        stream_id=await seed.stream(blip, "app"),
        created_ms=0,
    )
    async with engine.begin() as conn:
        await store.mark_reachable(conn, blip, NOW)
    assert await _counted_from(engine) == {held: None}
    async with engine.connect() as conn:
        since = sa.select(schema.sources.c.unreachable_since_ms).where(schema.sources.c.id == blip)
        assert await conn.scalar(since) is None


async def test_a_source_turned_on_restarts_its_rules_count(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    off = await seed.source("off", enabled=False)
    on = await seed.source("on")
    mine = await seed.insert(
        schema.ignore_rules,
        kind="regex",
        value="x",
        stream_id=await seed.stream(off, "app"),
        created_ms=0,
    )
    theirs = await seed.insert(
        schema.ignore_rules,
        kind="regex",
        value="x",
        stream_id=await seed.stream(on, "app"),
        created_ms=0,
    )
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, off, True, NOW)
        await store.set_source_enabled(conn, on, True, NOW)
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, off, True, NOW + 1)
        await store.set_source_enabled(conn, on, False, NOW + 1)
    assert await _counted_from(engine) == {mine: NOW, theirs: None}


async def test_a_gone_stream_that_fails_to_read_is_back_and_restarts_its_count(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    back = await seed.stream(source_id, "app", gone=True, last_listed_ms=NOW - 40 * DAY)
    here = await seed.stream(source_id, "web")
    mine = await seed.insert(
        schema.ignore_rules, kind="regex", value="x", stream_id=back, created_ms=0
    )
    theirs = await seed.insert(
        schema.ignore_rules, kind="regex", value="x", stream_id=here, created_ms=0
    )
    async with engine.begin() as conn:
        await store.set_stream_error(conn, back, "It could not be read.", NOW)
        await store.set_stream_error(conn, here, "It could not be read.", NOW)
    s = schema.streams.c
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(s.gone, s.last_listed_ms).where(s.id == back))).one()
    assert (row.gone, row.last_listed_ms) == (False, NOW)
    assert await _counted_from(engine) == {mine: NOW, theirs: None}


async def _error_since(engine: AsyncEngine, stream_id: int) -> int | None:
    s = schema.streams.c
    async with engine.connect() as conn:
        return await conn.scalar(sa.select(s.error_since_ms).where(s.id == stream_id))


async def test_a_failing_stream_keeps_when_it_started_failing(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    stream = await seed.stream(source_id, "app")
    async with engine.begin() as conn:
        await store.set_stream_error(conn, stream, "It could not be read.", NOW)
        await store.set_stream_error(conn, stream, "It could not be read.", NOW + 1)
    assert await _error_since(engine, stream) == NOW
    async with engine.begin() as conn:
        await store.save_stream(conn, source_id, *listed("app"), NOW + 2)
    assert await _error_since(engine, stream) is None


async def test_a_stream_that_fails_on_its_first_sighting_is_failing_from_then(
    engine: AsyncEngine,
) -> None:
    source_id = await Seed(engine, NOW).source()
    async with engine.begin() as conn:
        stream = await store.save_stream(
            conn, source_id, *listed("app"), NOW, error="It could not be read."
        )
    async with engine.begin() as conn:
        await store.save_stream(
            conn, source_id, *listed("app"), NOW + 1, error="It could not be read."
        )
    assert await _error_since(engine, stream) == NOW


async def test_a_stream_read_again_after_a_day_restarts_its_rules_count(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    long = await seed.stream(
        source_id, "app", last_error="It could not be read.", error_since_ms=NOW - DAY
    )
    short = await seed.stream(
        source_id, "web", last_error="It could not be read.", error_since_ms=NOW - DAY + 1
    )
    mine = await seed.insert(
        schema.ignore_rules, kind="regex", value="x", stream_id=long, created_ms=0
    )
    theirs = await seed.insert(
        schema.ignore_rules, kind="regex", value="x", stream_id=short, created_ms=0
    )
    async with engine.begin() as conn:
        await store.save_stream(conn, source_id, *listed("app"), NOW)
        await store.save_stream(conn, source_id, *listed("web"), NOW)
    assert await _counted_from(engine) == {mine: NOW, theirs: None}


async def test_a_stream_watched_again_restarts_its_rules_count(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    labelled = await seed.stream(source_id, "app", ignored=True)
    unreadable = await seed.stream(source_id, "web", logs_available=False)
    watched = await seed.stream(source_id, "db")
    ids = [
        await seed.insert(schema.ignore_rules, kind="regex", value="x", stream_id=s, created_ms=0)
        for s in (labelled, unreadable, watched)
    ]
    async with engine.begin() as conn:
        for name in ("app", "web", "db"):
            await store.save_stream(conn, source_id, *listed(name), NOW)
    assert await _counted_from(engine) == dict(zip(ids, (NOW, NOW, None), strict=True))
