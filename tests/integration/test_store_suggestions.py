from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.auth.grants import Scope
from panoptes.db import schema
from panoptes.store import suggestions as store
from panoptes.store.grants import create_token_grant
from panoptes.store.suggestions import Decided, NotApplicable, Outcome, Proposed, Status
from seed import DAY, Seed
from suggestions_fake import FakeApplier, register, written

NOW = int(datetime(2026, 12, 2, 12, tzinfo=UTC).timestamp() * 1000)


def _proposed(key: str, strength: float = 0.0, **proposal: object) -> Proposed:
    return Proposed(
        dedupe_key=key,
        title=f"Title {key}",
        why="Because.",
        proposal=proposal or {"a": 1},
        evidence={"seen": 3},
        strength=strength,
    )


async def _status(engine: AsyncEngine, key: str) -> list[tuple[Status, int | None]]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(schema.suggestions.c.status, schema.suggestions.c.decided_ms)
            .where(schema.suggestions.c.dedupe_key == key)
            .order_by(schema.suggestions.c.id)
        )
        return [(Status(row.status), row.decided_ms) for row in rows]


async def _revisions(engine: AsyncEngine, key: str) -> list[int]:
    async with engine.connect() as conn:
        rows = await conn.scalars(
            sa.select(schema.suggestions.c.revision)
            .where(schema.suggestions.c.dedupe_key == key)
            .order_by(schema.suggestions.c.id)
        )
        return list(rows)


async def _open_keys(engine: AsyncEngine, kind: str = "test") -> set[str]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(schema.suggestions.c.dedupe_key).where(
                schema.suggestions.c.kind == kind,
                schema.suggestions.c.status == "open",
            )
        )
        return {row.dedupe_key for row in rows}


async def test_offer_inserts_open(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        added = await store.offer(
            conn,
            "test",
            [_proposed("k1", 0.5, mute=["a", "b"])],
            NOW,
        )
    assert added == 1
    async with engine.connect() as conn:
        listing = await store.listing(conn, NOW)
        found = await store.get(conn, listing.open[0].id)
    assert found is not None
    assert found.status is Status.OPEN
    assert found.created_ms == NOW
    assert found.decided_ms is None
    assert found.applied is None
    assert (found.kind, found.dedupe_key) == ("test", "k1")
    assert (found.title, found.why) == ("Title k1", "Because.")
    assert found.proposal == {"mute": ["a", "b"]}
    assert found.evidence == {"seen": 3}
    assert found.revision == 0


async def test_offer_caps_three_a_day_strongest_first(engine: AsyncEngine) -> None:
    proposals = [_proposed(f"k{n}", float(n)) for n in range(1, 6)]
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", proposals, NOW) == 3
    assert await _open_keys(engine) == {"k5", "k4", "k3"}
    async with engine.begin() as conn:
        later = [_proposed("k6"), _proposed("k7")]
        assert await store.offer(conn, "test", later, NOW) == 0
        assert await store.offer(conn, "test", later, NOW + DAY + 1) == 2


async def test_room_is_what_the_cap_has_left_for_the_kind(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        assert await store.room(conn, "test", NOW) == 3
        await store.offer(conn, "test", [_proposed("k1"), _proposed("k2")], NOW)
        assert await store.room(conn, "test", NOW) == 1
        assert await store.room(conn, "other", NOW) == 3
        assert await store.room(conn, "test", NOW + DAY) == 3


async def test_room_counts_against_the_cap_a_kind_registers(engine: AsyncEngine) -> None:
    store.CAPS["test_kind"] = 5
    try:
        async with engine.begin() as conn:
            await store.offer(conn, "test_kind", [_proposed(f"k{n}") for n in range(4)], NOW)
            assert await store.room(conn, "test_kind", NOW) == 1
            assert await store.room(conn, "other", NOW) == 3
    finally:
        del store.CAPS["test_kind"]


async def test_offer_counted_says_how_many_the_cap_left_out(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(
        key="gone", status="dismissed", created_ms=NOW - 2 * DAY, decided_ms=NOW - DAY
    )
    async with engine.begin() as conn:
        await store.offer(conn, "test", [_proposed("k1")], NOW)
        offered = await store.offer_counted(
            conn,
            "test",
            [_proposed("k1"), _proposed("gone"), _proposed("k2"), _proposed("k3"), _proposed("k4")],
            NOW,
        )
    # The refreshed and the dismissed keys take no room and are not left out by it.
    assert offered == store.Offered(taken=2, crowded=1)
    assert await _open_keys(engine) == {"k1", "k2", "k3"}


async def test_the_cap_counts_twenty_hours_so_tomorrow_night_offers_again(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed(f"a{n}") for n in range(3)], NOW) == 3
        hour = await store.offer(conn, "test", [_proposed("b1")], NOW + 3_600_000)
        assert hour == 0
        tomorrow = [_proposed(f"c{n}") for n in range(3)]
        assert await store.offer(conn, "test", tomorrow, NOW + DAY - 30_000) == 3


async def test_the_cap_is_for_each_kind(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed(f"k{n}") for n in range(3)], NOW) == 3
        assert await store.offer(conn, "other", [_proposed("o1")], NOW) == 1


async def test_dismissed_key_is_not_offered_for_ninety_days(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="k1", status="dismissed", decided_ms=NOW - 89 * DAY)
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed("k1")], NOW) == 0
    await seed.suggestion(key="k2", status="dismissed", decided_ms=NOW - 91 * DAY)
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed("k2")], NOW) == 1


async def test_new_evidence_supersedes_the_open_one(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="k1", proposal={"a": 1}, created_ms=NOW - DAY)
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed("k1", a=2)], NOW) == 1
    assert await _status(engine, "k1") == [(Status.SUPERSEDED, NOW), (Status.OPEN, None)]
    assert await _revisions(engine, "k1") == [1, 0]


async def test_same_proposal_again_adds_nothing(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="k1", proposal={"a": 1}, created_ms=NOW - 2 * DAY)
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed("k1", a=1)], NOW) == 0
    assert await _status(engine, "k1") == [(Status.OPEN, None)]


