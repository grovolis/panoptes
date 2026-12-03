"""The stale facts producer, which suggests forgetting facts of a stream long gone and facts not
given to triage in 60 days in which a model was set up, and its applier."""

import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.learning import registry
from panoptes.learning.forgetting import GONE_FIRST
from panoptes.learning.producers import run_producers
from panoptes.learning.stale_facts import (
    CHANGED,
    CHANGED_SEVERAL,
    DELETED_ALL,
    DELETED_ONE,
    GONE_DAYS,
    KIND,
    NOT_UNUSED,
    SEEN_AGAIN,
    SINCE,
    UNDO_FULL,
    UNUSED_DAYS,
    USED_SINCE,
    FactDeletion,
    StaleFacts,
)
from panoptes.pipeline.observations import StreamSnapshot
from panoptes.sources.base import ContainerState, StreamInfo
from panoptes.store import facts as facts_store
from panoptes.store import pipeline as store
from panoptes.store.facts import MAX_FACTS
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.secrets import delete_secret, put_secret
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    UNDO_GONE,
    Outcome,
    Proposed,
    accept,
    get,
    undo,
)
from seed import DAY, H, Seed

GONE_WHY = (
    "Not seen for {days} days, so none of its problems are assessed and its facts are never sent."
)
UNUSED_WHY = (
    "Not given to triage in {days} days in which a model was set up. A fact is given to triage "
    "only with problems of {scope}."
)
KEY = "synthetic-provider-key-0123456789abcdef"

Closer = Callable[[AsyncEngine, SecretBox, Seed, int], Awaitable[None]]


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


async def configure(engine: AsyncEngine, box: SecretBox, **changes: Any) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}} | changes, box=box)
        await put_secret(conn, box, key_name("anthropic"), KEY, 0)


async def set_marker(engine: AsyncEngine, since: int, checked: int) -> None:
    async with engine.begin() as conn:
        await set_setting(conn, SINCE, {"since": since, "checked": checked})


async def nights_ran(engine: AsyncEngine, until: int) -> None:
    """Stand for every night with a model up to the one before `until`."""
    held = await marker(engine)
    assert held is not None
    await set_marker(engine, held["since"], until - DAY)


async def marker(engine: AsyncEngine) -> Any:
    s = schema.settings.c
    async with engine.connect() as conn:
        raw = await conn.scalar(sa.select(sa.cast(s.value, sa.Text)).where(s.key == SINCE))
    return None if raw is None else json.loads(raw)


async def fact(seed: Seed, text: str = "The backup job runs at night.", **values: Any) -> int:
    created = values.pop("created_ms", seed.now_ms - 200 * DAY)
    row: dict[str, Any] = {
        "text": text,
        "created_ms": created,
        "origin": "owner",
        "counted_from_ms": created,
    }
    return await seed.insert(schema.facts, **(row | values))


async def proposed(engine: AsyncEngine, box: SecretBox, now: int) -> list[Proposed]:
    produced = await StaleFacts(box)(engine, now)
    assert produced.skipped is None
    return produced.proposed


async def keys(engine: AsyncEngine, box: SecretBox, now: int) -> set[str]:
    return {p.dedupe_key for p in await proposed(engine, box, now)}


async def stored(engine: AsyncEngine) -> dict[int, dict[str, Any]]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(schema.facts))
        return {row.id: dict(row._mapping) for row in rows}


async def revision(engine: AsyncEngine, suggestion_id: int) -> int:
    async with engine.connect() as conn:
        found = await get(conn, suggestion_id)
    assert found is not None
    return found.revision


async def suggestion(engine: AsyncEngine, key: str) -> int:
    s = schema.suggestions.c
    async with engine.connect() as conn:
        return int(
            (
                await conn.execute(sa.select(s.id).where(s.kind == KIND, s.dedupe_key == key))
            ).scalar_one()
        )


async def offered(engine: AsyncEngine, box: SecretBox, now: int, key: str) -> int:
    await run_producers(engine, now, [StaleFacts(box)])
    return await suggestion(engine, key)


