from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.model.base import error_sentence
from panoptes.model.status import (
    GATE_SENTENCES,
    NO_MODEL,
    ModelStatus,
    ProviderTrouble,
    model_status,
    trouble_sentence,
)
from panoptes.store.model import (
    LAST_ERROR,
    LastError,
    clear_last_error,
    key_name,
    read_last_error,
    set_model_settings,
)
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_setting

NOW = 1_800_000_000_000
KEY = "test-key-not-real"


async def configure(
    engine: AsyncEngine, box: SecretBox, *, key: bool = True, **changes: Any
) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}} | changes, box=box)
        if key:
            await put_secret(conn, box, key_name("anthropic"), KEY, 0)


async def last_error(engine: AsyncEngine, value: object) -> None:
    async with engine.begin() as conn:
        await set_setting(conn, LAST_ERROR, value)


async def status(engine: AsyncEngine, box: SecretBox) -> ModelStatus:
    async with engine.connect() as conn:
        return await model_status(conn, box, NOW)


def test_gate_sentences() -> None:
    assert GATE_SENTENCES == {
        "no_provider": "No model provider is set up, so Panoptes runs without the model.",
        "no_key": "The model provider's key is not set, so Panoptes runs without the model.",
        "unreadable_key": (
            "The model provider's key cannot be opened with this hub's secret key. Enter the key "
            "again."
        ),
        "needs_price": (
            "A cap in dollars is set but the model has no known price. Enter its price or set a "
            "token cap."
        ),
        "capped": (
            "This month's cap is reached, so Panoptes runs without the model until the month "
            "ends or the cap is raised."
        ),
        "dry_run": "Dry run is on: requests are written to the hub's log instead of being sent.",
    }


def test_trouble_sentences() -> None:
    assert trouble_sentence("timeout") == error_sentence("timeout")
    assert trouble_sentence("auth") == "The model provider refused the key."
    assert trouble_sentence("busy") == "The record of spending was busy."
    assert trouble_sentence("capped") == (
        "The next request would have passed this month's cap, so it was not sent."
    )
    assert trouble_sentence("something else") == "The model provider failed."


async def test_no_provider_is_off(engine: AsyncEngine, box: SecretBox) -> None:
    s = await status(engine, box)
    assert (s.state, s.reason) == ("off", "no_provider")
    assert s.sentence == GATE_SENTENCES["no_provider"]
    assert (s.preset, s.model, s.priced, s.last_error) == (None, None, False, None)


async def test_open_gate_is_on(engine: AsyncEngine, box: SecretBox) -> None:
    await configure(engine, box)
    s = await status(engine, box)
    assert s == ModelStatus(
        state="on",
        reason=None,
        sentence=None,
        preset="anthropic",
        model="claude-haiku-5-5",
        priced=True,
        last_error=None,
    )


async def test_no_key_is_off(engine: AsyncEngine, box: SecretBox) -> None:
    await configure(engine, box, key=False)
    s = await status(engine, box)
    assert (s.state, s.reason, s.sentence) == ("off", "no_key", GATE_SENTENCES["no_key"])


async def test_dry_run_state(engine: AsyncEngine, box: SecretBox) -> None:
    await configure(engine, box, dry_run=True)
    await last_error(engine, {"kind": "timeout", "at_ms": 5})
    s = await status(engine, box)
    assert (s.state, s.reason, s.sentence) == ("dry_run", "dry_run", GATE_SENTENCES["dry_run"])
    # Reported in every state, so that the owner can see what went wrong before.
    assert s.last_error == ProviderTrouble(
        "timeout", "The model provider did not answer in time.", 5
    )


async def test_open_gate_with_last_error_is_failing(engine: AsyncEngine, box: SecretBox) -> None:
    await configure(engine, box)
    await last_error(engine, {"kind": "timeout", "at_ms": 5})
    s = await status(engine, box)
    assert s.state == "failing" and s.reason is None
    assert s.last_error == ProviderTrouble(
        "timeout", "The model provider did not answer in time.", 5
    )
    assert (
        s.sentence
        == "The model provider did not answer in time. The last run went on without the model."
    )


async def test_closed_gate_with_last_error_is_off(engine: AsyncEngine, box: SecretBox) -> None:
    await configure(engine, box, key=False)
    await last_error(engine, {"kind": "auth", "at_ms": 7})
    s = await status(engine, box)
    assert (s.state, s.reason) == ("off", "no_key")
    assert s.last_error == ProviderTrouble("auth", "The model provider refused the key.", 7)


async def test_unpriced_model(engine: AsyncEngine, box: SecretBox) -> None:
    await configure(engine, box, triage={"preset": "anthropic", "model": "claude-unknown"})
    s = await status(engine, box)
    assert (s.state, s.model, s.priced) == ("on", "claude-unknown", False)


async def test_bad_last_error_row_reads_as_none(engine: AsyncEngine, box: SecretBox) -> None:
    await configure(engine, box)
    for bad in (
        "timeout",
        {"kind": "timeout"},
        {"kind": 3, "at_ms": 5},
        {"kind": "timeout", "at_ms": "5"},
        {"kind": "timeout", "at_ms": True},
        [1, 2],
    ):
        await last_error(engine, bad)
        s = await status(engine, box)
        assert (s.state, s.last_error) == ("on", None), bad


async def test_read_and_clear_last_error(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        assert await read_last_error(conn) is None
        await set_setting(conn, LAST_ERROR, {"kind": "unreachable", "at_ms": 9})
        assert await read_last_error(conn) == LastError("unreachable", 9)
        await clear_last_error(conn)
        assert await read_last_error(conn) is None
        await clear_last_error(conn)


async def test_a_row_that_is_not_json_reads_as_none(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "INSERT INTO settings (key, value) VALUES ('model.last_error', 'not json')"
        )
        assert await read_last_error(conn) is None


async def test_a_refused_reservation_is_failing_in_its_own_words(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await configure(engine, box)
    await last_error(engine, {"kind": "capped", "at_ms": 11})
    s = await status(engine, box)
    sentence = "The next request would have passed this month's cap, so it was not sent."
    assert (s.state, s.reason) == ("failing", None)
    assert s.last_error == ProviderTrouble("capped", sentence, 11)
    assert s.sentence == sentence + " The last run went on without the model."


async def test_a_busy_spend_record_is_failing_in_its_own_words(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await configure(engine, box)
    await last_error(engine, {"kind": "busy", "at_ms": 12})
    s = await status(engine, box)
    sentence = "The record of spending was busy."
    assert (s.state, s.reason) == ("failing", None)
    assert s.last_error == ProviderTrouble("busy", sentence, 12)
    assert s.sentence == sentence + " The last run went on without the model."


async def test_a_preset_chosen_without_a_model_says_so(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "ollama"}}, box=box)
    s = await status(engine, box)
    assert (s.state, s.reason, s.preset, s.model) == ("off", "no_provider", "ollama", None)
    assert s.sentence == NO_MODEL
    assert NO_MODEL == (
        "The model provider is chosen but no model is set, so Panoptes runs without the model."
    )
