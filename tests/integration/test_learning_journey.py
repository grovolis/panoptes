"""The learning inbox through the HTTP app on the test's clock, with a producer and an applier of
a made-up kind: a night's suggestion is listed and counted, accepted and so applied, undone and so
open again, and dismissed, after which the same proposal stays away until the hub's memory of the
dismissal has run out. What the applier recorded for its own undo is never in a body or the log."""

import logging
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.learning.producers import Produced, run_producers
from panoptes.store.suggestions import DISMISS_MEMORY_MS, Proposed
from suggestions_fake import KEY, KIND, FakeApplier, register, written

DAY = 86_400_000
TITLE = "A synthetic change"


class Nightly:
    name = "synthetic"
    kind = KIND
    timeout_s = 5.0
    retires = True

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        return Produced(
            [
                Proposed(
                    dedupe_key="synthetic:one",
                    title=TITLE,
                    why="It happens every night.",
                    proposal={"change": "one"},
                    evidence={"nights": 3},
                    strength=1.0,
                )
            ]
        )


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeApplier:
    return register(monkeypatch)


async def test_a_suggestion_from_one_night_to_a_decision_that_is_remembered(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    fake: FakeApplier,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    assert (await sign_in(client, account)).status_code == 200
    bodies: list[str] = []

    async def read(path: str) -> Any:
        r = await client.get(path)
        assert r.status_code == 200, r.text
        bodies.append(r.text)
        return r.json()

    async def decide(shown: dict[str, Any], verb: str) -> dict[str, Any]:
        r = await client.post(
            f"/api/suggestions/{shown['id']}/{verb}",
            json={"revision": shown["revision"]},
            headers=await csrf_headers(client),
        )
        assert r.status_code == 200, r.text
        bodies.append(r.text)
        body: dict[str, Any] = r.json()
        return body

    async def open_ids() -> list[int]:
        return [s["id"] for s in (await read("/api/suggestions"))["open"]]

    async def waiting() -> int:
        return int((await read("/api/attention"))["suggestions"])

    async def night(later_ms: int) -> None:
        clock.advance(later_ms)
        await run_producers(engine, clock.now_ms, [Nightly()])

    # 1. The night's suggestion is listed and counted.
    await night(0)
    [first] = await open_ids()
    listed = (await read("/api/suggestions"))["open"][0]
    assert (listed["title"], listed["status"]) == (TITLE, "open")
    assert await waiting() == 1

    # 2. Accepting applies it and leaves nothing waiting.
    accepted = await decide(listed, "accept")
    assert accepted["status"] == "accepted"
    assert await written(engine)
    assert await waiting() == 0
    assert await open_ids() == []

    # 3. Undoing takes the change back and the suggestion is open again.
    reopened = await decide(accepted, "undo")
    assert reopened["status"] == "open"
    assert not await written(engine)
    assert await open_ids() == [first]
    assert await waiting() == 1
    assert (fake.applied, fake.undone) == (1, 1)

    # 4. Dismissing it, the same proposal the next night is not offered.
    assert (await decide(reopened, "dismiss"))["status"] == "dismissed"
    assert await waiting() == 0
    await night(DAY)
    assert await open_ids() == []
    assert await waiting() == 0

    # 5. Once the memory of the dismissal has run out, the next night offers it again.
    await night(DISMISS_MEMORY_MS)
    assert (await sign_in(client, account)).status_code == 200
    [again] = await open_ids()
    assert again != first
    assert await waiting() == 1

    # 6. What the applier kept for its undo is the store's, and never shown or logged. The
    # driver's own trace of every statement and parameter is left out: it is not the hub's log.
    hub_log = "\n".join(r.getMessage() for r in caplog.records if r.name != "aiosqlite")
    for text in (*bodies, hub_log):
        assert KEY not in text
        assert '"applied"' not in text
        assert "synthetic:one" not in text
