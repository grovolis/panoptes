"""The model-call steps the model producers share: reserving, sending and settling one request, and
asking one key after another within a night. Against a scripted provider and a migrated database."""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.learning.calls import (
    ModelCalls,
    Skip,
    Stop,
    Wording,
    in_turn,
    open_additions,
    open_removals,
)
from panoptes.model.base import ModelReply, ModelRequest, ProviderError, Usage
from panoptes.model.spend import Gate, triage_gate
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.secrets import put_secret
from seed import Seed

KEY = "synthetic-provider-key-0123456789abcdef"
WORDING = Wording(
    one_unanswerable="One request could not be answered (%s).",
    unreachable="The provider could not be reached (%s).",
    spend_busy="The record of spending was busy.",
    capped="The cap left no room.",
    unreadable="The answer could not be read.",
    out_of_time="Out of time.",
    room_used="No room left.",
    skips_in_a_row="Two skips in a row.",
    one_failed="one synthetic key",
)


class Scripted:
    """A provider that answers each request with the next of its script: a reply, an error to
    raise, or a number of seconds to wait first."""

    def __init__(self, *script: ModelReply | ProviderError | float) -> None:
        self.script = list(script)
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        step = self.script.pop(0)
        if isinstance(step, float):
            await asyncio.sleep(step)
            raise AssertionError("not reached")
        if isinstance(step, ProviderError):
            raise step
        return step

    async def check(self, model: str | None = None) -> bool | None:
        return None

    async def aclose(self) -> None:
        return None


def request(max_tokens: int = 100) -> ModelRequest:
    return ModelRequest(
        model="synthetic-model",
        fixed="Fixed part.",
        data="Data part.",
        schema={"type": "object"},
        max_tokens=max_tokens,
        timeout_s=60.0,
    )


def reply(text: str) -> ModelReply:
    return ModelReply(text=text, usage=Usage(input_tokens=10, output_tokens=5), stop="done")


def parse(text: str) -> list[str]:
    held = json.loads(text)
    if not isinstance(held, list):
        raise ValueError("not a list")
    return [str(item) for item in held]


async def gate(engine: AsyncEngine, box: SecretBox, now: int, **changes: Any) -> Gate:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}} | changes, box=box)
        await put_secret(conn, box, key_name("anthropic"), KEY, 0)
    async with engine.connect() as conn:
        found = await triage_gate(conn, box, now)
    assert found.available
    return found


async def calls(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        return list(await conn.execute(sa.select(schema.model_calls)))


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


def model_calls(engine: AsyncEngine, opened: Gate, provider: Scripted, now: int) -> ModelCalls:
    return ModelCalls(engine, opened, provider, now, job="learning", wording=WORDING)


async def test_an_answer_is_parsed_and_settled(
    engine: AsyncEngine, box: SecretBox, now: int
) -> None:
    provider = Scripted(reply('["one", "two"]'))
    found, call_id = await model_calls(engine, await gate(engine, box, now), provider, now).send(
        request(), parse
    )
    assert found == ["one", "two"]
    [call] = await calls(engine)
    assert (call.id, call.job, call.outcome) == (call_id, "learning", "ok")


async def test_a_time_out_skips_and_settles(engine: AsyncEngine, box: SecretBox, now: int) -> None:
    provider = Scripted(ProviderError("timeout"))
    with pytest.raises(Skip):
        await model_calls(engine, await gate(engine, box, now), provider, now).send(
            request(), parse
        )
    [call] = await calls(engine)
    assert call.outcome == "timeout"


async def test_an_unreachable_provider_stops_and_settles(
    engine: AsyncEngine, box: SecretBox, now: int
) -> None:
    provider = Scripted(ProviderError("unreachable"))
    with pytest.raises(Stop):
        await model_calls(engine, await gate(engine, box, now), provider, now).send(
            request(), parse
        )
    [call] = await calls(engine)
    assert call.outcome == "unreachable"


async def test_a_refused_reservation_stops_and_sends_nothing(
    engine: AsyncEngine, box: SecretBox, now: int
) -> None:
    # Room under the cap for the gate, none for the request's worst case.
    opened = await gate(engine, box, now, monthly_token_cap=1_000)
    provider = Scripted(reply("[]"))
    with pytest.raises(Stop):
        await model_calls(engine, opened, provider, now).send(request(max_tokens=10_000), parse)
    assert provider.requests == []
    assert await calls(engine) == []


async def test_a_cancelled_call_is_still_settled(
    engine: AsyncEngine, box: SecretBox, now: int
) -> None:
    provider = Scripted(30.0)
    sending = model_calls(engine, await gate(engine, box, now), provider, now)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5):
            await sending.send(request(), parse)
    [call] = await calls(engine)
    assert call.outcome != "reserved"


async def test_an_answer_parse_refuses_is_none_and_invalid(
    engine: AsyncEngine, box: SecretBox, now: int
) -> None:
    provider = Scripted(reply('{"not": "a list"}'))
    found, call_id = await model_calls(engine, await gate(engine, box, now), provider, now).send(
        request(), parse
    )
    assert found is None
    [call] = await calls(engine)
    assert (call.id, call.outcome) == (call_id, "invalid")


