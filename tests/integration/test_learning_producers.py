"""The nightly run of the suggestion producers."""

import asyncio
import logging
from collections.abc import Sequence

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.learning import registry
from panoptes.learning.calibration import CALIBRATION
from panoptes.learning.decisions import Decisions
from panoptes.learning.dependencies import DEPENDENCIES
from panoptes.learning.forgetting import FORGETTING
from panoptes.learning.ignorable import IGNORABLE
from panoptes.learning.producers import (
    NOTES,
    PRODUCER_SECONDS,
    Produced,
    Producer,
    read_notes,
    run_producers,
)
from panoptes.learning.reflection import Reflection
from panoptes.learning.rhythms import RHYTHMS
from panoptes.learning.routines import ROUTINES
from panoptes.learning.stale_facts import StaleFacts
from panoptes.learning.upgrades import Upgrades
from panoptes.learning.watching import WATCHING
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import DAY_MS, OPEN_LIFE_MS, Proposed, Status
from seed import Seed

SKIPPED = "Rhythms need four weeks of history; Keep runs is set to 7 days."


class Fake:
    def __init__(
        self,
        name: str,
        proposed: Sequence[Proposed] = (),
        *,
        skipped: str | None = None,
        raises: Exception | None = None,
        timeout_s: float = 5.0,
        retires: bool = True,
    ) -> None:
        self.name = name
        self.kind = name
        self.timeout_s = timeout_s
        self.retires = retires
        self._proposed = list(proposed)
        self._skipped = skipped
        self._raises = raises
        self.calls = 0

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        self.calls += 1
        if self._raises is not None:
            raise self._raises
        return Produced(list(self._proposed), self._skipped)


def proposed(key: str) -> Proposed:
    return Proposed(dedupe_key=key, title=key, why="Because.", proposal={}, evidence={})


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock())


async def statuses(engine: AsyncEngine, kind: str) -> dict[str, Status]:
    s = schema.suggestions.c
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(s.dedupe_key, s.status).where(s.kind == kind))
        return {row.dedupe_key: Status(row.status) for row in rows}


async def notes(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        return await read_notes(conn)


async def test_offers_what_a_producer_proposes(engine: AsyncEngine, clock: Clock) -> None:
    producer = Fake("a", [proposed("k1")])
    await run_producers(engine, clock(), [producer])
    assert await statuses(engine, "a") == {"k1": Status.OPEN}


async def test_retires_what_a_producer_no_longer_proposes(
    engine: AsyncEngine, clock: Clock, seed: Seed
) -> None:
    await seed.suggestion("a", "old")
    await seed.suggestion("a", "kept")
    await run_producers(engine, clock(), [Fake("a", [proposed("kept")])])
    assert await statuses(engine, "a") == {"old": Status.EXPIRED, "kept": Status.OPEN}


async def test_a_producer_that_proposes_nothing_expires_its_kind(
    engine: AsyncEngine, clock: Clock, seed: Seed
) -> None:
    await seed.suggestion("a", "old")
    await seed.suggestion("b", "other")
    await run_producers(engine, clock(), [Fake("a")])
    assert await statuses(engine, "a") == {"old": Status.EXPIRED}
    assert await statuses(engine, "b") == {"other": Status.OPEN}


async def test_a_producer_that_does_not_retire_leaves_its_open_suggestions(
    engine: AsyncEngine, clock: Clock, seed: Seed
) -> None:
    await seed.suggestion("a", "old")
    await run_producers(engine, clock(), [Fake("a", retires=False)])
    assert await statuses(engine, "a") == {"old": Status.OPEN}


async def test_a_producer_that_does_not_retire_still_offers(
    engine: AsyncEngine, clock: Clock, seed: Seed
) -> None:
    await seed.suggestion("a", "old")
    await run_producers(engine, clock(), [Fake("a", [proposed("new")], retires=False)])
    assert await statuses(engine, "a") == {"old": Status.OPEN, "new": Status.OPEN}


async def test_a_failing_producer_does_not_stop_the_others(
    engine: AsyncEngine, clock: Clock, seed: Seed, caplog: pytest.LogCaptureFixture
) -> None:
    await seed.suggestion("a", "existing")
    failing = Fake("a", raises=RuntimeError("secret-ish text"))
    working = Fake("b", [proposed("k1")])
    with caplog.at_level(logging.DEBUG):
        await run_producers(engine, clock(), [failing, working])
    assert await statuses(engine, "b") == {"k1": Status.OPEN}
    assert await statuses(engine, "a") == {"existing": Status.OPEN}
    assert "RuntimeError" in caplog.text
    assert "secret-ish text" not in caplog.text


async def test_a_skipped_producer_leaves_its_kind_alone_and_says_why(
    engine: AsyncEngine, clock: Clock, seed: Seed
) -> None:
    await seed.suggestion("a", "existing")
    skipped = Fake("a", [proposed("new")], skipped=SKIPPED)
    await run_producers(engine, clock(), [skipped, Fake("b")])
    assert await statuses(engine, "a") == {"existing": Status.OPEN}
    assert await notes(engine) == [SKIPPED]


async def test_notes_are_cleared_when_nothing_is_skipped(engine: AsyncEngine, clock: Clock) -> None:
    await run_producers(engine, clock(), [Fake("a", skipped=SKIPPED)])
    assert await notes(engine) == [SKIPPED]
    await run_producers(engine, clock(), [Fake("a")])
    assert await notes(engine) == []


async def test_notes_follow_the_order_of_the_producers(engine: AsyncEngine, clock: Clock) -> None:
    await run_producers(
        engine, clock(), [Fake("z", skipped="Second."), Fake("a", skipped="First.")]
    )
    assert await notes(engine) == ["Second.", "First."]


@pytest.mark.parametrize("junk", ["not an object", ["a"], None, {"a": 7}])
async def test_a_malformed_notes_row_is_ignored(engine: AsyncEngine, junk: object) -> None:
    async with engine.begin() as conn:
        await set_setting(conn, NOTES, junk)
    assert await notes(engine) == []


async def test_tidy_runs_first(engine: AsyncEngine, clock: Clock, seed: Seed) -> None:
    # Stale enough for tidy to lapse it. The producer proposes the same key that night, which is
    # left alone because the lapse is remembered, so a stale suggestion does not come back.
    stale = await seed.suggestion("a", "k1", created_ms=clock() - OPEN_LIFE_MS - DAY_MS)
    await run_producers(engine, clock(), [Fake("a", [proposed("k1")])])
    s = schema.suggestions.c
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(s.id, s.status).order_by(s.id))).all()
    assert [(row.id, Status(row.status)) for row in rows] == [(stale, Status.LAPSED)]