async def test_an_unchanged_one_is_refreshed_in_place(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    suggestion_id = await seed.suggestion(
        key="k1", proposal={"a": 1}, evidence={"seen": 1}, created_ms=NOW - 2 * DAY
    )
    refreshed = Proposed(
        dedupe_key="k1",
        title="New title",
        why="New reason.",
        proposal={"a": 1},
        evidence={"seen": 9},
    )
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [refreshed], NOW) == 0
    found = await _found(engine, suggestion_id)
    assert (found.title, found.why, found.evidence) == ("New title", "New reason.", {"seen": 9})
    assert (found.status, found.created_ms) == (Status.OPEN, NOW - 2 * DAY)
    assert await _status(engine, "k1") == [(Status.OPEN, None)]
    # A page read before the refresh can still accept what it shows.
    assert found.revision == 0


async def test_kinds_with_the_same_key_are_apart(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(kind="other", key="k1", proposal={"a": 1})
    await seed.suggestion(kind="other", key="k2", status="dismissed", decided_ms=NOW - DAY)
    async with engine.begin() as conn:
        added = await store.offer(conn, "test", [_proposed("k1", a=1), _proposed("k2")], NOW)
    assert added == 2
    assert await _open_keys(engine) == {"k1", "k2"}
    assert await _open_keys(engine, "other") == {"k1"}
    assert await _status(engine, "k1") == [(Status.OPEN, None), (Status.OPEN, None)]


async def test_a_changed_one_cut_by_the_cap_still_retires_the_old_one(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="changed", proposal={"a": 1}, created_ms=NOW - 2 * DAY)
    await seed.suggestion(key="same", proposal={"a": 1}, created_ms=NOW - 2 * DAY)
    proposals = [_proposed(f"n{n}", 5.0 + n) for n in range(3)] + [
        _proposed("changed", 1.0, a=2),
        _proposed("same", 0.0, a=1),
    ]
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", proposals, NOW) == 3
    assert await _status(engine, "changed") == [(Status.SUPERSEDED, NOW)]
    assert await _revisions(engine, "changed") == [1]
    assert await _status(engine, "same") == [(Status.OPEN, None)]
    assert await _open_keys(engine) == {"n0", "n1", "n2", "same"}


async def test_an_unchanged_one_does_not_use_up_the_cap(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="k1", proposal={"a": 1}, created_ms=NOW - 2 * DAY)
    proposals = [_proposed("k1", 9.0, a=1)] + [_proposed(f"n{n}", float(n)) for n in range(3)]
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", proposals, NOW) == 3


async def test_retire_expires_what_no_longer_holds(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(kind="test", key="k1")
    await seed.suggestion(kind="test", key="k2")
    await seed.suggestion(kind="other", key="k3")
    async with engine.begin() as conn:
        assert await store.retire(conn, "test", {"k1"}, NOW) == 1
    assert await _status(engine, "k1") == [(Status.OPEN, None)]
    assert await _status(engine, "k2") == [(Status.EXPIRED, NOW)]
    assert await _status(engine, "k3") == [(Status.OPEN, None)]
    assert (await _revisions(engine, "k1"), await _revisions(engine, "k2")) == ([0], [1])


async def test_tidy_lapses_an_old_open_suggestion_and_forgets_old_decisions(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="old", created_ms=NOW - 31 * DAY)
    await seed.suggestion(key="young", created_ms=NOW - 29 * DAY)
    await seed.suggestion(key="gone", status="dismissed", decided_ms=NOW - 91 * DAY)
    await seed.suggestion(key="kept", status="dismissed", decided_ms=NOW - 89 * DAY)
    await seed.suggestion(key="lapsed-gone", status="lapsed", decided_ms=NOW - 91 * DAY)
    async with engine.begin() as conn:
        await store.tidy(conn, NOW)
    assert await _status(engine, "old") == [(Status.LAPSED, NOW)]
    assert await _status(engine, "young") == [(Status.OPEN, None)]
    assert await _status(engine, "gone") == []
    assert await _status(engine, "kept") == [(Status.DISMISSED, NOW - 89 * DAY)]
    assert await _status(engine, "lapsed-gone") == []
    assert (await _revisions(engine, "old"), await _revisions(engine, "young")) == ([1], [0])


async def test_a_lapsed_key_is_not_offered_again_for_90_days(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="k1", created_ms=NOW - 31 * DAY)
    async with engine.begin() as conn:
        await store.tidy(conn, NOW)
        assert await store.offer(conn, "test", [_proposed("k1")], NOW) == 0
    assert await _status(engine, "k1") == [(Status.LAPSED, NOW)]
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed("k1")], NOW + 89 * DAY) == 0
        assert await store.offer(conn, "test", [_proposed("k1")], NOW + 91 * DAY) == 1


async def test_an_expired_key_is_offered_again(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="k1")
    async with engine.begin() as conn:
        assert await store.retire(conn, "test", set(), NOW) == 1
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed("k1")], NOW + DAY) == 1
    assert await _status(engine, "k1") == [(Status.EXPIRED, NOW), (Status.OPEN, None)]


async def test_a_lapsed_suggestion_is_not_listed_as_decided(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="l", status="lapsed", decided_ms=NOW - DAY)
    await seed.suggestion(key="x", status="expired", decided_ms=NOW - DAY)
    async with engine.connect() as conn:
        listing = await store.listing(conn, NOW)
        assert await store.open_count(conn) == 0
    assert [s.dedupe_key for s in listing.recent] == ["x"]
    assert listing.open == []
    assert listing.open_total == 0