async def refused(engine: AsyncEngine, suggestion_id: int, now_ms: int, sentence: str) -> None:
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now_ms)
    assert (decided.outcome, decided.sentence) == (Outcome.NOT_APPLICABLE, sentence)


def listed(name: str) -> tuple[StreamInfo, StreamSnapshot]:
    info = StreamInfo(
        key=f"name:{name}",
        name=name,
        container_id="0" * 64,
        image="example/app:1.0",
        image_id="sha256:" + "ab" * 32,
        created_ms=0,
        log_driver="json-file",
        logs_available=True,
        ignored=False,
        tty=False,
        state=ContainerState(
            status="running",
            health=None,
            restart_count=0,
            oom_killed=False,
            exit_code=None,
            finished_ms=None,
            started_ms=None,
        ),
    )
    snapshot = StreamSnapshot(
        restart_count=0,
        restart_samples=(),
        unhealthy_since_ms=None,
        finished_ms=None,
        container_id=info.container_id,
        image_id=info.image_id,
        created_ms=0,
        status="running",
        first_seen_ms=0,
        started_ms=None,
    )
    return info, snapshot


# --- gone ----------------------------------------------------------------------------------------


async def test_a_stream_gone_for_31_days_gets_one_suggestion_for_its_facts(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 31 * DAY - 5)
    first = await fact(seed, source_id=source, stream_id=stream)
    second = await fact(seed, "It restarts on Sundays.", source_id=source, stream_id=stream)
    [only] = await proposed(engine, box, now)
    assert only.dedupe_key == f"stream:{stream}"
    assert only.proposal == {
        "delete_facts": [first, second],
        "texts": {
            str(first): "The backup job runs at night.",
            str(second): "It restarts on Sundays.",
        },
    }
    assert only.title == "Forget the 2 facts about app"
    assert only.why == GONE_WHY.format(days=31)
    assert only.strength == GONE_FIRST + 31
    assert (only.source_id, only.stream_id) == (source, stream)
    assert only.evidence == {
        "stream_id": stream,
        "last_listed_ms": now - 31 * DAY - 5,
        "days": 31,
        "fact_ids": [first, second],
    }


async def test_a_gone_stream_with_one_fact_and_a_long_name(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    name = "a" * 100
    stream = await seed.stream(source, name, gone=True, last_listed_ms=now - 40 * DAY)
    await fact(seed, source_id=source, stream_id=stream)
    [only] = await proposed(engine, box, now)
    assert only.title == f"Forget the fact about {'a' * 79}…"


async def test_a_stream_gone_for_29_days_is_left(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 29 * DAY)
    await fact(seed, source_id=source, stream_id=stream)
    assert await proposed(engine, box, now) == []
    assert GONE_DAYS == 30


# --- unused --------------------------------------------------------------------------------------


async def test_unused_waits_for_the_marker(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    later = now + 61 * DAY
    never = await fact(seed)
    stale = await fact(seed, "One.", last_used_ms=later - 61 * DAY)
    await fact(seed, "Two.", last_used_ms=later - 59 * DAY)
    await fact(seed, "Three.", created_ms=later - 10 * DAY)
    # The first night with a model only starts the count.
    assert await proposed(engine, box, now) == []
    assert await marker(engine) == {"since": now, "checked": now}
    await nights_ran(engine, later)
    assert await keys(engine, box, later) == {f"fact:{never}", f"fact:{stale}"}
    assert await marker(engine) == {"since": now, "checked": later}
    assert UNUSED_DAYS == 60


async def test_an_unused_suggestion_says_what_it_would_be_sent_with(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    source = await seed.source("nas")
    stream = await seed.stream(source, "app")
    long_text = "b" * 120
    hub = await fact(seed, long_text, last_used_ms=now - 70 * DAY)
    host = await fact(seed, "Host.", source_id=source)
    own = await fact(seed, "Stream.", source_id=source, stream_id=stream)
    found = {p.dedupe_key: p for p in await proposed(engine, box, now)}
    assert set(found) == {f"fact:{hub}", f"fact:{host}", f"fact:{own}"}
    assert found[f"fact:{hub}"].title == f"Forget “{'b' * 79}…”"
    assert found[f"fact:{hub}"].why == UNUSED_WHY.format(days=70, scope="the whole hub")
    assert found[f"fact:{hub}"].strength == 70
    assert found[f"fact:{hub}"].proposal == {"delete_facts": [hub], "texts": {str(hub): long_text}}
    assert (found[f"fact:{hub}"].source_id, found[f"fact:{hub}"].stream_id) == (None, None)
    assert found[f"fact:{host}"].title == "Forget “Host.”"
    assert found[f"fact:{host}"].why == UNUSED_WHY.format(days=100, scope="nas")
    assert (found[f"fact:{host}"].source_id, found[f"fact:{host}"].stream_id) == (source, None)
    assert found[f"fact:{own}"].why == UNUSED_WHY.format(days=100, scope="app on nas")
    assert (found[f"fact:{own}"].source_id, found[f"fact:{own}"].stream_id) == (source, stream)


async def _no_provider(engine: AsyncEngine, box: SecretBox, seed: Seed, at: int) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": None}}, box=box)


async def _dry_run(engine: AsyncEngine, box: SecretBox, seed: Seed, at: int) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"dry_run": True}, box=box)


async def _capped(engine: AsyncEngine, box: SecretBox, seed: Seed, at: int) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"monthly_cap_usd": "1.00"}, box=box)
    await seed.call(at - 1, None, "reported", cost_micro=2_000_000)


