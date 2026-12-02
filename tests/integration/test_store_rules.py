import sqlalchemy as sa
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
