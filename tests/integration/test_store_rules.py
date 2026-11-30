from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store import pipeline as store
from seed import Seed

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
    assert mine.titles == frozenset({"ERROR job <n> failed"})
    assert theirs.titles == frozenset({"ERROR other"})
    assert unstored.titles == frozenset()
    assert not mine.whole_stream and not mine.fingerprints
