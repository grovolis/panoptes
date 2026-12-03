"""The forgetting producer, which suggests deleting ignore rules that no longer ignore anything,
and its applier."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock
from panoptes.db import schema
from panoptes.learning import registry
from panoptes.learning.forgetting import FORGETTING, KIND, RuleDeletion
from panoptes.learning.producers import run_producers
from panoptes.pipeline.observations import StreamSnapshot
from panoptes.sources.base import ContainerState, StreamInfo
from panoptes.store import pipeline as store
from panoptes.store.suggestions import APPLIERS, Outcome, Proposed, Status, accept, get, undo
from seed import DAY, H, Seed

QUIET_WHY = (
    "No log line has needed this ignore rule in {days} days. If what it ignored happens again, "
    "it will show as an issue unless another rule ignores it."
)


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


async def rule(seed: Seed, **values: Any) -> int:
    row: dict[str, Any] = {
        "kind": "regex",
        "value": "timeout",
        "created_ms": seed.now_ms - 40 * DAY,
    }
    return await seed.insert(schema.ignore_rules, **(row | values))


async def revision(engine: AsyncEngine, suggestion_id: int) -> int:
    async with engine.connect() as conn:
        found = await get(conn, suggestion_id)
    assert found is not None
    return found.revision


async def proposed(engine: AsyncEngine, now: int) -> list[Proposed]:
    produced = await FORGETTING(engine, now)
    assert produced.skipped is None
    return produced.proposed


async def rules(engine: AsyncEngine) -> dict[int, dict[str, Any]]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(schema.ignore_rules))
        return {row.id: dict(row._mapping) for row in rows}


async def suggestion(engine: AsyncEngine, key: str) -> tuple[int, Status]:
    s = schema.suggestions.c
    async with engine.connect() as conn:
        row = (
            await conn.execute(sa.select(s.id, s.status).where(s.kind == KIND, s.dedupe_key == key))
        ).one()
        return row.id, Status(row.status)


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


async def linked_rule(engine: AsyncEngine, suggestion_id: int) -> int | None:
    s = schema.suggestions.c
    async with engine.connect() as conn:
        return await conn.scalar(sa.select(s.rule_id).where(s.id == suggestion_id))


async def test_a_rule_quiet_for_30_days_is_suggested(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    rule_id = await rule(seed, stream_id=stream, last_matched_ms=now - 31 * DAY - 5, matches=12)
    [only] = await proposed(engine, now)
    assert only.dedupe_key == f"rule:{rule_id}"
    assert (only.rule_id, only.stream_id, only.source_id) == (rule_id, stream, source)
    assert only.proposal == {"delete_rules": [rule_id]}
    assert only.evidence == {
        "rule_id": rule_id,
        "created_ms": now - 40 * DAY,
        "quiet_since_ms": now - 31 * DAY - 5,
        "days": 31,
        "matches": 12,
    }
    assert only.strength == 31
    assert only.why == QUIET_WHY.format(days=31)


async def test_a_rule_that_matched_lately_or_is_young_is_not(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    await rule(seed, last_matched_ms=now - 29 * DAY)
    await rule(seed, created_ms=now - 20 * DAY)
    assert await proposed(engine, now) == []


async def test_old_rules_after_upgrade_wait_30_days(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    rule_id = await rule(seed, created_ms=now - 200 * DAY, counted_from_ms=now - 10 * DAY)
    assert await proposed(engine, now) == []
    [only] = await proposed(engine, now + 21 * DAY)
    assert (only.dedupe_key, only.evidence["days"]) == (f"rule:{rule_id}", 31)


async def test_a_restarted_count_outweighs_an_older_match(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    rule_id = await rule(seed, last_matched_ms=now - 40 * DAY, counted_from_ms=now - 10 * DAY)
    assert await proposed(engine, now) == []
    [only] = await proposed(engine, now + 21 * DAY)
    assert (only.dedupe_key, only.evidence["quiet_since_ms"]) == (f"rule:{rule_id}", now - 10 * DAY)


async def test_a_stream_back_from_gone_waits_30_days_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", gone=True, last_listed_ms=now - 40 * DAY)
    rule_id = await rule(seed, stream_id=stream)
    async with engine.begin() as conn:
        await store.save_stream(conn, source, *listed("app"), now)
    assert await proposed(engine, now) == []
    assert await proposed(engine, now + 29 * DAY) == []
    [only] = await proposed(engine, now + 31 * DAY)
    assert (only.dedupe_key, only.evidence["days"]) == (f"rule:{rule_id}", 31)


async def test_a_source_reachable_again_waits_30_days_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source(unreachable_since_ms=now - 40 * DAY)
    rule_id = await rule(seed, stream_id=await seed.stream(source, "app"))
    async with engine.begin() as conn:
        await store.mark_reachable(conn, source, now)
    assert await proposed(engine, now + 29 * DAY) == []
    [only] = await proposed(engine, now + 31 * DAY)
    assert only.dedupe_key == f"rule:{rule_id}"


async def test_a_source_down_for_less_than_a_day_does_not_wait_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source(unreachable_since_ms=now - 2 * H)
    rule_id = await rule(seed, stream_id=await seed.stream(source, "app"))
    async with engine.begin() as conn:
        await store.mark_reachable(conn, source, now)
    [only] = await proposed(engine, now)
    assert (only.dedupe_key, only.evidence["days"]) == (f"rule:{rule_id}", 40)


async def test_a_source_turned_on_again_waits_30_days_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source(enabled=False)
    rule_id = await rule(seed, stream_id=await seed.stream(source, "app"))
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, source, True, now)
    assert await proposed(engine, now + 29 * DAY) == []
    [only] = await proposed(engine, now + 31 * DAY)
    assert only.dedupe_key == f"rule:{rule_id}"


async def test_a_stream_that_cannot_be_read_now_is_not_judged(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(
        source, "app", last_error="It could not be read.", error_since_ms=now - 40 * DAY
    )
    await rule(seed, stream_id=stream)
    assert await proposed(engine, now) == []


async def test_a_stream_unreadable_for_hours_keeps_its_count(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(
        source, "app", last_error="It could not be read.", error_since_ms=now - 2 * H
    )
    rule_id = await rule(seed, stream_id=stream)
    async with engine.begin() as conn:
        await store.save_stream(conn, source, *listed("app"), now)
    [only] = await proposed(engine, now)
    assert (only.dedupe_key, only.evidence["days"]) == (f"rule:{rule_id}", 40)


async def test_a_stream_unreadable_for_a_day_waits_30_days_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(
        source, "app", last_error="It could not be read.", error_since_ms=now - DAY
    )
    rule_id = await rule(seed, stream_id=stream)
    async with engine.begin() as conn:
        await store.save_stream(conn, source, *listed("app"), now)
    assert await proposed(engine, now + 29 * DAY) == []
    [only] = await proposed(engine, now + 31 * DAY)
    assert only.dedupe_key == f"rule:{rule_id}"


@pytest.mark.parametrize("unwatched", [{"ignored": True}, {"logs_available": False}])
async def test_a_stream_watched_again_waits_30_days_again(
    engine: AsyncEngine, seed: Seed, now: int, unwatched: dict[str, bool]
) -> None:
    source = await seed.source()
    rule_id = await rule(seed, stream_id=await seed.stream(source, "app", **unwatched))
    async with engine.begin() as conn:
        await store.save_stream(conn, source, *listed("app"), now)
    assert await proposed(engine, now + 29 * DAY) == []
    [only] = await proposed(engine, now + 31 * DAY)
    assert only.dedupe_key == f"rule:{rule_id}"


async def test_rules_behind_a_whole_stream_rule_are_not_suggested(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    muted = await seed.stream(source, "muted")
    await rule(seed, kind="stream", stream_id=muted, value="")
    await rule(seed, stream_id=muted)
    heard = await rule(seed, stream_id=await seed.stream(source, "app"))
    assert [p.rule_id for p in await proposed(engine, now)] == [heard]


async def test_whole_stream_and_problem_rules_are_not_suggested(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await rule(seed, kind="stream", stream_id=stream, value="")
    await rule(seed, value="(", problem="This pattern cannot be used and is passed over.")
    assert await proposed(engine, now) == []


async def test_rules_of_an_unreachable_or_disabled_source_are_left(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    disabled = await seed.source("off", enabled=False)
    unreachable = await seed.source("away", unreachable_since_ms=now - DAY)
    reachable = await seed.source("nas")
    for stream in (
        await seed.stream(disabled, "a"),
        await seed.stream(unreachable, "b"),
        await seed.stream(reachable, "c", ignored=True),
        await seed.stream(reachable, "d", logs_available=False),
        await seed.stream(reachable, "e", gone=True, last_listed_ms=now - 10 * DAY),
    ):
        await rule(seed, stream_id=stream)
    assert await proposed(engine, now) == []


async def test_a_global_rule_is_suggested_without_a_stream(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    rule_id = await rule(seed)
    [only] = await proposed(engine, now)
    assert (only.rule_id, only.stream_id, only.source_id) == (rule_id, None, None)
    assert only.evidence["days"] == 40
    assert only.title == "Stop ignoring lines that match timeout"


async def test_a_gone_stream_gets_one_suggestion_for_all_its_rules(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "old-app", gone=True, last_listed_ms=now - 31 * DAY - 5)
    first = await rule(seed, stream_id=stream)
    second = await rule(seed, kind="stream", stream_id=stream, value="", created_ms=now - DAY)
    [only] = await proposed(engine, now)
    assert only.dedupe_key == f"stream:{stream}"
    assert (only.stream_id, only.source_id, only.rule_id) == (stream, source, None)
    assert only.proposal == {"delete_rules": [first, second]}
    assert only.evidence == {
        "stream_id": stream,
        "last_listed_ms": now - 31 * DAY - 5,
        "days": 31,
        "rule_ids": [first, second],
    }
    assert only.strength == 1031
    assert only.title == "Delete the 2 ignore rules for old-app"
    assert only.why == "Not seen for 31 days, so there is nothing for its rules to ignore."


async def test_a_gone_stream_with_one_rule_names_it_once(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "old-app", gone=True, last_listed_ms=now - 40 * DAY)
    await seed.stream(source, "empty", gone=True, last_listed_ms=now - 40 * DAY)
    await rule(seed, stream_id=stream, created_ms=now - DAY)
    [only] = await proposed(engine, now)
    assert only.title == "Delete the ignore rule for old-app"


async def test_a_gone_streams_long_name_is_cut(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    name = "app-" + "x" * 90
    stream = await seed.stream(source, name, gone=True, last_listed_ms=now - 40 * DAY)
    await rule(seed, stream_id=stream, created_ms=now - DAY)
    [only] = await proposed(engine, now)
    assert only.title == f"Delete the ignore rule for {name[:79]}…"


async def test_titles_name_what_the_rule_ignores(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "ERROR disk almost full", key="fp-known")
    long_title = "ERROR " + "x" * 90
    rule_ids = [
        await rule(seed, kind="fingerprint", stream_id=stream, value="fp-known"),
        await rule(seed, kind="fingerprint", stream_id=stream, value="fp-unknown"),
        await rule(seed, kind="regex", value="conn(ection)? reset"),
        await rule(seed, kind="title", stream_id=stream, value="WARN slow query"),
        await rule(seed, kind="title", stream_id=stream, value=long_title),
    ]
    titles = {p.rule_id: p.title for p in await proposed(engine, now)}
    assert [titles[rule_id] for rule_id in rule_ids] == [
        "Stop ignoring “ERROR disk almost full”",
        "Stop ignoring a pattern that has not come back",
        "Stop ignoring lines that match conn(ection)? reset",
        "Stop ignoring “WARN slow query”",
        f"Stop ignoring “{long_title[:79]}…”",
    ]


async def test_accept_deletes_and_undo_puts_the_rule_back_exactly(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR disk almost full", key="fp-known")
    rule_id = await rule(
        seed,
        kind="fingerprint",
        stream_id=stream,
        value="fp-known",
        note="noisy at night",
        matches=7,
        last_matched_ms=now - 35 * DAY,
        counted_from_ms=now - 38 * DAY,
    )
    before = (await rules(engine))[rule_id]
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"rule:{rule_id}")
    assert (
        await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    ).outcome is Outcome.DONE
    assert rule_id not in await rules(engine)
    assert await linked_rule(engine, suggestion_id) is None
    assert (
        await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    ).outcome is Outcome.DONE
    assert (await rules(engine))[rule_id] == before
    assert await linked_rule(engine, suggestion_id) == rule_id
    async with engine.connect() as conn:
        status = await conn.scalar(
            sa.select(schema.issues.c.status).where(schema.issues.c.id == issue)
        )
    assert status == "untriaged"


async def test_accept_refuses_a_rule_that_matched_since(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    rule_id = await rule(seed)
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"rule:{rule_id}")
    await seed.update(schema.ignore_rules, rule_id, matches=1, last_matched_ms=now + 1)
    held = await rules(engine)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now + 2)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "This ignore rule has matched since this was suggested.",
    )
    assert await rules(engine) == held
    assert (await suggestion(engine, f"rule:{rule_id}"))[1] is Status.EXPIRED


async def test_accept_refuses_a_rule_on_a_stream_that_matched_since(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    rule_id = await rule(seed, stream_id=await seed.stream(source, "app"))
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"rule:{rule_id}")
    async with engine.begin() as conn:
        await store.note_rule_matches(conn, {rule_id: 1}, now + 1)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now + 2)
    assert decided.sentence == "This ignore rule has matched since this was suggested."
    assert rule_id in await rules(engine)


async def test_accept_refuses_a_rule_whose_host_was_turned_off_and_on_since(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    rule_id = await rule(seed, stream_id=await seed.stream(source, "app"))
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"rule:{rule_id}")
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, source, False, now + 1)
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, source, True, now + 2)
    held = await rules(engine)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now + 3)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "This ignore rule no longer looks unused, so it has been kept.",
    )
    assert await rules(engine) == held
    assert (await suggestion(engine, f"rule:{rule_id}"))[1] is Status.EXPIRED


async def test_accept_refuses_unless_every_rule_is_still_unused(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    quiet = await rule(seed)
    young = await rule(seed, value="refused", created_ms=now - 20 * DAY)
    suggestion_id = await seed.suggestion(
        KIND, "rule:pair", proposal={"delete_rules": [quiet, young]}
    )
    held = await rules(engine)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "This ignore rule no longer looks unused, so it has been kept.",
    )
    assert await rules(engine) == held


async def test_accept_refuses_when_the_stream_came_back_and_went_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "old-app", gone=True, last_listed_ms=now - 40 * DAY)
    await rule(seed, stream_id=stream)
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"stream:{stream}")
    async with engine.begin() as conn:
        await store.save_stream(conn, source, *listed("old-app"), now + 1)
    async with engine.begin() as conn:
        await store.mark_gone(conn, source, [])
    held = await rules(engine)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now + 2)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "It has been seen again since this was suggested, so its rules are in use.",
    )
    assert await rules(engine) == held


async def test_accept_refuses_when_the_rule_is_gone(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    rule_id = await rule(seed)
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"rule:{rule_id}")
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.ignore_rules))
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "This ignore rule has already been deleted.",
    )
    assert (await suggestion(engine, f"rule:{rule_id}"))[1] is Status.EXPIRED


async def test_accept_refuses_when_a_gone_streams_rules_are_gone(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "old-app", gone=True, last_listed_ms=now - 40 * DAY)
    await rule(seed, stream_id=stream)
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"stream:{stream}")
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.ignore_rules))
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.sentence == "These ignore rules have already been deleted."


async def test_accept_refuses_when_the_stream_is_back(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "old-app", gone=True, last_listed_ms=now - 40 * DAY)
    await rule(seed, stream_id=stream)
    await rule(seed, stream_id=stream, value="refused")
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"stream:{stream}")
    await seed.update(schema.streams, stream, gone=False, last_listed_ms=now)
    held = await rules(engine)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "It has been seen again since this was suggested, so its rules are in use.",
    )
    assert await rules(engine) == held
    assert (await suggestion(engine, f"stream:{stream}"))[1] is Status.EXPIRED


async def test_accept_deletes_every_rule_of_a_gone_stream(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "old-app", gone=True, last_listed_ms=now - 40 * DAY)
    kept = await rule(seed)
    await rule(seed, stream_id=stream, created_ms=now - DAY)
    await rule(seed, kind="stream", stream_id=stream, value="", created_ms=now - DAY)
    await run_producers(engine, now, [FORGETTING])
    suggestion_id, _ = await suggestion(engine, f"stream:{stream}")
    assert (
        await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    ).outcome is Outcome.DONE
    assert set(await rules(engine)) == {kept}


async def test_undo_skips_a_rule_whose_stream_was_deleted(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    global_rule = await rule(seed)
    stream_rule = await rule(seed, stream_id=stream)
    suggestion_id = await seed.suggestion(
        KIND, "rule:mixed", proposal={"delete_rules": [global_rule, stream_rule]}
    )
    assert (
        await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    ).outcome is Outcome.DONE
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == stream))
    assert (
        await undo(engine, suggestion_id, await revision(engine, suggestion_id), now)
    ).outcome is Outcome.DONE
    assert set(await rules(engine)) == {global_rule}


async def test_undo_with_nothing_to_put_back_is_refused(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    rule_id = await rule(seed, stream_id=stream)
    # Not tied to the stream, since deleting a stream deletes the suggestions about it.
    suggestion_id = await seed.suggestion(KIND, "rule:loose", proposal={"delete_rules": [rule_id]})
    assert (
        await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    ).outcome is Outcome.DONE
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == stream))
    decided = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "This can no longer be undone.",
    )
    assert (await suggestion(engine, "rule:loose"))[1] is Status.ACCEPTED


async def test_a_rule_no_longer_quiet_expires_its_suggestion(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    rule_id = await rule(seed)
    await run_producers(engine, now, [FORGETTING])
    await seed.update(schema.ignore_rules, rule_id, matches=1, last_matched_ms=now + DAY)
    await run_producers(engine, now + 2 * DAY, [FORGETTING])
    assert (await suggestion(engine, f"rule:{rule_id}"))[1] is Status.EXPIRED


async def test_the_hub_runs_forgetting_nightly() -> None:
    assert FORGETTING in registry.producers(BOX)
    assert isinstance(APPLIERS[KIND], RuleDeletion)