async def test_between_runs_after_each_producer(engine: AsyncEngine, clock: Clock) -> None:
    order: list[str] = []

    class Noting(Fake):
        async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
            order.append(f"call {self.name}")
            return await super().__call__(engine, now_ms)

    async def between() -> None:
        order.append("between")

    producers: list[Producer] = [Noting("a"), Noting("b")]
    await run_producers(engine, clock(), producers, between=between)
    assert order == ["between", "call a", "between", "call b", "between"]


async def test_no_producers_changes_nothing(engine: AsyncEngine, clock: Clock) -> None:
    await run_producers(engine, clock())
    assert await notes(engine) == []


class Hanging(Fake):
    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def test_a_hanging_producer_is_stopped_and_the_others_go_on(
    engine: AsyncEngine, clock: Clock, seed: Seed, caplog: pytest.LogCaptureFixture
) -> None:
    await seed.suggestion("a", "existing")
    producers: list[Producer] = [Hanging("a", timeout_s=0.05), Fake("b", [proposed("k1")])]
    with caplog.at_level(logging.DEBUG):
        await run_producers(engine, clock(), producers)
    assert await statuses(engine, "a") == {"existing": Status.OPEN}
    assert await statuses(engine, "b") == {"k1": Status.OPEN}
    assert "the a suggestions" in caplog.text
    assert "TimeoutError" in caplog.text


async def test_each_producer_has_its_own_time_limit(engine: AsyncEngine, clock: Clock) -> None:
    class Slow(Fake):
        async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
            await asyncio.sleep(0.2)
            return await super().__call__(engine, now_ms)

    # A limit far above another producer's: the slow one is not cut off at the short one's.
    producers: list[Producer] = [
        Fake("a", timeout_s=0.05),
        Slow("b", [proposed("k1")], timeout_s=5.0),
    ]
    await run_producers(engine, clock(), producers)
    assert await statuses(engine, "b") == {"k1": Status.OPEN}


@pytest.mark.parametrize("producer", [FORGETTING, CALIBRATION, RHYTHMS, ROUTINES])
def test_the_statistical_producers_keep_five_minutes_and_retire(producer: Producer) -> None:
    assert producer.timeout_s == PRODUCER_SECONDS == 300.0
    assert producer.retires is True


def test_the_registry_lists_the_producers(box: SecretBox) -> None:
    *statistical, stale, learned, relearned, reflected = registry.producers(box)
    assert tuple(statistical) == (
        FORGETTING,
        CALIBRATION,
        RHYTHMS,
        ROUTINES,
        DEPENDENCIES,
        IGNORABLE,
        WATCHING,
    )
    assert isinstance(stale, StaleFacts)
    assert stale.box is box
    assert isinstance(learned, Decisions)
    assert learned.box is box
    assert isinstance(relearned, Upgrades)
    assert relearned.box is box
    assert isinstance(reflected, Reflection)
    assert reflected.box is box


async def test_between_marks_progress_as_learning_starts(engine: AsyncEngine, clock: Clock) -> None:
    marks: list[None] = []

    async def between() -> None:
        marks.append(None)

    await run_producers(engine, clock(), [], between=between)
    assert len(marks) == 1