# --- one key after another -----------------------------------------------------------------------


async def room() -> bool:
    return True


async def no_room() -> bool:
    return False


def asker(*steps: type[Exception] | None) -> tuple[list[str], Callable[[str], Any]]:
    asked: list[str] = []
    script = list(steps)

    async def ask(key: str) -> None:
        asked.append(key)
        step = script.pop(0) if script else None
        if step is not None:
            raise step

    return asked, ask


async def turn(
    keys: list[str],
    ask: Callable[[str], Any],
    *,
    clock: Callable[[], float] = lambda: 0.0,
    has_room: Callable[[], Any] = room,
) -> None:
    await in_turn(
        keys,
        ask,
        clock=clock,
        deadline=100.0,
        needed=10.0,
        has_room=has_room,
        wording=WORDING,
    )


async def test_two_skips_in_a_row_stop_the_turn() -> None:
    asked, ask = asker(Skip, Skip)
    await turn(["a", "b", "c"], ask)
    assert asked == ["a", "b"]


async def test_skips_with_an_answer_between_do_not_stop_it() -> None:
    asked, ask = asker(Skip, None, Skip)
    await turn(["a", "b", "c", "d"], ask)
    assert asked == ["a", "b", "c", "d"]


async def test_a_stop_ends_the_turn() -> None:
    asked, ask = asker(None, Stop)
    await turn(["a", "b", "c"], ask)
    assert asked == ["a", "b"]


async def test_an_unexpected_failure_is_logged_and_the_next_is_asked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    asked, ask = asker(RuntimeError, Skip, None, Skip)
    await turn(["a", "b", "c", "d"], ask)
    assert asked == ["a", "b", "c", "d"]
    assert "one synthetic key failed with RuntimeError" in caplog.text


async def test_with_no_room_nothing_is_asked() -> None:
    asked, ask = asker()
    await turn(["a", "b"], ask, has_room=no_room)
    assert asked == []


async def test_past_the_deadline_nothing_more_is_asked() -> None:
    asked, ask = asker()
    # Each key asked takes 50 s of the 100 left, so after the second less than `needed` is left.
    await turn(["a", "b", "c"], ask, clock=lambda: 50.0 * len(asked))
    assert asked == ["a", "b"]


# --- what open suggestions would add or remove ---------------------------------------------------


async def test_open_additions_are_every_open_card_that_would_add_a_fact(
    engine: AsyncEngine, now: int
) -> None:
    seed = Seed(engine, now)
    source = await seed.source()
    stream = await seed.stream(source, "web")
    await seed.suggestion(
        "fact", "a", proposal={"text": "Backups  run NIGHTLY.", "source_id": source}
    )
    await seed.suggestion(
        "upgrade",
        "b",
        proposal={
            "action": "add",
            "text": "Web logs a warning.",
            "source_id": source,
            "stream_id": stream,
        },
    )
    await seed.suggestion(
        "made_up",
        "c",
        proposal={
            "action": "add",
            "text": "A made-up kind's fact.",
            "source_id": source,
            "stream_id": stream,
            "more": 1,
        },
    )
    await seed.suggestion(
        "upgrade",
        "d",
        proposal={
            "action": "remove",
            "fact_id": 1,
            "text": "Removed.",
            "source_id": source,
            "stream_id": stream,
        },
    )
    await seed.suggestion(
        "fact",
        "e",
        status="dismissed",
        decided_ms=now,
        proposal={"text": "Dismissed.", "source_id": source},
    )
    await seed.suggestion(
        "stale_fact", "f", proposal={"delete_facts": [1, 2], "texts": {"1": "One.", "2": "Two."}}
    )
    async with engine.connect() as conn:
        found = await open_additions(conn)
    assert found == {
        (source, "backups run nightly.", None),
        (source, "web logs a warning.", stream),
        (source, "a made-up kind's fact.", stream),
    }


async def test_open_removals_are_every_fact_an_open_card_would_remove(
    engine: AsyncEngine, now: int
) -> None:
    seed = Seed(engine, now)
    source = await seed.source()
    stream = await seed.stream(source, "web")
    await seed.suggestion(
        "stale_fact", "a", proposal={"delete_facts": [3, 4], "texts": {"3": "Three.", "4": "4."}}
    )
    await seed.suggestion(
        "upgrade",
        "b",
        proposal={
            "action": "remove",
            "fact_id": 7,
            "text": "Seven.",
            "source_id": source,
            "stream_id": stream,
        },
    )
    await seed.suggestion(
        "upgrade",
        "c",
        proposal={"action": "add", "text": "Added.", "source_id": source, "stream_id": stream},
    )
    await seed.suggestion(
        "stale_fact",
        "d",
        status="dismissed",
        decided_ms=now,
        proposal={"delete_facts": [9], "texts": {"9": "Nine."}},
    )
    async with engine.connect() as conn:
        assert await open_removals(conn) == {3, 4, 7}