async def test_listing_shows_twenty_and_counts_the_rest(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    for n in range(23):
        await seed.suggestion(key=f"k{n}", created_ms=NOW - (30 - n) * 60_000)
    async with engine.connect() as conn:
        listing = await store.listing(conn, NOW)
        assert await store.open_count(conn) == 23
    assert len(listing.open) == store.SHOWN == 20
    assert listing.open_total == 23
    assert [s.dedupe_key for s in listing.open[:2]] == ["k22", "k21"]


async def test_listing_recent_skips_superseded_and_old(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="a", status="accepted", decided_ms=NOW - DAY)
    await seed.suggestion(key="d", status="dismissed", decided_ms=NOW - 2 * DAY)
    await seed.suggestion(key="x", status="expired", decided_ms=NOW - 3 * DAY)
    await seed.suggestion(key="s", status="superseded", decided_ms=NOW - DAY)
    await seed.suggestion(key="old", status="accepted", decided_ms=NOW - 8 * DAY)
    await seed.suggestion(key="o")
    async with engine.connect() as conn:
        listing = await store.listing(conn, NOW)
    assert [s.dedupe_key for s in listing.recent] == ["a", "d", "x"]
    assert [s.dedupe_key for s in listing.open] == ["o"]


async def test_one_open_suggestion_for_a_kind_and_key(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.suggestion(key="k1")
    await seed.suggestion(key="k1", kind="other")
    with pytest.raises(sa.exc.IntegrityError):
        await seed.suggestion(key="k1")


@pytest.mark.parametrize("subject", ["source", "issue"])
async def test_suggestion_goes_with_what_it_is_about(engine: AsyncEngine, subject: str) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    stream_id = await seed.stream(source_id, "web")
    issue_id = await seed.issue(source_id, stream_id, "boom")
    rule_id = await seed.insert(
        schema.ignore_rules, kind="stream", stream_id=None, value="web", created_ms=NOW
    )
    subjects = {
        "source": (schema.sources, source_id),
        "issue": (schema.issues, issue_id),
        "rule": (schema.ignore_rules, rule_id),
    }
    table, row_id = subjects[subject]
    about: dict[str, Any] = {f"{subject}_id": row_id}
    suggestion_id = await seed.suggestion(**about)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(table).where(table.c.id == row_id))
    async with engine.connect() as conn:
        assert await store.get(conn, suggestion_id) is None


async def test_suggestion_outlives_the_rule_it_is_about(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    rule_id = await seed.insert(
        schema.ignore_rules, kind="stream", stream_id=None, value="web", created_ms=NOW
    )
    suggestion_id = await seed.suggestion(rule_id=rule_id, status="accepted", decided_ms=NOW)
    rules = schema.ignore_rules
    async with engine.begin() as conn:
        await conn.execute(sa.delete(rules).where(rules.c.id == rule_id))
    found = await _found(engine, suggestion_id)
    assert (found.status, found.rule_id) == (Status.ACCEPTED, None)


async def test_suggestion_goes_with_its_stream(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source()
    stream_id = await seed.stream(source_id, "web")
    suggestion_id = await seed.suggestion(stream_id=stream_id)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == stream_id))
    async with engine.connect() as conn:
        assert await store.get(conn, suggestion_id) is None
        assert (await store.listing(conn, NOW)).open == []


@pytest.fixture
def seed(engine: AsyncEngine) -> Seed:
    return Seed(engine, NOW)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeApplier:
    return register(monkeypatch)


async def _found(engine: AsyncEngine, suggestion_id: int) -> store.Suggestion:
    async with engine.connect() as conn:
        found = await store.get(conn, suggestion_id)
    assert found is not None
    return found


def _done(decided: Decided) -> store.Suggestion:
    assert decided.outcome is Outcome.DONE, decided
    assert decided.suggestion is not None
    return decided.suggestion


async def _dismiss(engine: AsyncEngine, suggestion_id: int, revision: int, now_ms: int) -> Decided:
    async with engine.begin() as conn:
        return await store.dismiss(conn, suggestion_id, revision, now_ms)


async def test_accept_applies_and_records(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    committed = _done(await store.accept(engine, suggestion_id, 0, NOW))
    found = await _found(engine, suggestion_id)
    assert committed == found
    assert found.status is Status.ACCEPTED
    assert found.decided_ms == NOW
    assert found.applied == {"key": "test.applied", "at": NOW}
    assert found.revision == 1
    assert await written(engine)


async def test_second_accept_is_refused(engine: AsyncEngine, seed: Seed, fake: FakeApplier) -> None:
    suggestion_id = await seed.suggestion()
    accepted = _done(await store.accept(engine, suggestion_id, 0, NOW))
    for revision in (0, accepted.revision):
        again = await store.accept(engine, suggestion_id, revision, NOW + 1)
        assert again == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_ACCEPT)
    assert fake.applied == 1
    assert (await _found(engine, suggestion_id)).decided_ms == NOW


async def test_accept_that_cannot_apply_rolls_back_and_expires(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    fake.fail_apply = NotApplicable("No.")
    refused = await store.accept(engine, suggestion_id, 0, NOW)
    assert refused == Decided(Outcome.NOT_APPLICABLE, "No.")
    assert not await written(engine)
    found = await _found(engine, suggestion_id)
    assert (found.status, found.decided_ms, found.applied) == (Status.EXPIRED, NOW, None)
    assert found.revision == 1


async def test_accept_that_fails_unexpectedly_rolls_back(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    fake.fail_apply = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        await store.accept(engine, suggestion_id, 0, NOW)
    assert not await written(engine)
    found = await _found(engine, suggestion_id)
    assert (found.status, found.decided_ms, found.applied) == (Status.OPEN, None, None)
    assert found.revision == 0


async def test_accept_unknown_kind_expires(engine: AsyncEngine, seed: Seed) -> None:
    suggestion_id = await seed.suggestion(kind="vanished")
    decided = await store.accept(engine, suggestion_id, 0, NOW)
    assert decided == Decided(Outcome.NOT_APPLICABLE, store.NO_APPLIER)
    found = await _found(engine, suggestion_id)
    assert (found.status, found.decided_ms, found.revision) == (Status.EXPIRED, NOW, 1)


async def test_accept_unknown_kind_already_decided_is_wrong_state(
    engine: AsyncEngine, seed: Seed
) -> None:
    suggestion_id = await seed.suggestion(kind="vanished", status="dismissed", decided_ms=NOW)
    decided = await store.accept(engine, suggestion_id, 0, NOW + 1)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_ACCEPT)
    assert (await _found(engine, suggestion_id)).status is Status.DISMISSED


async def test_accept_missing_is_no_such(engine: AsyncEngine, seed: Seed) -> None:
    assert await store.accept(engine, 999, 0, NOW) == Decided(Outcome.NO_SUCH)


async def test_dismiss_twice_is_refused(engine: AsyncEngine, seed: Seed, fake: FakeApplier) -> None:
    suggestion_id = await seed.suggestion()
    dismissed = _done(await _dismiss(engine, suggestion_id, 0, NOW))
    assert (dismissed.status, dismissed.decided_ms, dismissed.revision) == (
        Status.DISMISSED,
        NOW,
        1,
    )
    for revision in (0, dismissed.revision):
        again = await _dismiss(engine, suggestion_id, revision, NOW + 1)
        assert again == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_ACCEPT)
    assert await _dismiss(engine, 999, 0, NOW + 1) == Decided(Outcome.NO_SUCH)
    found = await _found(engine, suggestion_id)
    assert (found.status, found.decided_ms) == (Status.DISMISSED, NOW)
    assert fake.applied == 0


@pytest.mark.parametrize("decision", ["accept", "dismiss"])
async def test_a_decision_on_a_stale_revision_is_refused(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, decision: str
) -> None:
    # A page read it open; elsewhere it was dismissed and the dismissal undone since, so it is open
    # again, but not as that page saw it.
    suggestion_id = await seed.suggestion()
    dismissed = _done(await _dismiss(engine, suggestion_id, 0, NOW))
    reopened = _done(await store.undo(engine, suggestion_id, dismissed.revision, NOW + 1))
    assert (reopened.status, reopened.revision) == (Status.OPEN, 2)
    if decision == "accept":
        decided = await store.accept(engine, suggestion_id, 0, NOW + 2)
    else:
        decided = await _dismiss(engine, suggestion_id, 0, NOW + 2)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_ACCEPT)
    assert fake.applied == 0
    assert await _status(engine, "k1") == [(Status.OPEN, None)]


