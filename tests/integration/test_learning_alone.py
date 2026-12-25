"""What Panoptes changes by itself each night, and the trials it keeps an account of."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.learning import alone
from panoptes.learning.alone import APPLY, ASK, MAX_ALONE, TRIAL, TRIAL_MS, manner
from panoptes.learning.producers import Produced, run_producers
from panoptes.store import suggestions as store
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import APPLIERS, Proposed, Status
from seed import DAY, MIN, H, Seed
from suggestions_fake import FakeApplier

RAN = ("stale_rule", "stale_fact", "routine", "calibration", "quiet_hours")
DIGEST = {"pin": "digest"}


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeApplier]:
    """Every kind that may be applied alone, with an applier that only counts."""
    made = {kind: FakeApplier() for kind in (*RAN, "fact")}
    for kind, fake in made.items():
        monkeypatch.setitem(APPLIERS, kind, fake)
    return made


@pytest.fixture
async def begun(engine: AsyncEngine, now: int) -> None:
    """A hub whose first night, which only announces, was long ago."""
    async with engine.begin() as conn:
        await set_setting(conn, alone.SINCE, now - 30 * DAY)


@pytest.fixture
async def app(seed: Seed) -> tuple[int, int]:
    source = await seed.source("nas")
    return source, await seed.stream(source, "app")


async def found(engine: AsyncEngine, suggestion_id: int) -> store.Suggestion:
    async with engine.connect() as conn:
        got = await store.get(conn, suggestion_id)
    assert got is not None
    return got


async def night(engine: AsyncEngine, now_ms: int, ran: Any = RAN) -> alone.Night:
    return await alone.night(engine, now_ms, ran)


async def event(seed: Seed, issue_id: int, kind: str, at_ms: int) -> None:
    await seed.insert(schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=kind, detail={})


@pytest.mark.parametrize(
    ("kind", "proposal", "expected"),
    [
        ("stale_rule", {}, APPLY),
        ("stale_fact", {}, APPLY),
        ("routine", {}, APPLY),
        ("calibration", {"pin": "alert"}, APPLY),
        ("calibration", {"pin": "digest"}, TRIAL),
        ("quiet_hours", {}, TRIAL),
        # Anything that could hide a problem for good, or that a model wrote, asks.
        ("calibration", {"pin": "ignore"}, ASK),
        ("calibration", {}, ASK),
        ("fact", {}, ASK),
        ("upgrade", {}, ASK),
        ("reflection", {"pin": "alert"}, ASK),
        ("mcp_fact", {}, ASK),
        ("mcp_quiet_hours", {}, ASK),
        ("mcp_ignore_rule", {}, ASK),
        ("mcp_watch", {}, ASK),
        ("a_kind_of_a_later_version", {}, ASK),
    ],
)
def test_the_manner_of_a_change_is_fixed_by_its_kind(
    kind: str, proposal: dict[str, Any], expected: str
) -> None:
    assert manner(kind, proposal) == expected


async def test_a_hub_acts_alone_unless_told_not_to_and_has_not_begun(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        assert await alone.state(conn) == alone.State(on=True, since_ms=None, noticed=False)


async def test_the_switch_and_the_notice_are_kept(engine: AsyncEngine, now: int) -> None:
    async with engine.begin() as conn:
        await alone.set_on(conn, False)
        await alone.set_noticed(conn)
        await set_setting(conn, alone.SINCE, now)
    async with engine.connect() as conn:
        assert await alone.state(conn) == alone.State(on=False, since_ms=now, noticed=True)


@pytest.mark.parametrize("held", ["yes", 1, None, {"on": True}])
async def test_a_switch_that_is_not_one_reads_as_on(engine: AsyncEngine, held: object) -> None:
    async with engine.begin() as conn:
        await set_setting(conn, alone.ON, held)
        await set_setting(conn, alone.SINCE, "soon")
        await set_setting(conn, alone.NOTICED, "yes")
    async with engine.connect() as conn:
        assert await alone.state(conn) == alone.State(on=True, since_ms=None, noticed=False)


async def test_the_first_night_only_marks_that_it_has_begun(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier]
) -> None:
    suggestion_id = await seed.suggestion("stale_rule")
    first = await night(engine, now)
    assert (first.announced, first.applied, first.trials) == (True, 0, 0)
    assert (await found(engine, suggestion_id)).status is Status.OPEN
    async with engine.connect() as conn:
        assert (await alone.state(conn)).since_ms == now
    second = await night(engine, now + DAY)
    assert (second.announced, second.applied) == (False, 1)
    assert (await found(engine, suggestion_id)).status is Status.ACCEPTED
    async with engine.connect() as conn:
        assert (await alone.state(conn)).since_ms == now


@pytest.mark.usefixtures("begun")
async def test_a_louder_or_neutral_change_is_applied_and_marked_as_panoptess(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier]
) -> None:
    ids = [
        await seed.suggestion("stale_rule"),
        await seed.suggestion("stale_fact"),
        await seed.suggestion("routine"),
        await seed.suggestion("calibration", proposal={"pin": "alert"}),
    ]
    done = await night(engine, now)
    assert (done.applied, done.trials) == (4, 0)
    for suggestion_id in ids:
        got = await found(engine, suggestion_id)
        assert (got.status, got.decided_by, got.decided_ms, got.trial_until_ms) == (
            Status.ACCEPTED,
            "panoptes",
            now,
            None,
        )
    assert [fakes[kind].applied for kind in RAN] == [1, 1, 1, 1, 0]


@pytest.mark.usefixtures("begun")
async def test_a_bounded_quiet_change_is_applied_on_trial_for_two_weeks(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    _, stream = app
    other = await seed.stream(app[0], "db")
    pin = await seed.suggestion("calibration", proposal=DIGEST, stream_id=stream)
    hours = await seed.suggestion("quiet_hours", stream_id=other)
    done = await night(engine, now)
    assert (done.applied, done.trials) == (0, 2)
    for suggestion_id in (pin, hours):
        got = await found(engine, suggestion_id)
        assert (got.decided_by, got.trial_until_ms, got.on_trial) == (
            "panoptes",
            now + TRIAL_MS,
            True,
        )
    assert TRIAL_MS == 14 * DAY
    given = fakes["calibration"].given
    assert given is not None and given.trial_until_ms == now + TRIAL_MS


@pytest.mark.usefixtures("begun")
async def test_what_asks_is_left_for_the_owner(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier]
) -> None:
    fact = await seed.suggestion("fact")
    ignore = await seed.suggestion("calibration", proposal={"pin": "ignore"})
    done = await night(engine, now, (*RAN, "fact"))
    assert (done.applied, done.trials) == (0, 0)
    assert (await found(engine, fact)).status is Status.OPEN
    assert (await found(engine, ignore)).status is Status.OPEN
    assert fakes["fact"].applied == 0


@pytest.mark.usefixtures("begun")
async def test_only_what_the_night_itself_offered_or_affirmed_is_applied(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier]
) -> None:
    skipped = await seed.suggestion("stale_rule")
    ran = await seed.suggestion("stale_fact")
    await night(engine, now, ["stale_fact"])
    assert (await found(engine, skipped)).status is Status.OPEN
    assert (await found(engine, ran)).status is Status.ACCEPTED


@pytest.mark.usefixtures("begun")
async def test_at_most_five_changes_a_night_the_louder_first_and_the_rest_wait(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    trial = await seed.suggestion("calibration", proposal=DIGEST, stream_id=app[1])
    rules = [await seed.suggestion("stale_rule", f"rule:{n}") for n in range(MAX_ALONE)]
    first = await night(engine, now)
    assert MAX_ALONE == 5
    assert (first.applied, first.trials) == (5, 0)
    assert [(await found(engine, r)).status for r in rules] == [Status.ACCEPTED] * 5
    assert (await found(engine, trial)).status is Status.OPEN
    second = await night(engine, now + DAY)
    assert (second.applied, second.trials) == (0, 1)


@pytest.mark.usefixtures("begun")
async def test_one_trial_at_a_time_for_a_stream(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    _, stream = app
    pin = await seed.suggestion("calibration", proposal=DIGEST, stream_id=stream)
    hours = await seed.suggestion("quiet_hours", stream_id=stream)
    first = await night(engine, now)
    assert first.trials == 1
    assert (await found(engine, pin)).on_trial
    assert (await found(engine, hours)).status is Status.OPEN
    # While the first goes on, the second waits night after night.
    assert (await night(engine, now + DAY)).trials == 0
    assert (await found(engine, hours)).status is Status.OPEN


@pytest.mark.usefixtures("begun")
async def test_a_change_that_no_longer_applies_is_let_go_and_takes_no_room(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier]
) -> None:
    fakes["stale_rule"].fail_apply = store.NotApplicable("It has matched since.")
    stale = await seed.suggestion("stale_rule")
    fact = await seed.suggestion("stale_fact")
    done = await night(engine, now)
    assert done.applied == 1
    assert (await found(engine, stale)).status is Status.EXPIRED
    assert (await found(engine, fact)).status is Status.ACCEPTED


@pytest.mark.usefixtures("begun")
async def test_one_change_that_fails_does_not_cost_the_others_their_night(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier]
) -> None:
    fakes["stale_rule"].fail_apply = RuntimeError("boom")
    broken = await seed.suggestion("stale_rule")
    fact = await seed.suggestion("stale_fact")
    done = await night(engine, now)
    assert done.applied == 1
    assert (await found(engine, broken)).status is Status.OPEN
    assert (await found(engine, fact)).status is Status.ACCEPTED


@pytest.mark.usefixtures("begun")
async def test_switched_off_nothing_is_applied(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier]
) -> None:
    async with engine.begin() as conn:
        await alone.set_on(conn, False)
    suggestion_id = await seed.suggestion("stale_rule")
    done = await night(engine, now)
    assert (done.applied, done.trials, done.announced) == (0, 0, False)
    assert (await found(engine, suggestion_id)).status is Status.OPEN


async def test_switched_off_before_it_began_it_is_never_announced(
    engine: AsyncEngine, now: int
) -> None:
    async with engine.begin() as conn:
        await alone.set_on(conn, False)
    assert not (await night(engine, now)).announced
    async with engine.connect() as conn:
        assert (await alone.state(conn)).since_ms is None


async def trial(engine: AsyncEngine, seed: Seed, stream: int, at: int) -> int:
    suggestion_id = await seed.suggestion(
        "calibration", f"stream:{stream}", proposal=DIGEST, stream_id=stream
    )
    decided = await store.accept(
        engine, suggestion_id, 0, at, by=store.PANOPTES, trial_until_ms=at + TRIAL_MS
    )
    assert decided.outcome is store.Outcome.DONE
    return suggestion_id


@pytest.mark.usefixtures("begun")
async def test_a_trial_with_nothing_against_it_goes_on_and_is_kept_at_its_term(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    source, stream = app
    suggestion_id = await trial(engine, seed, stream, now)
    quiet = await seed.issue(source, stream, "held in the digest")
    await event(seed, quiet, "created", now + H)
    assert (await night(engine, now + 13 * DAY)).ended == {}
    assert (await found(engine, suggestion_id)).on_trial
    assert (await night(engine, now + 14 * DAY)).ended == {"clean": 1}
    got = await found(engine, suggestion_id)
    assert (got.status, got.trial_end, got.trial_ended_ms) == (
        Status.ACCEPTED,
        "clean",
        now + 14 * DAY,
    )
    assert fakes["calibration"].kept == 1


@pytest.mark.usefixtures("begun")
async def test_a_trial_ends_as_worse_when_what_it_held_got_worse(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    source, stream = app
    suggestion_id = await trial(engine, seed, stream, now)
    held = await seed.issue(source, stream, "held in the digest")
    await event(seed, held, "escalated", now + H)
    assert (await night(engine, now + DAY)).ended == {"worse": 1}
    got = await found(engine, suggestion_id)
    assert (got.status, got.trial_end, got.decided_ms) == (Status.DISMISSED, "worse", now + DAY)
    assert fakes["calibration"].undone == 1


@pytest.mark.parametrize("kind", ["created", "returned", "escalated"])
@pytest.mark.usefixtures("begun")
async def test_a_trial_ends_as_worse_when_a_hard_rule_fired_on_the_stream(
    engine: AsyncEngine,
    seed: Seed,
    now: int,
    fakes: dict[str, FakeApplier],
    app: tuple[int, int],
    kind: str,
) -> None:
    source, stream = app
    suggestion_id = await trial(engine, seed, stream, now)
    hard = await seed.observation(source, stream, "oom_killed", hard_rule=True)
    await event(seed, hard, kind, now + H)
    assert (await night(engine, now + DAY)).ended == {"worse": 1}
    assert (await found(engine, suggestion_id)).trial_end == "worse"


@pytest.mark.usefixtures("begun")
async def test_what_happened_before_the_trial_or_elsewhere_is_not_held_against_it(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    source, stream = app
    other = await seed.stream(source, "db")
    suggestion_id = await trial(engine, seed, stream, now)
    before = await seed.issue(source, stream, "before")
    await event(seed, before, "escalated", now - MIN)
    elsewhere = await seed.issue(source, other, "elsewhere")
    await event(seed, elsewhere, "escalated", now + H)
    hard_elsewhere = await seed.observation(source, other, "oom_killed", hard_rule=True)
    await event(seed, hard_elsewhere, "created", now + H)
    # A new log issue, or one that came back, is what the trial is there to hold.
    began = await seed.issue(source, stream, "began")
    await event(seed, began, "created", now + H)
    await event(seed, began, "returned", now + 2 * H)
    # An observation that is no hard rule never was bound by the trial.
    exited = await seed.observation(source, stream, "exited")
    await event(seed, exited, "escalated", now + H)
    assert (await night(engine, now + DAY)).ended == {}
    assert (await found(engine, suggestion_id)).on_trial


@pytest.mark.usefixtures("begun")
async def test_a_trial_the_owner_changed_by_hand_ends_as_changed(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    suggestion_id = await trial(engine, seed, app[1], now)
    fakes["calibration"].still_standing = False
    assert (await night(engine, now + DAY)).ended == {"changed": 1}
    got = await found(engine, suggestion_id)
    assert (got.status, got.trial_end) == (Status.ACCEPTED, "changed")
    assert fakes["calibration"].undone == 0 and fakes["calibration"].kept == 0


async def test_trials_are_ended_even_while_the_switch_is_off(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    suggestion_id = await trial(engine, seed, app[1], now)
    async with engine.begin() as conn:
        await alone.set_on(conn, False)
    assert (await night(engine, now + 14 * DAY)).ended == {"clean": 1}
    assert (await found(engine, suggestion_id)).trial_end == "clean"


@pytest.mark.usefixtures("begun")
async def test_a_stream_whose_trial_ended_tonight_gets_no_new_one_the_same_night(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier], app: tuple[int, int]
) -> None:
    source, stream = app
    await trial(engine, seed, stream, now)
    held = await seed.issue(source, stream, "held")
    await event(seed, held, "escalated", now + H)
    hours = await seed.suggestion("quiet_hours", stream_id=stream)
    done = await night(engine, now + DAY)
    assert (done.ended, done.trials) == ({"worse": 1}, 0)
    assert (await found(engine, hours)).status is Status.OPEN
    assert (await night(engine, now + 2 * DAY)).trials == 1


class Fake:
    """A producer of one kind that proposes what it is given."""

    timeout_s = 5.0
    retires = True

    def __init__(self, kind: str, keys: list[str], skipped: str | None = None) -> None:
        self.name = self.kind = kind
        self._keys = keys
        self._skipped = skipped

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        proposed = [
            Proposed(dedupe_key=key, title=key, why="Because.", proposal={}, evidence={})
            for key in self._keys
        ]
        return Produced(proposed, self._skipped)


async def statuses(engine: AsyncEngine) -> dict[str, tuple[str, str | None]]:
    s = schema.suggestions.c
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(s.kind, s.status, s.decided_by))
        return {row.kind: (row.status, row.decided_by) for row in rows}


async def test_the_producers_say_which_kinds_the_night_stored(
    engine: AsyncEngine, now: int
) -> None:
    class Broken(Fake):
        async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
            raise RuntimeError("boom")

    ran = await run_producers(
        engine,
        now,
        [
            Fake("stale_rule", ["a"]),
            Fake("stale_fact", [], skipped="Not tonight."),
            Broken("routine", []),
            Fake("quiet_hours", []),
        ],
    )
    assert ran == frozenset({"stale_rule", "quiet_hours"})


@pytest.mark.usefixtures("begun")
async def test_a_whole_night_offers_and_then_applies_what_its_producers_stored(
    engine: AsyncEngine, seed: Seed, now: int, fakes: dict[str, FakeApplier]
) -> None:
    left = await seed.suggestion("stale_fact", "from another night")
    await alone.run_night(
        engine,
        now,
        [Fake("stale_rule", ["a"]), Fake("stale_fact", [], skipped="Not tonight.")],
    )
    assert await statuses(engine) == {
        "stale_rule": ("accepted", "panoptes"),
        "stale_fact": ("open", None),
    }
    assert (await found(engine, left)).status is Status.OPEN


async def test_each_night_draws_the_weeks_spot_check_if_it_is_not_drawn_yet(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source("nas")
    for n in range(4):
        await seed.issue(
            source,
            None,
            f"chatter {n}",
            severity="ignore",
            verdict={"by": "model", "base": "ignore"},
            triaged_ms=now - H,
        )
    # Whatever the switch for changes says: looking changes nothing.
    async with engine.begin() as conn:
        await alone.set_on(conn, False)
    await alone.run_night(engine, now, [])
    async with engine.connect() as conn:
        first = (await conn.execute(sa.select(schema.spot_checks))).all()
    assert len(first) == 3 and {row.created_ms for row in first} == {now}
    await alone.run_night(engine, now + DAY, [])
    async with engine.connect() as conn:
        again = (await conn.execute(sa.select(schema.spot_checks))).all()
    assert again == first
