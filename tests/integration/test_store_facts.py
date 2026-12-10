import sqlalchemy as sa
from pytest import mark, raises
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.store import facts as store
from panoptes.store import pipeline
from panoptes.store.facts import EMPTY, FULL, HOLDS_SECRET, TOO_LONG, Fact
from panoptes.store.model import holds_stored_key, key_name
from panoptes.store.secrets import put_secret
from seed import DAY, Seed

NOW = 1_800_000_000_000


def _fact(
    fact_id: int,
    text: str,
    *,
    source_id: int | None = None,
    stream_id: int | None = None,
    origin: str = "owner",
    created_ms: int = NOW,
) -> Fact:
    return Fact(fact_id, source_id, stream_id, text, created_ms, origin, None, None, created_ms)


async def _row(engine: AsyncEngine, fact_id: int) -> Fact | None:
    async with engine.connect() as conn:
        return next((f for f in await store.all_facts(conn) if f.id == fact_id), None)


async def test_add_keeps_what_it_was_given_and_fills_the_source_from_the_stream(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    stream_id = await seed.stream(source_id, "web")
    async with engine.begin() as conn:
        hub = await store.add(conn, text="  Backups run at night.\n", now_ms=NOW)
        on_stream = await store.add(conn, text="Web is quiet.", stream_id=stream_id, now_ms=NOW + 1)
        agreeing = await store.add(
            conn, text="Same.", source_id=source_id, stream_id=stream_id, now_ms=NOW + 2
        )
    assert await _row(engine, hub) == Fact(
        hub, None, None, "Backups run at night.", NOW, "owner", None, None, NOW
    )
    assert await _row(engine, on_stream) == Fact(
        on_stream, source_id, stream_id, "Web is quiet.", NOW + 1, "owner", None, None, NOW + 1
    )
    stored = await _row(engine, agreeing)
    assert stored is not None and stored.source_id == source_id


async def test_add_refuses_a_stream_given_with_another_source(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    first = await seed.source("alpha")
    second = await seed.source("beta")
    stream_id = await seed.stream(first, "web")
    async with engine.begin() as conn:
        with raises(ValueError):
            await store.add(conn, text="x", source_id=second, stream_id=stream_id, now_ms=NOW)
        with raises(ValueError):
            await store.add(conn, text="x", stream_id=stream_id + 100, now_ms=NOW)
        with raises(ValueError):
            await store.add(conn, text="x", source_id=second + 100, now_ms=NOW)
    async with engine.connect() as conn:
        assert await store.count(conn) == 0


@mark.parametrize(
    ("text", "sentence"),
    [
        ("", EMPTY),
        (" \n\t ", EMPTY),
        ("a" * 301, TOO_LONG),
        ("a" * 300 + " " + "b" * 50, TOO_LONG),
        ("password=hunter2", HOLDS_SECRET),
    ],
)
async def test_add_refuses_text_the_owner_may_not_keep(
    engine: AsyncEngine, text: str, sentence: str
) -> None:
    assert store.owner_problem(text) == sentence
    async with engine.begin() as conn:
        with raises(ValueError, match=sentence):
            await store.add(conn, text=text, now_ms=NOW)
    async with engine.connect() as conn:
        assert await store.count(conn) == 0


def test_the_owner_may_keep_300_characters_and_the_sentences_are_fixed() -> None:
    assert store.owner_problem("a" * 300) is None
    assert store.owner_problem("Nightly backups are noisy.") is None
    assert EMPTY == "Write the fact first."
    assert TOO_LONG == "A fact can be at most 300 characters."
    assert FULL == "There are already 100 facts. Remove one first."
    assert HOLDS_SECRET == (
        "This fact holds what looks like a key or a secret, so it was not saved. Remove it first."  # noqa: S105
    )
    assert (store.MAX_TEXT, store.MAX_FACTS, store.FACTS_BYTES) == (300, 100, 2048)


async def test_the_101st_fact_is_refused(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    for number in range(store.MAX_FACTS):
        await seed.insert(
            schema.facts, text=f"f{number}", created_ms=NOW, origin="owner", counted_from_ms=NOW
        )
    async with engine.begin() as conn:
        with raises(ValueError, match=FULL):
            await store.add(conn, text="one too many", now_ms=NOW)
    async with engine.connect() as conn:
        assert await store.count(conn) == store.MAX_FACTS


async def test_edit_makes_the_fact_the_owners_and_keeps_when_it_was_used(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    suggestion = await seed.suggestion("fact")
    async with engine.begin() as conn:
        fact_id = await store.add(
            conn, text="Before.", now_ms=NOW, origin="suggestion", suggestion_id=suggestion
        )
        await store.mark_used(conn, [fact_id], NOW + 5)
    async with engine.begin() as conn:
        assert await store.edit(conn, fact_id, " After\nit. ") is True
        assert await store.edit(conn, fact_id + 1, "Nothing there.") is False
    changed = await _row(engine, fact_id)
    # Used once before the edit, which keeps both when and how often.
    assert changed == Fact(
        fact_id, None, None, "After it.", NOW, "owner", suggestion, NOW + 5, NOW, uses=1
    )
    async with engine.begin() as conn:
        with raises(ValueError, match=EMPTY):
            await store.edit(conn, fact_id, "  ")
        with raises(ValueError, match=HOLDS_SECRET):
            await store.edit(conn, fact_id, "token: ghp_" + "a" * 36)
    assert await _row(engine, fact_id) == changed


async def test_an_origin_that_is_neither_the_owners_nor_a_suggestions_is_refused(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        with raises(ValueError):
            await store.add(conn, text="x", now_ms=NOW, origin="model")
    async with engine.connect() as conn:
        assert await store.count(conn) == 0


async def test_edit_refuses_a_text_that_is_long_once_cleaned_and_keeps_the_old_one(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        fact_id = await store.add(conn, text="Before.", now_ms=NOW)
    async with engine.begin() as conn:
        with raises(ValueError, match=TOO_LONG):
            await store.edit(conn, fact_id, "a" * 300 + " " + "b" * 50)
    stored = await _row(engine, fact_id)
    assert stored is not None and stored.text == "Before."


async def test_remove_says_whether_there_was_a_fact(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        fact_id = await store.add(conn, text="x", now_ms=NOW)
    async with engine.begin() as conn:
        assert await store.remove(conn, fact_id) is True
        assert await store.remove(conn, fact_id) is False


async def test_a_stream_going_takes_its_facts_and_a_suggestion_going_leaves_the_fact(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    doomed = await seed.stream(source_id, "web")
    kept = await seed.stream(source_id, "app")
    suggestion = await seed.suggestion("fact")
    async with engine.begin() as conn:
        mine = await store.add(conn, text="web", stream_id=doomed, now_ms=NOW)
        theirs = await store.add(conn, text="app", stream_id=kept, now_ms=NOW)
        suggested = await store.add(
            conn, text="s", now_ms=NOW, origin="suggestion", suggestion_id=suggestion
        )
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == doomed))
        await conn.execute(
            sa.delete(schema.suggestions).where(schema.suggestions.c.id == suggestion)
        )
    assert await _row(engine, mine) is None
    assert await _row(engine, theirs) is not None
    left = await _row(engine, suggested)
    assert left is not None and left.suggestion_id is None


async def test_a_source_going_takes_its_facts_and_its_streams(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    stream_id = await seed.stream(source_id, "web")
    async with engine.begin() as conn:
        await store.add(conn, text="host", source_id=source_id, now_ms=NOW)
        await store.add(conn, text="web", stream_id=stream_id, now_ms=NOW)
        hub = await store.add(conn, text="hub", now_ms=NOW)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.sources).where(schema.sources.c.id == source_id))
    async with engine.connect() as conn:
        assert [f.id for f in await store.all_facts(conn)] == [hub]


async def test_a_stream_fact_needs_its_source(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    stream_id = await seed.stream(await seed.source("alpha"), "web")
    with raises(sa.exc.IntegrityError):
        await seed.insert(
            schema.facts,
            stream_id=stream_id,
            text="x",
            created_ms=NOW,
            origin="owner",
            counted_from_ms=NOW,
        )


async def test_listing_names_each_fact_and_orders_hub_then_source_then_stream(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    web = await seed.stream(alpha, "web")
    async with engine.begin() as conn:
        on_stream = await store.add(conn, text="1", stream_id=web, now_ms=NOW)
        on_source = await store.add(conn, text="2", source_id=alpha, now_ms=NOW)
        on_hub = await store.add(conn, text="3", now_ms=NOW)
        second_hub = await store.add(conn, text="4", now_ms=NOW)
    async with engine.connect() as conn:
        listed = await store.listing(conn)
    assert [(n.fact.id, n.scope, n.name, n.host) for n in listed] == [
        (on_hub, "hub", None, None),
        (second_hub, "hub", None, None),
        (on_source, "source", "alpha", "alpha"),
        (on_stream, "stream", "web", "alpha"),
    ]


async def test_exists_same_reads_case_and_spacing_in_the_same_scope_only(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    web = await seed.stream(alpha, "web")
    async with engine.begin() as conn:
        await store.add(conn, text="Backups run at NIGHT.", stream_id=web, now_ms=NOW)
    async with engine.connect() as conn:
        assert await store.exists_same(conn, "backups  run at night.", alpha, web)
        assert not await store.exists_same(conn, "backups run at night.", alpha, None)
        assert not await store.exists_same(conn, "backups run at night.", None, None)
        assert not await store.exists_same(conn, "backups run daily.", alpha, web)
    assert store.normalised("  Ab\tC \n d ") == "ab c d"


async def test_mark_used_stamps_only_the_ids_given(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        first = await store.add(conn, text="1", now_ms=NOW)
        second = await store.add(conn, text="2", now_ms=NOW)
        third = await store.add(conn, text="3", now_ms=NOW)
    async with engine.begin() as conn:
        await store.mark_used(conn, {first, third}, NOW + 9)
        await store.mark_used(conn, [], NOW + 10)
    async with engine.connect() as conn:
        used = {f.id: f.last_used_ms for f in await store.all_facts(conn)}
    assert used == {first: NOW + 9, second: None, third: NOW + 9}


async def test_mark_used_counts_each_request_a_fact_was_sent_with(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        first = await store.add(conn, text="1", now_ms=NOW)
        second = await store.add(conn, text="2", now_ms=NOW)
    async with engine.begin() as conn:
        await store.mark_used(conn, [first], NOW + 1)
        await store.mark_used(conn, [first, second], NOW + 2)
        await store.mark_used(conn, [first], NOW + 3)
    async with engine.connect() as conn:
        uses = {f.id: f.uses for f in await store.all_facts(conn)}
    assert uses == {first: 3, second: 1}


def test_chosen_gives_the_stream_then_the_source_then_the_hub_within_the_budget() -> None:
    big = "x" * 900
    facts = [
        _fact(1, big),
        _fact(2, big, source_id=1),
        _fact(3, big, source_id=1, stream_id=7),
    ]
    assert [f.id for f in store.chosen(facts, 1, 7, limit=2048)] == [3, 2]


def test_chosen_skips_what_does_not_fit_and_takes_a_smaller_one_after_it() -> None:
    facts = [
        _fact(1, "a" * 1500, source_id=1),
        _fact(2, "b" * 800, source_id=1),
        _fact(3, "c" * 400, source_id=1),
    ]
    assert [f.id for f in store.chosen(facts, 1, None)] == [1, 3]


def test_chosen_measures_bytes_not_characters() -> None:
    facts = [_fact(1, "é" * 300, source_id=1), _fact(2, "é" * 300, source_id=1)]
    assert [f.id for f in store.chosen(facts, 1, None, limit=1000)] == [1]
    assert [f.id for f in store.chosen(facts, 1, None, limit=1200)] == [1, 2]


def test_chosen_puts_the_owners_facts_before_suggested_ones_then_the_oldest() -> None:
    facts = [
        _fact(1, "suggested old", source_id=1, origin="suggestion", created_ms=1),
        _fact(2, "owner new", source_id=1, created_ms=9),
        _fact(3, "owner old", source_id=1, created_ms=2),
        _fact(4, "suggested new", source_id=1, origin="suggestion", created_ms=8),
    ]
    assert [f.id for f in store.chosen(facts, 1, None)] == [3, 2, 1, 4]


def test_chosen_never_gives_another_streams_or_sources_facts() -> None:
    facts = [
        _fact(1, "mine", source_id=1, stream_id=7),
        _fact(2, "their stream", source_id=1, stream_id=8),
        _fact(3, "their source", source_id=2),
        _fact(4, "their stream, their source", source_id=2, stream_id=9),
        _fact(5, "hub"),
    ]
    assert [f.id for f in store.chosen(facts, 1, 7)] == [1, 5]
    assert [f.id for f in store.chosen(facts, 1, None)] == [5]


async def test_restarting_a_stream_restarts_only_its_facts(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    web = await seed.stream(source_id, "web")
    app = await seed.stream(source_id, "app")
    async with engine.begin() as conn:
        on_web = await store.add(conn, text="web", stream_id=web, now_ms=NOW - DAY)
        on_app = await store.add(conn, text="app", stream_id=app, now_ms=NOW - DAY)
        on_host = await store.add(conn, text="host", source_id=source_id, now_ms=NOW - DAY)
        on_hub = await store.add(conn, text="hub", now_ms=NOW - DAY)
    async with engine.begin() as conn:
        await pipeline._restart_rule_counts(conn, NOW, stream_id=web)
    assert await _counted_from(engine) == {
        on_web: NOW,
        on_app: NOW - DAY,
        on_host: NOW - DAY,
        on_hub: NOW - DAY,
    }


async def test_restarting_a_source_restarts_its_own_facts_and_its_streams(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    beta = await seed.source("beta")
    alpha_web = await seed.stream(alpha, "web")
    beta_web = await seed.stream(beta, "web")
    async with engine.begin() as conn:
        on_alpha = await store.add(conn, text="1", source_id=alpha, now_ms=NOW - DAY)
        on_alpha_web = await store.add(conn, text="2", stream_id=alpha_web, now_ms=NOW - DAY)
        on_beta = await store.add(conn, text="3", source_id=beta, now_ms=NOW - DAY)
        on_beta_web = await store.add(conn, text="4", stream_id=beta_web, now_ms=NOW - DAY)
        on_hub = await store.add(conn, text="5", now_ms=NOW - DAY)
    async with engine.begin() as conn:
        await pipeline._restart_rule_counts(conn, NOW, source_id=alpha)
    assert await _counted_from(engine) == {
        on_alpha: NOW,
        on_alpha_web: NOW,
        on_beta: NOW - DAY,
        on_beta_web: NOW - DAY,
        on_hub: NOW - DAY,
    }


async def test_a_source_turned_back_on_restarts_its_facts(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    off = await seed.source("off", enabled=False)
    async with engine.begin() as conn:
        fact_id = await store.add(conn, text="x", source_id=off, now_ms=NOW - DAY)
    async with engine.begin() as conn:
        await pipeline.set_source_enabled(conn, off, True, NOW)
    assert await _counted_from(engine) == {fact_id: NOW}


async def _counted_from(engine: AsyncEngine) -> dict[int, int]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(schema.facts.c.id, schema.facts.c.counted_from_ms))
    return {row.id: row.counted_from_ms for row in rows}


async def test_holds_stored_key_finds_a_stored_provider_key_in_a_text(
    engine: AsyncEngine, box: SecretBox
) -> None:
    key = "kr-plainword-123456"
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name("openai"), key, NOW)
        await put_secret(conn, box, key_name("anthropic"), "none", NOW)
    async with engine.connect() as conn:
        assert await holds_stored_key(conn, box, f"The key is {key}, keep it.")
        assert not await holds_stored_key(conn, box, "Nothing to see, none of it.")
        assert not await holds_stored_key(conn, box, "")
