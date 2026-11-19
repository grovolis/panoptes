"""When the heartbeat is sent, and which addresses it may be sent to."""

import logging

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.notify.heartbeat import SENTENCES, Heartbeat, check_heartbeat_url
from panoptes.pipeline.runner import RunSummary
from panoptes.store.heartbeat import PROBLEMS, SECRET, HeartbeatState, read_state
from panoptes.store.secrets import put_secret

T = 1_800_000_000_000
URL = "http://127.0.0.1:9/ping/test-heartbeat-not-real"


def summary(
    run_id: int | None = 1, errors: tuple[str, ...] = (), *, completed: bool = True
) -> RunSummary:
    return RunSummary(run_id, T, T, 0, 0, 0, 0, 0, 0, errors, completed=completed)


class Sender:
    def __init__(self, answer: str | None = None) -> None:
        self.sent: list[str] = []
        self.answer = answer

    async def __call__(self, url: str) -> str | None:
        self.sent.append(url)
        return self.answer


async def store_url(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, SECRET, URL, T)


def heartbeat(
    engine: AsyncEngine, box: SecretBox, send: Sender, *, healthy: bool = True
) -> Heartbeat:
    return Heartbeat(engine, box, clock=lambda: T, healthy=lambda _now: healthy, send=send)


async def state(engine: AsyncEngine) -> HeartbeatState:
    async with engine.connect() as conn:
        return await read_state(conn)


async def test_pings_after_a_recorded_pass(engine: AsyncEngine, box: SecretBox) -> None:
    await store_url(engine, box)
    send = Sender()
    await heartbeat(engine, box, send).after_pass(summary())
    assert send.sent == [URL]
    assert await state(engine) == HeartbeatState(last_ms=T, ok=True)


async def test_no_ping_when_the_pass_was_not_recorded(engine: AsyncEngine, box: SecretBox) -> None:
    await store_url(engine, box)
    send = Sender()
    await heartbeat(engine, box, send).after_pass(summary(run_id=None))
    assert send.sent == []
    assert await state(engine) == HeartbeatState()


async def test_no_ping_when_the_pass_did_not_run_to_its_end(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await store_url(engine, box)
    send = Sender()
    await heartbeat(engine, box, send).after_pass(summary(completed=False))
    assert send.sent == []
    assert await state(engine) == HeartbeatState()


async def test_no_ping_when_the_notifier_is_unhealthy(engine: AsyncEngine, box: SecretBox) -> None:
    await store_url(engine, box)
    send = Sender()
    await heartbeat(engine, box, send, healthy=False).after_pass(summary())
    assert send.sent == []


async def test_no_ping_without_a_url(engine: AsyncEngine, box: SecretBox) -> None:
    send = Sender()
    await heartbeat(engine, box, send).after_pass(summary())
    assert send.sent == []
    assert await state(engine) == HeartbeatState()


async def test_a_pass_with_source_errors_still_pings(engine: AsyncEngine, box: SecretBox) -> None:
    await store_url(engine, box)
    send = Sender()
    await heartbeat(engine, box, send).after_pass(
        summary(errors=("The Docker host is unreachable.",))
    )
    assert send.sent == [URL]


async def test_a_failure_is_recorded_and_logged_by_its_key(
    engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await store_url(engine, box)
    beat = heartbeat(engine, box, Sender("timeout"))
    await beat.after_pass(summary())
    await beat.after_pass(summary())
    assert await state(engine) == HeartbeatState(
        last_ms=T, ok=False, problem="timeout", failures=2, failing_since_ms=T
    )
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings and all("timeout" in w and "test-heartbeat" not in w for w in warnings)


async def test_a_success_ends_the_streak(engine: AsyncEngine, box: SecretBox) -> None:
    await store_url(engine, box)
    send = Sender("status")
    beat = heartbeat(engine, box, send)
    await beat.after_pass(summary())
    send.answer = None
    await beat.after_pass(summary())
    assert await state(engine) == HeartbeatState(last_ms=T, ok=True)


async def test_never_raises(
    engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    await store_url(engine, box)

    async def broken(url: str) -> str | None:
        raise RuntimeError(url)

    beat = Heartbeat(engine, box, clock=lambda: T, healthy=lambda _now: True, send=broken)
    await beat.after_pass(summary())
    assert "RuntimeError" in caplog.text and "test-heartbeat" not in caplog.text


def test_every_problem_has_a_sentence() -> None:
    assert set(SENTENCES) == set(PROBLEMS)


@pytest.mark.parametrize(
    "url",
    [
        "https://hc.example.org/ping/abc",
        "http://192.0.2.10:3001/api/push/x?status=up&msg=OK",
    ],
)
def test_accepts(url: str) -> None:
    assert check_heartbeat_url(url) == url


def test_accepts_with_what_a_paste_leaves_around_it() -> None:
    assert check_heartbeat_url(" https://hc.example.org/ping/abc\n") == (
        "https://hc.example.org/ping/abc"
    )


@pytest.mark.parametrize(
    "value",
    [
        "ftp://hc.example.org/ping/test-heartbeat-not-real",
        "https://user:test-heartbeat-not-real@hc.example.org/ping",
        "https://user@hc.example.org/ping/test-heartbeat-not-real",
        "https://hc.example.org/test-heartbeat-not-real#f",
        "https://hc.example.org/ping/" + "test-heartbeat-not-real" * 87 + "x" * 4,
        "https://hc.example.org/ping/test heartbeat-not-real",
        "https:///ping/test-heartbeat-not-real",
        "https://hc.example.org:99999/ping/test-heartbeat-not-real",
        "https://hc.example.org/ping/test-heartbeat-not-réal",
        "test-heartbeat-not-real",
        "",
        42,
        None,
    ],
)
def test_refuses_without_repeating_the_value(value: object) -> None:
    with pytest.raises(ValueError, match="http or https") as refused:
        check_heartbeat_url(value)
    assert "test-heartbeat" not in str(refused.value)


def test_refuses_more_than_2000_characters() -> None:
    base = "https://hc.example.org/ping/"
    assert check_heartbeat_url(base + "a" * (2_000 - len(base)))
    with pytest.raises(ValueError):
        check_heartbeat_url(base + "a" * (2_001 - len(base)))