async def test_dismiss_then_undo_reopens(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    dismissed = _done(await _dismiss(engine, suggestion_id, 0, NOW))
    reopened = _done(await store.undo(engine, suggestion_id, dismissed.revision, NOW + 1))
    found = await _found(engine, suggestion_id)
    assert reopened == found
    assert (found.status, found.decided_ms, found.applied) == (Status.OPEN, None, None)
    assert found.revision == 2
    assert fake.undone == 0


async def test_undo_of_accept_reverses_and_reopens(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    accepted = _done(await store.accept(engine, suggestion_id, 0, NOW))
    reopened = _done(await store.undo(engine, suggestion_id, accepted.revision, NOW + 1))
    assert not await written(engine)
    found = await _found(engine, suggestion_id)
    assert reopened == found
    assert (found.status, found.decided_ms, found.applied) == (Status.OPEN, None, None)
    assert fake.undone == 1


async def test_undo_refused_when_the_key_was_offered_again(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    accepted = _done(await store.accept(engine, suggestion_id, 0, NOW))
    await seed.suggestion()
    decided = await store.undo(engine, suggestion_id, accepted.revision, NOW + 1)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    assert fake.undone == 0
    assert await written(engine)
    assert (await _found(engine, suggestion_id)).status is Status.ACCEPTED


async def test_undo_is_not_refused_by_another_kind_with_the_key(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    accepted = _done(await store.accept(engine, suggestion_id, 0, NOW))
    await seed.suggestion(kind="other")
    _done(await store.undo(engine, suggestion_id, accepted.revision, NOW + 1))
    assert (await _found(engine, suggestion_id)).status is Status.OPEN


async def test_undo_that_cannot_apply_keeps_the_acceptance(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    accepted = _done(await store.accept(engine, suggestion_id, 0, NOW))
    fake.fail_undo = NotApplicable("No.")
    assert await store.undo(engine, suggestion_id, accepted.revision, NOW + 1) == Decided(
        Outcome.NOT_APPLICABLE, "No."
    )
    assert await written(engine)
    found = await _found(engine, suggestion_id)
    assert (found.status, found.decided_ms, found.revision) == (Status.ACCEPTED, NOW, 1)
    assert found.applied == {"key": "test.applied", "at": NOW}


async def test_undo_that_fails_unexpectedly_rolls_back(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    accepted = _done(await store.accept(engine, suggestion_id, 0, NOW))
    fake.fail_undo = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        await store.undo(engine, suggestion_id, accepted.revision, NOW + 1)
    assert await written(engine)
    assert (await _found(engine, suggestion_id)).status is Status.ACCEPTED


async def test_undo_without_its_applier_is_gone(
    engine: AsyncEngine, seed: Seed, monkeypatch: pytest.MonkeyPatch, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    accepted = _done(await store.accept(engine, suggestion_id, 0, NOW))
    monkeypatch.delitem(store.APPLIERS, "test")
    decided = await store.undo(engine, suggestion_id, accepted.revision, NOW + 1)
    assert decided == Decided(Outcome.NOT_APPLICABLE, store.UNDO_GONE)
    assert (await _found(engine, suggestion_id)).status is Status.ACCEPTED


async def test_undo_of_open_is_wrong_state(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    expired_id = await seed.suggestion(key="k2", status="expired", decided_ms=NOW)
    lapsed_id = await seed.suggestion(key="k3", status="lapsed", decided_ms=NOW)
    for target in (suggestion_id, expired_id, lapsed_id):
        decided = await store.undo(engine, target, 0, NOW + 1)
        assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    assert await store.undo(engine, 999, 0, NOW) == Decided(Outcome.NO_SUCH)
    assert fake.undone == 0


def _read_as(monkeypatch: pytest.MonkeyPatch, earlier: store.Suggestion) -> None:
    """Stand in for a request that read the suggestion before another request decided it."""

    async def read(conn: object, wanted: int) -> store.Suggestion:
        return earlier

    monkeypatch.setattr(store, "get", read)


async def test_an_accept_read_before_a_dismissal_does_not_win(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, monkeypatch: pytest.MonkeyPatch
) -> None:
    suggestion_id = await seed.suggestion()
    earlier = await _found(engine, suggestion_id)
    _done(await _dismiss(engine, suggestion_id, 0, NOW))
    _read_as(monkeypatch, earlier)
    decided = await store.accept(engine, suggestion_id, earlier.revision, NOW + 1)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_ACCEPT)
    assert fake.applied == 0
    assert await _status(engine, "k1") == [(Status.DISMISSED, NOW)]


async def test_an_undo_of_a_dismissal_read_before_another_undo_does_not_win(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, monkeypatch: pytest.MonkeyPatch
) -> None:
    suggestion_id = await seed.suggestion(status="dismissed", decided_ms=NOW)
    earlier = await _found(engine, suggestion_id)
    _done(await store.undo(engine, suggestion_id, earlier.revision, NOW + 1))
    _read_as(monkeypatch, earlier)
    decided = await store.undo(engine, suggestion_id, earlier.revision, NOW + 2)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    assert await _status(engine, "k1") == [(Status.OPEN, None)]


async def test_an_undo_of_an_acceptance_read_before_another_undo_does_not_win(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, monkeypatch: pytest.MonkeyPatch
) -> None:
    suggestion_id = await seed.suggestion()
    earlier = _done(await store.accept(engine, suggestion_id, 0, NOW))
    _done(await store.undo(engine, suggestion_id, earlier.revision, NOW + 1))
    _read_as(monkeypatch, earlier)
    decided = await store.undo(engine, suggestion_id, earlier.revision, NOW + 2)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    assert fake.undone == 1
    assert await _status(engine, "k1") == [(Status.OPEN, None)]


@pytest.mark.parametrize("decision", ["accepted", "dismissed"])
async def test_undo_restarts_the_life_of_an_old_suggestion(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, decision: str
) -> None:
    suggestion_id = await seed.suggestion(created_ms=NOW - 31 * DAY)
    if decision == "accepted":
        decided = _done(await store.accept(engine, suggestion_id, 0, NOW))
    else:
        decided = _done(await _dismiss(engine, suggestion_id, 0, NOW))
    _done(await store.undo(engine, suggestion_id, decided.revision, NOW + 1))
    async with engine.begin() as conn:
        await store.tidy(conn, NOW + 1)
    found = await _found(engine, suggestion_id)
    assert (found.status, found.created_ms) == (Status.OPEN, NOW + 1)


async def test_undo_loses_to_an_offer_made_after_its_check(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, monkeypatch: pytest.MonkeyPatch
) -> None:
    suggestion_id = await seed.suggestion()
    accepted = _done(await store.accept(engine, suggestion_id, 0, NOW))
    move = store._move

    async def offered_meanwhile(conn: AsyncConnection, *args: Any, **values: Any) -> Any:
        await conn.execute(
            sa.insert(schema.suggestions).values(
                kind="test",
                dedupe_key="k1",
                title="Again",
                why="Because.",
                proposal={},
                evidence={},
                status="open",
                created_ms=NOW,
            )
        )
        return await move(conn, *args, **values)

    monkeypatch.setattr(store, "_move", offered_meanwhile)
    decided = await store.undo(engine, suggestion_id, accepted.revision, NOW + 1)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    assert fake.undone == 0
    assert await written(engine)
    found = await _found(engine, suggestion_id)
    assert (found.status, found.decided_ms) == (Status.ACCEPTED, NOW)


async def test_a_failed_apply_after_another_tab_decided_is_wrong_state(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, monkeypatch: pytest.MonkeyPatch
) -> None:
    suggestion_id = await seed.suggestion()
    fake.fail_apply = NotApplicable("No.")
    move = store._move

    async def dismissed_meanwhile(
        conn: AsyncConnection, row_id: int, expected: Status, revision: int, **values: Any
    ) -> Any:
        if values.get("status") is Status.EXPIRED:
            await store.dismiss(conn, row_id, revision, NOW)
        return await move(conn, row_id, expected, revision, **values)

    monkeypatch.setattr(store, "_move", dismissed_meanwhile)
    decided = await store.accept(engine, suggestion_id, 0, NOW + 1)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_ACCEPT)
    assert not await written(engine)
    assert await _status(engine, "k1") == [(Status.DISMISSED, NOW)]


async def test_a_failed_apply_leaves_alone_a_suggestion_decided_and_undone_meanwhile(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Between the refused acceptance and its expiry, another tab dismisses the suggestion and
    # undoes that, so it is open again: only its revision tells the expiry it is not the row the
    # acceptance read.
    suggestion_id = await seed.suggestion()
    fake.fail_apply = NotApplicable("No.")
    move = store._move

    async def dismissed_and_undone_meanwhile(
        conn: AsyncConnection, row_id: int, expected: Status, revision: int, **values: Any
    ) -> Any:
        if values.get("status") is Status.EXPIRED:
            dismissed = await move(
                conn, row_id, Status.OPEN, revision, status=Status.DISMISSED, decided_ms=NOW
            )
            assert dismissed is not None
            await move(
                conn,
                row_id,
                Status.DISMISSED,
                dismissed.revision,
                status=Status.OPEN,
                decided_ms=None,
            )
        return await move(conn, row_id, expected, revision, **values)

    monkeypatch.setattr(store, "_move", dismissed_and_undone_meanwhile)
    decided = await store.accept(engine, suggestion_id, 0, NOW + 1)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_ACCEPT)
    assert not await written(engine)
    found = await _found(engine, suggestion_id)
    assert (found.status, found.decided_ms, found.revision) == (Status.OPEN, None, 2)


@pytest.mark.parametrize("step", [0, 1])
async def test_an_undo_of_an_acceptance_that_was_undone_and_accepted_again_is_refused(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, step: int
) -> None:
    # Two tabs: the second undoes the first acceptance and accepts again, and the first, still
    # showing the first acceptance, then presses its Undo. With `step` 0 everything happens in the
    # same millisecond, so that nothing about the time can tell the two acceptances apart.
    suggestion_id = await seed.suggestion()
    first = _done(await store.accept(engine, suggestion_id, 0, NOW))
    reopened = _done(await store.undo(engine, suggestion_id, first.revision, NOW + step))
    second = _done(await store.accept(engine, suggestion_id, reopened.revision, NOW + 2 * step))
    decided = await store.undo(engine, suggestion_id, first.revision, NOW + 3 * step)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    assert fake.undone == 1
    assert await written(engine)
    found = await _found(engine, suggestion_id)
    assert found == second
    assert (found.status, found.decided_ms) == (Status.ACCEPTED, NOW + 2 * step)
    assert found.applied == {"key": "test.applied", "at": NOW + 2 * step}


async def test_an_undo_of_a_dismissal_that_was_undone_and_dismissed_again_is_refused(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    suggestion_id = await seed.suggestion()
    first = _done(await _dismiss(engine, suggestion_id, 0, NOW))
    reopened = _done(await store.undo(engine, suggestion_id, first.revision, NOW))
    _done(await _dismiss(engine, suggestion_id, reopened.revision, NOW))
    decided = await store.undo(engine, suggestion_id, first.revision, NOW)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    assert await _status(engine, "k1") == [(Status.DISMISSED, NOW)]


async def test_an_undo_that_wins_the_race_after_reading_a_stale_row_still_loses(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The read says the revision matches, but another request decided meanwhile: the write's own
    # match on the revision refuses it, before the applier is asked to undo anything.
    suggestion_id = await seed.suggestion()
    first = _done(await store.accept(engine, suggestion_id, 0, NOW))
    reopened = _done(await store.undo(engine, suggestion_id, first.revision, NOW))
    _done(await store.accept(engine, suggestion_id, reopened.revision, NOW))
    _read_as(monkeypatch, first)
    decided = await store.undo(engine, suggestion_id, first.revision, NOW)
    assert decided == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    assert fake.undone == 1
    assert await written(engine)


# --- assistants' proposals ---------------------------------------------------------------------

MCP_KIND = "mcp_test"


async def _grant(engine: AsyncEngine, name: str = "Agent", expires_ms: int = NOW + 30 * DAY) -> int:
    async with engine.begin() as conn:
        grant, _ = await create_token_grant(
            conn,
            name=name,
            scopes=frozenset({Scope.READ, Scope.ACT}),
            privacy="standard",
            audience="lan",
            expires_ms=expires_ms,
            now_ms=NOW,
        )
    return grant.id


async def _frozen(
    engine: AsyncEngine, grant_id: int, key: str, now_ms: int = NOW
) -> store.Submission:
    async with engine.begin() as conn:
        return await store.offer_frozen(
            conn, MCP_KIND, _proposed(key), grant_id=grant_id, now_ms=now_ms
        )


async def _submissions(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        found = await conn.scalar(
            sa.select(sa.func.count()).select_from(schema.proposal_submissions)
        )
    return int(found or 0)


async def test_offer_frozen_keeps_the_grant_and_counts_the_submission(engine: AsyncEngine) -> None:
    grant_id = await _grant(engine)
    kept = await _frozen(engine, grant_id, "a")
    assert kept.outcome is store.Submitted.TAKEN and kept.suggestion_id is not None
    found = await _found(engine, kept.suggestion_id)
    assert (found.kind, found.grant_id, found.status, found.revision) == (
        MCP_KIND,
        grant_id,
        Status.OPEN,
        0,
    )
    again = await _frozen(engine, grant_id, "a", NOW + 1)
    assert again == store.Submission(store.Submitted.AGAIN, kept.suggestion_id)
    # Not refreshed: the row is as it was made.
    assert await _found(engine, kept.suggestion_id) == found
    assert await _submissions(engine) == 1


async def test_offer_frozen_refuses_for_an_ended_grant(engine: AsyncEngine) -> None:
    expired = await _grant(engine, expires_ms=NOW)
    assert (await _frozen(engine, expired, "a")).outcome is store.Submitted.ENDED
    assert (await _frozen(engine, 999, "a")).outcome is store.Submitted.ENDED
    assert await _submissions(engine) == 0


async def test_offer_frozen_holds_each_grant_to_ten_open(engine: AsyncEngine) -> None:
    first, second = await _grant(engine), await _grant(engine, "Other")
    for n in range(store.OPEN_PER_GRANT):
        assert (await _frozen(engine, first, f"k{n}")).outcome is store.Submitted.TAKEN
    assert (await _frozen(engine, first, "one more")).outcome is store.Submitted.OPEN_FULL
    assert (await _frozen(engine, second, "theirs")).outcome is store.Submitted.TAKEN


async def test_offer_frozen_holds_every_grant_to_twenty_a_day(engine: AsyncEngine) -> None:
    grants = [await _grant(engine, f"Agent {n}") for n in range(3)]
    for n in range(store.SUBMISSIONS_PER_DAY):
        kept = await _frozen(engine, grants[n % 3], f"k{n}", NOW + n)
        assert kept.outcome is store.Submitted.TAKEN
        # Deciding it frees room among the open, never in the day.
        assert kept.suggestion_id is not None
        await _dismiss(engine, kept.suggestion_id, 0, NOW + n)
    assert (await _frozen(engine, grants[0], "late", NOW + 100)).outcome is (
        store.Submitted.DAY_FULL
    )
    later = await _frozen(engine, grants[0], "late", NOW + DAY + 1)
    assert later.outcome is store.Submitted.TAKEN


async def test_offer_frozen_is_only_for_assistants_kinds(engine: AsyncEngine) -> None:
    grant_id = await _grant(engine)
    async with engine.begin() as conn:
        with pytest.raises(ValueError):
            await store.offer_frozen(conn, "test", _proposed("a"), grant_id=grant_id, now_ms=NOW)
        with pytest.raises(ValueError):
            await store.offer(conn, MCP_KIND, [_proposed("a")], NOW)


async def test_undo_of_an_assistant_s_acceptance_closes_it(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeApplier()
    monkeypatch.setitem(store.APPLIERS, MCP_KIND, fake)
    grant_id = await _grant(engine)
    kept = await _frozen(engine, grant_id, "a")
    assert kept.suggestion_id is not None
    accepted = _done(await store.accept(engine, kept.suggestion_id, 0, NOW))
    undone = _done(await store.undo(engine, kept.suggestion_id, accepted.revision, NOW + 1))
    assert (undone.status, undone.decided_ms, fake.undone) == (Status.UNDONE, NOW + 1, 1)
    assert not await written(engine)
    assert not store.undoable(undone)
    # Neither a second Undo nor an Accept opens it again.
    refused = await store.undo(engine, kept.suggestion_id, undone.revision, NOW + 2)
    assert refused.outcome is Outcome.WRONG_STATE
    assert (await store.accept(engine, kept.suggestion_id, undone.revision, NOW + 2)).outcome is (
        Outcome.WRONG_STATE
    )
    async with engine.connect() as conn:
        listed = await store.listing(conn, NOW + 3)
    assert [s.status for s in listed.recent] == [Status.UNDONE]


async def test_an_assistant_s_dismissal_cannot_be_undone(engine: AsyncEngine) -> None:
    grant_id = await _grant(engine)
    kept = await _frozen(engine, grant_id, "a")
    assert kept.suggestion_id is not None
    dismissed = _done(await _dismiss(engine, kept.suggestion_id, 0, NOW))
    refused = await store.undo(engine, kept.suggestion_id, dismissed.revision, NOW + 1)
    assert (refused.outcome, refused.sentence) == (Outcome.WRONG_STATE, store.NOT_REOPENED)
    assert (await _found(engine, kept.suggestion_id)).status is Status.DISMISSED


async def test_an_undo_whose_revert_fails_keeps_the_acceptance(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeApplier()
    fake.fail_undo = NotApplicable("No.")
    monkeypatch.setitem(store.APPLIERS, MCP_KIND, fake)
    grant_id = await _grant(engine)
    kept = await _frozen(engine, grant_id, "a")
    assert kept.suggestion_id is not None
    accepted = _done(await store.accept(engine, kept.suggestion_id, 0, NOW))
    refused = await store.undo(engine, kept.suggestion_id, accepted.revision, NOW + 1)
    assert refused.outcome is Outcome.NOT_APPLICABLE
    assert (await _found(engine, kept.suggestion_id)).status is Status.ACCEPTED


async def test_tidy_forgets_submissions_only_long_after_the_caps_count_them(
    engine: AsyncEngine,
) -> None:
    grant_id = await _grant(engine)
    await _frozen(engine, grant_id, "a")
    async with engine.begin() as conn:
        await store.tidy(conn, NOW + store.SUBMISSIONS_KEPT_MS)
    assert await _submissions(engine) == 1
    async with engine.begin() as conn:
        await store.tidy(conn, NOW + store.SUBMISSIONS_KEPT_MS + 1)
    assert await _submissions(engine) == 0


async def test_tidy_expires_the_open_proposals_of_a_grant_that_ran_out(
    engine: AsyncEngine,
) -> None:
    running_out = await _grant(engine, expires_ms=NOW + DAY)
    lasting = await _grant(engine, "Lasting")
    gone = await _frozen(engine, running_out, "a")
    kept = await _frozen(engine, lasting, "b")
    assert gone.suggestion_id is not None and kept.suggestion_id is not None
    async with engine.begin() as conn:
        await store.tidy(conn, NOW + DAY)
    found = await _found(engine, gone.suggestion_id)
    assert (found.status, found.decided_ms, found.revision) == (Status.EXPIRED, NOW + DAY, 1)
    assert (await _found(engine, kept.suggestion_id)).status is Status.OPEN


TRIAL = 14 * DAY


async def _alone(
    engine: AsyncEngine, seed: Seed, *, trial: bool = True, key: str = "k1", at: int = NOW
) -> store.Suggestion:
    """A change Panoptes made alone, on trial unless told otherwise."""
    suggestion_id = await seed.suggestion(key=key)
    until = at + TRIAL if trial else None
    return _done(
        await store.accept(engine, suggestion_id, 0, at, by=store.PANOPTES, trial_until_ms=until)
    )


async def _end(engine: AsyncEngine, found: store.Suggestion, how: store.TrialEnd) -> Decided:
    async with engine.begin() as conn:
        return await store.end_trial(conn, found, how, NOW + DAY)


async def test_an_acceptance_is_the_owners_unless_it_says_otherwise(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = _done(await store.accept(engine, await seed.suggestion(), 0, NOW))
    assert (found.decided_by, found.trial_until_ms, found.alone, found.on_trial) == (
        "owner",
        None,
        False,
        False,
    )
    assert fake.given is not None and fake.given.decided_by == "owner"


async def test_panoptes_accepts_alone_and_the_applier_is_told_of_the_trial(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed)
    assert (found.status, found.decided_by, found.decided_ms) == (
        Status.ACCEPTED,
        "panoptes",
        NOW,
    )
    assert (found.trial_until_ms, found.trial_ended_ms, found.trial_end) == (
        NOW + TRIAL,
        None,
        None,
    )
    assert found.alone and found.on_trial
    assert fake.given is not None
    assert (fake.given.decided_by, fake.given.trial_until_ms) == ("panoptes", NOW + TRIAL)
    assert await written(engine)


async def test_a_change_made_alone_need_not_be_a_trial(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed, trial=False)
    assert found.alone and not found.on_trial
    assert fake.given is not None and fake.given.trial_until_ms is None


async def test_the_owner_keeps_a_trial_for_good(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed)
    kept = _done(await store.keep(engine, found.id, found.revision, NOW + DAY))
    assert (kept.status, kept.decided_by, kept.decided_ms) == (Status.ACCEPTED, "panoptes", NOW)
    assert (kept.trial_ended_ms, kept.trial_end) == (NOW + DAY, "kept")
    assert not kept.on_trial and kept.revision == found.revision + 1
    assert fake.kept == 1 and await written(engine)


async def test_only_a_trial_still_going_can_be_kept_and_only_as_it_was_seen(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    assert (await store.keep(engine, 999, 0, NOW)).outcome is Outcome.NO_SUCH
    plain = await _alone(engine, seed, trial=False, key="plain")
    refused = Decided(Outcome.WRONG_STATE, store.NOT_ON_TRIAL)
    assert await store.keep(engine, plain.id, plain.revision, NOW) == refused
    found = await _alone(engine, seed)
    assert await store.keep(engine, found.id, found.revision - 1, NOW) == refused
    kept = _done(await store.keep(engine, found.id, found.revision, NOW))
    assert await store.keep(engine, found.id, kept.revision, NOW) == refused
    assert fake.kept == 1


async def test_undoing_a_change_made_alone_is_a_no_and_never_a_card_again(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed)
    undone = _done(await store.undo(engine, found.id, found.revision, NOW + DAY))
    assert (undone.status, undone.decided_ms, undone.decided_by) == (
        Status.DISMISSED,
        NOW + DAY,
        "panoptes",
    )
    assert (undone.trial_ended_ms, undone.trial_end) == (NOW + DAY, "undone")
    assert fake.undone == 1 and not await written(engine)
    assert not store.undoable(undone)
    again = await store.undo(engine, found.id, undone.revision, NOW + DAY)
    assert again == Decided(Outcome.WRONG_STATE, store.WRONG_STATE_UNDO)
    # Remembered as a dismissal is: the same change is not offered again.
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed("k1")], NOW + 2 * DAY) == 0
        assert await store.offer(conn, "test", [_proposed("k1")], NOW + 92 * DAY) == 1


async def test_undoing_a_change_made_alone_that_was_no_trial_marks_no_trial(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed, trial=False)
    undone = _done(await store.undo(engine, found.id, found.revision, NOW + DAY))
    assert (undone.status, undone.trial_ended_ms, undone.trial_end) == (
        Status.DISMISSED,
        None,
        None,
    )


async def test_undoing_a_kept_trial_takes_it_back_and_leaves_how_the_trial_ended(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed)
    kept = _done(await store.keep(engine, found.id, found.revision, NOW + DAY))
    undone = _done(await store.undo(engine, found.id, kept.revision, NOW + 2 * DAY))
    assert (undone.status, undone.trial_end, undone.trial_ended_ms) == (
        Status.DISMISSED,
        "kept",
        NOW + DAY,
    )
    assert fake.undone == 1


async def test_the_owners_own_acceptance_is_still_opened_again_by_undo(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = _done(await store.accept(engine, await seed.suggestion(), 0, NOW))
    undone = _done(await store.undo(engine, found.id, found.revision, NOW + DAY))
    assert (undone.status, undone.decided_by) == (Status.OPEN, None)


async def test_a_trial_that_reaches_its_term_clean_is_kept(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed)
    ended = _done(await _end(engine, found, store.TrialEnd.CLEAN))
    assert (ended.status, ended.trial_end, ended.trial_ended_ms) == (
        Status.ACCEPTED,
        "clean",
        NOW + DAY,
    )
    assert fake.kept == 1 and fake.undone == 0 and await written(engine)


async def test_a_trial_that_got_worse_is_taken_back_and_remembered_as_a_no(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed)
    ended = _done(await _end(engine, found, store.TrialEnd.WORSE))
    assert (ended.status, ended.decided_ms, ended.trial_end) == (
        Status.DISMISSED,
        NOW + DAY,
        "worse",
    )
    assert fake.undone == 1 and not await written(engine)
    async with engine.begin() as conn:
        assert await store.offer(conn, "test", [_proposed("k1")], NOW + 2 * DAY) == 0


@pytest.mark.parametrize(
    "how", [store.TrialEnd.CLEAN, store.TrialEnd.WORSE, store.TrialEnd.KEPT, store.TrialEnd.CHANGED]
)
async def test_a_trial_the_owner_changed_by_hand_ends_with_their_change_left_alone(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier, how: store.TrialEnd
) -> None:
    found = await _alone(engine, seed)
    fake.still_standing = False
    decided = await _end(engine, found, how)
    ended = _done(decided)
    assert decided.sentence == store.TRIAL_CHANGED
    assert (ended.status, ended.trial_end, ended.trial_ended_ms) == (
        Status.ACCEPTED,
        "changed",
        NOW + DAY,
    )
    assert fake.kept == 0 and fake.undone == 0


async def test_a_trial_ends_once_and_only_as_it_was_read(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    found = await _alone(engine, seed)
    _done(await _end(engine, found, store.TrialEnd.CLEAN))
    refused = Decided(Outcome.WRONG_STATE, store.NOT_ON_TRIAL)
    assert await _end(engine, found, store.TrialEnd.WORSE) == refused
    assert await _end(engine, await _found(engine, found.id), store.TrialEnd.WORSE) == refused
    assert fake.undone == 0


async def test_an_applier_that_knows_no_trial_ends_none(
    engine: AsyncEngine, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Plain:
        async def apply(self, conn: AsyncConnection, s: store.Suggestion, now_ms: int) -> Any:
            return {}

        async def undo(
            self, conn: AsyncConnection, s: store.Suggestion, applied: Any, now_ms: int
        ) -> None:
            return None

    monkeypatch.setitem(store.APPLIERS, "test", Plain())
    found = await _alone(engine, seed)
    refused = Decided(Outcome.WRONG_STATE, store.NOT_ON_TRIAL)
    assert await _end(engine, found, store.TrialEnd.CLEAN) == refused


async def test_the_trials_still_going_are_read_oldest_first(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    newer = await _alone(engine, seed, key="newer", at=NOW)
    older = await _alone(engine, seed, key="older", at=NOW - DAY)
    ended = await _alone(engine, seed, key="ended", at=NOW - 2 * DAY)
    _done(await _end(engine, ended, store.TrialEnd.CLEAN))
    await _alone(engine, seed, trial=False, key="plain")
    async with engine.connect() as conn:
        assert [t.id for t in await store.trials(conn)] == [older.id, newer.id]


async def test_what_panoptes_did_alone_is_listed_apart_from_what_the_owner_decided(
    engine: AsyncEngine, seed: Seed, fake: FakeApplier
) -> None:
    owners = _done(await store.accept(engine, await seed.suggestion(key="mine"), 0, NOW))
    applied = await _alone(engine, seed, trial=False, key="applied", at=NOW - DAY)
    old = await _alone(engine, seed, trial=False, key="old", at=NOW - 8 * DAY)
    going = await _alone(engine, seed, key="going", at=NOW - 12 * DAY)
    taken_back = await _alone(engine, seed, key="back", at=NOW - 3 * DAY)
    undone = _done(await store.undo(engine, taken_back.id, taken_back.revision, NOW - 2 * DAY))
    still_open = await seed.suggestion(key="open")
    async with engine.connect() as conn:
        found = await store.listing(conn, NOW)
    assert [s.id for s in found.open] == [still_open]
    assert found.open_total == 1
    assert [s.id for s in found.recent] == [owners.id]
    # The newest decision first; a trial still going stays listed whatever its age, and what
    # was done more than a week ago and is no trial has left the list.
    assert [s.id for s in found.alone] == [applied.id, undone.id, going.id]
    assert old.id not in [s.id for s in found.alone]