async def _no_key(engine: AsyncEngine, box: SecretBox, seed: Seed, at: int) -> None:
    async with engine.begin() as conn:
        await delete_secret(conn, key_name("anthropic"))


@pytest.mark.parametrize("close", [_no_provider, _dry_run, _capped, _no_key])
async def test_a_night_without_a_usable_model_deletes_the_marker(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int, close: Closer
) -> None:
    await configure(engine, box)
    fact_id = await fact(seed)
    assert await proposed(engine, box, now) == []
    shut = now + DAY
    await close(engine, box, seed, shut)
    assert await proposed(engine, box, shut) == []
    assert await marker(engine) is None
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.model_calls))
    await configure(engine, box, dry_run=False, monthly_cap_usd=None)
    restarted = now + 2 * DAY
    assert await proposed(engine, box, restarted) == []
    assert await marker(engine) == {"since": restarted, "checked": restarted}
    await nights_ran(engine, now + 61 * DAY)
    assert await proposed(engine, box, now + 61 * DAY) == []
    await nights_ran(engine, restarted + 60 * DAY)
    assert await keys(engine, box, restarted + 60 * DAY) == {f"fact:{fact_id}"}


async def test_nights_that_never_ran_do_not_count(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await fact(seed)
    assert await proposed(engine, box, now) == []
    # The hub was stopped: the next night is 61 days on, with none between.
    back = now + 61 * DAY
    assert await proposed(engine, box, back) == []
    assert await marker(engine) == {"since": back, "checked": back}


async def test_a_night_late_by_hours_keeps_the_count(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - 36 * H)
    fact_id = await fact(seed)
    assert await keys(engine, box, now) == {f"fact:{fact_id}"}
    await set_marker(engine, now - 100 * DAY, now - 36 * H - 1)
    assert await keys(engine, box, now) == set()
    assert await marker(engine) == {"since": now, "checked": now}


async def test_nights_run_daily_for_61_days_offer_the_unused_fact(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    fact_id = await fact(seed)
    # The 61st night is the first 60 days after the first.
    for day in range(60):
        assert await proposed(engine, box, now + day * DAY) == []
    assert await keys(engine, box, now + 60 * DAY) == {f"fact:{fact_id}"}
    assert await marker(engine) == {"since": now, "checked": now + 60 * DAY}


@pytest.mark.parametrize("held", [7, {"since": 7}, {"since": True, "checked": 7}, "x", [1, 2]])
async def test_a_marker_that_cannot_be_read_starts_again(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int, held: Any
) -> None:
    await configure(engine, box)
    await fact(seed)
    async with engine.begin() as conn:
        await set_setting(conn, SINCE, held)
    assert await proposed(engine, box, now) == []
    assert await marker(engine) == {"since": now, "checked": now}


async def test_no_model_ever_judges_nothing(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await fact(seed)
    assert await proposed(engine, box, now) == []
    assert await marker(engine) is None


async def test_a_source_turned_on_again_starts_its_facts_count_again(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    back = await seed.source("back", enabled=False)
    held = await fact(seed, source_id=back, stream_id=await seed.stream(back, "app"))
    own = await fact(seed, "Host.", source_id=back)
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, back, True, now - 10 * DAY)
    always = await fact(seed, "Hub.")
    assert await keys(engine, box, now) == {f"fact:{always}"}
    await nights_ran(engine, now + 51 * DAY)
    assert await keys(engine, box, now + 51 * DAY) == {
        f"fact:{always}",
        f"fact:{held}",
        f"fact:{own}",
    }


async def test_facts_of_what_is_not_watched_are_not_judged_unused(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    disabled = await seed.source("off", enabled=False)
    unreachable = await seed.source("away", unreachable_since_ms=now - DAY)
    reachable = await seed.source("nas")
    for source in (disabled, unreachable):
        await fact(seed, source_id=source)
        await fact(seed, source_id=source, stream_id=await seed.stream(source, "a"))
    for stream in (
        await seed.stream(reachable, "c", ignored=True),
        await seed.stream(reachable, "d", logs_available=False),
        await seed.stream(reachable, "e", last_error="It cannot be read."),
        await seed.stream(reachable, "f", gone=True, last_listed_ms=now - 10 * DAY),
    ):
        await fact(seed, source_id=reachable, stream_id=stream)
    assert await proposed(engine, box, now) == []


async def test_the_marker_is_read_and_written_under_the_write_lock(
    engine: AsyncEngine, box: SecretBox, now: int
) -> None:
    await configure(engine, box)
    seen: list[tuple[int, str]] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        seen.append((id(conn), statement))

    sa.event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        await proposed(engine, box, now)
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", record)
    begun = [i for i, (_, statement) in enumerate(seen) if statement == "BEGIN IMMEDIATE"]
    written = [i for i, (_, statement) in enumerate(seen) if statement.startswith("INSERT")]
    assert begun and written
    assert begun[0] < written[0]
    assert seen[begun[0]][0] == seen[written[0]][0]
    # Every statement up to the marker's write ran on the locked connection, the gate's reads and
    # the marker's own read included.
    assert {conn for conn, _ in seen[begun[0] : written[0] + 1]} == {seen[begun[0]][0]}
    assert await marker(engine) == {"since": now, "checked": now}


# --- accept and undo -----------------------------------------------------------------------------


async def test_accept_deletes_and_undo_puts_the_fact_back_exactly(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    fact_id = await fact(seed, source_id=source, stream_id=stream, last_used_ms=now - 80 * DAY)
    before = (await stored(engine))[fact_id]
    suggestion_id = await offered(engine, box, now, f"fact:{fact_id}")
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.outcome is Outcome.DONE
    assert fact_id not in await stored(engine)
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert undone.outcome is Outcome.DONE
    assert (await stored(engine))[fact_id] == before


async def test_accept_and_undo_every_fact_of_a_gone_stream(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    first = await fact(seed, source_id=source, stream_id=stream)
    second = await fact(seed, "Two.", source_id=source, stream_id=stream)
    before = await stored(engine)
    suggestion_id = await offered(engine, box, now, f"stream:{stream}")
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.outcome is Outcome.DONE
    assert await stored(engine) == {}
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert undone.outcome is Outcome.DONE
    assert await stored(engine) == before
    assert set(before) == {first, second}


async def test_undo_restores_a_model_fact_whose_suggestion_has_gone(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    origin = await seed.suggestion("fact", "source:1:abc")
    fact_id = await fact(seed, origin="suggestion", suggestion_id=origin)
    suggestion_id = await offered(engine, box, now, f"fact:{fact_id}")
    await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.suggestions).where(schema.suggestions.c.id == origin))
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert undone.outcome is Outcome.DONE
    restored = (await stored(engine))[fact_id]
    assert (restored["origin"], restored["suggestion_id"]) == ("suggestion", None)


async def test_accept_refuses_a_fact_sent_since(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    fact_id = await fact(seed)
    suggestion_id = await offered(engine, box, now, f"fact:{fact_id}")
    async with engine.begin() as conn:
        await facts_store.mark_used(conn, [fact_id], now + 1)
    await refused(engine, suggestion_id, now + 2, USED_SINCE)
    assert USED_SINCE == (
        "This fact has been given to triage since this was suggested, so it has been kept."
    )
    assert fact_id in await stored(engine)


async def test_accept_refuses_a_fact_removed_since(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    fact_id = await fact(seed)
    suggestion_id = await offered(engine, box, now, f"fact:{fact_id}")
    async with engine.begin() as conn:
        assert await facts_store.remove(conn, fact_id)
    await refused(engine, suggestion_id, now, DELETED_ONE)


async def test_accept_refuses_when_a_gone_streams_facts_are_removed(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    fact_id = await fact(seed, source_id=source, stream_id=stream)
    suggestion_id = await offered(engine, box, now, f"stream:{stream}")
    async with engine.begin() as conn:
        assert await facts_store.remove(conn, fact_id)
    await refused(engine, suggestion_id, now, DELETED_ALL)


async def test_accept_refuses_when_the_stream_is_back(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    fact_id = await fact(seed, source_id=source, stream_id=stream)
    suggestion_id = await offered(engine, box, now, f"stream:{stream}")
    async with engine.begin() as conn:
        await store.save_stream(conn, source, *listed("app"), now)
    await refused(engine, suggestion_id, now, SEEN_AGAIN)
    assert fact_id in await stored(engine)


async def test_accept_refuses_once_the_count_has_started_again(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    fact_id = await fact(seed)
    suggestion_id = await offered(engine, box, now, f"fact:{fact_id}")
    # A night with no usable model deletes the marker, and the fact's time starts again.
    async with engine.begin() as conn:
        await set_model_settings(conn, {"dry_run": True}, box=box)
    await StaleFacts(box)(engine, now + DAY)
    await refused(engine, suggestion_id, now + DAY, NOT_UNUSED)
    assert fact_id in await stored(engine)


async def test_accept_refuses_a_fact_edited_since_and_keeps_it(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    fact_id = await fact(seed)
    suggestion_id = await offered(engine, box, now, f"fact:{fact_id}")
    async with engine.begin() as conn:
        assert await facts_store.edit(conn, fact_id, "The backup job runs at dawn.")
    await refused(engine, suggestion_id, now, CHANGED)
    assert (await stored(engine))[fact_id]["text"] == "The backup job runs at dawn."


async def test_a_night_after_an_edit_offers_a_fresh_card_with_the_new_words(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    fact_id = await fact(seed)
    first = await offered(engine, box, now, f"fact:{fact_id}")
    async with engine.begin() as conn:
        assert await facts_store.edit(conn, fact_id, "The backup job runs at dawn.")
    await run_producers(engine, now + DAY, [StaleFacts(box)])
    async with engine.connect() as conn:
        old = await get(conn, first)
        rows = list(
            await conn.execute(
                sa.select(schema.suggestions).where(
                    schema.suggestions.c.kind == KIND, schema.suggestions.c.status == "open"
                )
            )
        )
    assert old is not None and old.status == "superseded"
    [fresh] = rows
    assert fresh.proposal["texts"] == {str(fact_id): "The backup job runs at dawn."}
    decided = await accept(engine, fresh.id, fresh.revision, now + DAY)
    assert decided.outcome is Outcome.DONE
    assert fact_id not in await stored(engine)


async def test_accept_refuses_a_gone_streams_facts_when_one_was_edited_since(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    first = await fact(seed, source_id=source, stream_id=stream)
    second = await fact(seed, "Two.", source_id=source, stream_id=stream)
    suggestion_id = await offered(engine, box, now, f"stream:{stream}")
    async with engine.begin() as conn:
        assert await facts_store.edit(conn, second, "Two, rewritten.")
    await refused(engine, suggestion_id, now, CHANGED_SEVERAL)
    assert set(await stored(engine)) == {first, second}


async def test_accept_refuses_a_gone_streams_only_fact_edited_since_as_one_fact(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    only = await fact(seed, source_id=source, stream_id=stream)
    suggestion_id = await offered(engine, box, now, f"stream:{stream}")
    async with engine.begin() as conn:
        assert await facts_store.edit(conn, only, "One, rewritten.")
    await refused(engine, suggestion_id, now, CHANGED)
    assert set(await stored(engine)) == {only}


async def test_a_suggestion_from_before_texts_were_kept_reads_its_facts_as_unchanged(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    fact_id = await fact(seed, source_id=source, stream_id=stream)
    suggestion_id = await seed.suggestion(
        KIND,
        f"stream:{stream}",
        proposal={"delete_facts": [fact_id]},
    )
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.outcome is Outcome.DONE
    assert await stored(engine) == {}


async def test_undo_restores_nothing_that_would_take_the_hub_past_the_limit(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    await fact(seed, source_id=source, stream_id=stream)
    await fact(seed, "Two.", source_id=source, stream_id=stream)
    suggestion_id = await offered(engine, box, now, f"stream:{stream}")
    await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    # Room for one of the two, which is not enough: an Undo puts back all it took or nothing.
    for n in range(MAX_FACTS - 1):
        await fact(seed, f"Fact {n}.")
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert (undone.outcome, undone.sentence) == (Outcome.NOT_APPLICABLE, UNDO_FULL)
    assert len(await stored(engine)) == MAX_FACTS - 1
    assert UNDO_FULL == (
        "Putting this back would take the hub past 100 facts, so nothing has been put back. "
        "Remove a fact first."
    )


async def test_undo_restores_up_to_the_limit_exactly(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    await fact(seed, source_id=source, stream_id=stream)
    suggestion_id = await offered(engine, box, now, f"stream:{stream}")
    await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    for n in range(MAX_FACTS - 1):
        await fact(seed, f"Fact {n}.")
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert undone.outcome is Outcome.DONE
    assert len(await stored(engine)) == MAX_FACTS


async def test_undo_skips_a_fact_whose_stream_was_deleted(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    fact_id = await fact(seed, source_id=source, stream_id=stream)
    # Not tied to the stream, since deleting a stream deletes the suggestions about it.
    suggestion_id = await seed.suggestion(
        KIND, f"stream:{stream}", proposal={"delete_facts": [fact_id]}
    )
    await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == stream))
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert (undone.outcome, undone.sentence) == (Outcome.NOT_APPLICABLE, UNDO_GONE)
    assert await stored(engine) == {}


async def test_undo_skips_a_fact_whose_source_was_deleted(
    engine: AsyncEngine, box: SecretBox, seed: Seed, now: int
) -> None:
    await configure(engine, box)
    await set_marker(engine, now - 100 * DAY, now - DAY)
    source = await seed.source()
    hub = await fact(seed, "Hub.")
    own = await fact(seed, source_id=source)
    suggestion_id = await seed.suggestion(KIND, "fact:mixed", proposal={"delete_facts": [hub, own]})
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.outcome is Outcome.DONE
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.sources).where(schema.sources.c.id == source))
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert undone.outcome is Outcome.DONE
    assert set(await stored(engine)) == {hub}


def test_registered() -> None:
    found = [p for p in registry.producers(BOX) if isinstance(p, StaleFacts)]
    assert len(found) == 1
    [producer] = found
    assert (producer.name, producer.kind, producer.timeout_s, producer.retires) == (
        "stale_facts",
        "stale_fact",
        300,
        True,
    )
    assert KIND == "stale_fact"
    assert SINCE == "learning.facts_sendable"
    assert isinstance(APPLIERS[KIND], FactDeletion)
