import dataclasses
import logging
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.pipeline.types import Level
from panoptes.store import settings as store
from panoptes.store.settings import PipelineSettings, get_pipeline_settings, set_setting


@pytest.fixture(autouse=True)
def forget_warned_keys() -> Iterator[None]:
    store._warned_keys.clear()
    yield
    store._warned_keys.clear()


async def test_pipeline_settings_default_then_overridden(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert await get_pipeline_settings(c) == PipelineSettings()
        await set_setting(c, "pipeline.interval_seconds", 900)
        assert (await get_pipeline_settings(c)).interval_seconds == 900


def test_defaults_are_the_documented_ones() -> None:
    assert dataclasses.asdict(PipelineSettings()) == {
        "interval_seconds": 300,
        "min_level": Level.WARNING,
        "first_read_hours": 24,
        "max_events_per_stream": 50_000,
        "max_line_bytes": 16_384,
        "max_batch_bytes": 33_554_432,
        "samples_first": 3,
        "samples_recent": 3,
        "escalation_multiple": 5.0,
        "escalation_min_count": 10,
        "resolve_after_hours": 24,
        "learning_days": 3,
        "unhealthy_after_minutes": 5,
        "restart_loop_count": 3,
        "restart_loop_minutes": 10,
        "unreachable_after_minutes": 10,
        "silence_after_hours": 3,
        "max_new_issues_per_stream_run": 50,
        "max_patterns_per_stream": 5000,
    }


async def test_every_field_can_be_overridden(engine: AsyncEngine) -> None:
    overrides: dict[str, object] = {field.name: 7 for field in dataclasses.fields(PipelineSettings)}
    overrides["escalation_multiple"] = 2.5
    overrides["interval_seconds"] = 60
    overrides["max_batch_bytes"] = 2_097_152
    overrides["min_level"] = Level.ERROR
    overrides["max_patterns_per_stream"] = 700
    async with engine.begin() as c:
        for name, value in overrides.items():
            await set_setting(c, f"pipeline.{name}", value)
        assert dataclasses.asdict(await get_pipeline_settings(c)) == overrides


async def test_set_setting_replaces_an_existing_value(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await set_setting(c, "pipeline.learning_days", 5)
        await set_setting(c, "pipeline.learning_days", 1)
        assert (await get_pipeline_settings(c)).learning_days == 1
        rows = (await c.execute(sa.select(schema.settings.c.key))).scalars().all()
    assert rows == ["pipeline.learning_days"]


@pytest.mark.parametrize("level", list(Level))
async def test_min_level_is_returned_as_a_level(engine: AsyncEngine, level: Level) -> None:
    async with engine.begin() as c:
        await set_setting(c, "pipeline.min_level", int(level))
        result = (await get_pipeline_settings(c)).min_level
    assert result is level


async def test_the_default_min_level_is_a_level(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        result = (await get_pipeline_settings(c)).min_level
    assert result is Level.WARNING


async def test_a_whole_number_is_accepted_for_the_multiple(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await set_setting(c, "pipeline.escalation_multiple", 2)
        result = await get_pipeline_settings(c)
    assert result.escalation_multiple == 2.0
    assert isinstance(result.escalation_multiple, float)


async def test_settings_outside_the_pipeline_are_left_alone(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    async with engine.begin() as c:
        await set_setting(c, "privacy.level", "strict")
        assert await get_pipeline_settings(c) == PipelineSettings()
    assert caplog.records == []


BAD_VALUES = [
    ("pipeline.interval_seconds", "900"),
    ("pipeline.interval_seconds", 900.5),
    ("pipeline.interval_seconds", True),
    ("pipeline.interval_seconds", None),
    ("pipeline.interval_seconds", [900]),
    ("pipeline.interval_seconds", 0),
    # Shorter than a run of a busy host can take.
    ("pipeline.interval_seconds", 29),
    ("pipeline.interval_seconds", -60),
    ("pipeline.max_events_per_stream", 0),
    ("pipeline.max_line_bytes", -1),
    ("pipeline.max_batch_bytes", 7),
    ("pipeline.max_batch_bytes", 33_554_432.0),
    ("pipeline.samples_first", 0),
    ("pipeline.restart_loop_count", -3),
    ("pipeline.min_level", "WARNING"),
    ("pipeline.min_level", -10),
    ("pipeline.min_level", 1000),
    # Between two levels, or beyond either end of them.
    ("pipeline.min_level", 25),
    ("pipeline.min_level", 31),
    ("pipeline.min_level", 0),
    ("pipeline.min_level", 60),
    ("pipeline.min_level", 30.0),
    ("pipeline.min_level", True),
    ("pipeline.min_level", None),
    ("pipeline.escalation_multiple", 0.5),
    ("pipeline.escalation_multiple", 0),
    ("pipeline.escalation_multiple", "5"),
    ("pipeline.escalation_multiple", False),
    ("pipeline.escalation_multiple", float("inf")),
    ("pipeline.escalation_multiple", float("nan")),
    ("pipeline.no_such_field", 5),
    ("pipeline.", 5),
    ("pipeline.interval_seconds.extra", 5),
]


@pytest.mark.parametrize(("key", "value"), BAD_VALUES)
async def test_unknown_or_ill_typed_setting_is_ignored_not_fatal(
    engine: AsyncEngine, key: str, value: object
) -> None:
    async with engine.begin() as c:
        await set_setting(c, "pipeline.learning_days", 9)
        await set_setting(c, key, value)
        result = await get_pipeline_settings(c)
    assert result == dataclasses.replace(PipelineSettings(), learning_days=9)


async def test_a_value_that_is_not_json_is_ignored_not_fatal(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    async with engine.begin() as c:
        await c.execute(
            sa.text("INSERT INTO settings (key, value) VALUES (:key, :value)"),
            [
                {"key": "pipeline.interval_seconds", "value": "{not json"},
                {"key": "pipeline.learning_days", "value": 4},
            ],
        )
        result = await get_pipeline_settings(c)
    assert result == PipelineSettings(learning_days=4)
    assert "pipeline.interval_seconds" in caplog.text


async def test_each_bad_key_is_warned_about_once_and_its_value_is_not_echoed(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    marker = "hunter2-not-a-real-value"
    async with engine.begin() as c:
        await set_setting(c, "pipeline.interval_seconds", marker)
        await set_setting(c, "pipeline.surprise", marker)
        await set_setting(c, "pipeline.learning_days", -1)
        with caplog.at_level(logging.WARNING, logger=store.__name__):
            for _ in range(3):
                await get_pipeline_settings(c)
    warned = [record.getMessage() for record in caplog.records]
    assert len(warned) == 3
    for key in ("pipeline.interval_seconds", "pipeline.surprise", "pipeline.learning_days"):
        assert sum(key in message for message in warned) == 1
    assert marker not in caplog.text
    assert all(record.levelno == logging.WARNING for record in caplog.records)


async def test_a_key_with_control_characters_is_logged_escaped(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    async with engine.begin() as c:
        await set_setting(c, "pipeline.bad\nkey\x1b[31m", 1)
        await get_pipeline_settings(c)
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 1
    assert "pipeline.bad" in messages[0]
    assert "\\n" in messages[0] and "\\x1b" in messages[0]
    assert "\n" not in messages[0] and "\x1b" not in messages[0]


@pytest.mark.parametrize(
    "key",
    [
        "PIPELINE.interval_seconds",
        "Pipeline.interval_seconds",
        "pipeline/interval_seconds",
        "pipelineXinterval_seconds",
        "pipeline",
    ],
)
async def test_the_prefix_is_matched_exactly_not_without_regard_to_case(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture, key: str
) -> None:
    async with engine.begin() as c:
        await set_setting(c, key, 900)
        assert await get_pipeline_settings(c) == PipelineSettings()
    assert caplog.records == []


def test_every_setting_has_bounds_and_its_default_lies_within_them() -> None:
    names = {field.name for field in dataclasses.fields(PipelineSettings)}
    assert set(store._BOUNDS) == names
    for name, (low, high) in store._BOUNDS.items():
        assert low <= getattr(PipelineSettings(), name) <= high, name


def _edges() -> list[tuple[str, object, object]]:
    """Each setting with its lowest and highest accepted value, and the nearest rejected ones."""
    cases: list[tuple[str, object, object]] = []
    for name, (low, high) in store._BOUNDS.items():
        if name == "escalation_multiple":
            cases += [(name, low, 0.99), (name, high, 1000.5)]
        else:
            cases += [(name, low, low - 1), (name, high, high + 1)]
    return cases


@pytest.mark.parametrize(("name", "inside", "outside"), _edges())
async def test_a_value_just_inside_a_bound_is_used_and_just_outside_is_not(
    engine: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
    name: str,
    inside: object,
    outside: object,
) -> None:
    key = f"pipeline.{name}"
    async with engine.begin() as c:
        await set_setting(c, key, inside)
        assert getattr(await get_pipeline_settings(c), name) == inside
        assert caplog.records == []
        await set_setting(c, key, outside)
        assert (await get_pipeline_settings(c)) == PipelineSettings()
    assert [key in record.getMessage() for record in caplog.records] == [True]


@pytest.mark.parametrize(
    "name",
    [n for n in store._BOUNDS if n.endswith(("_hours", "_minutes", "_days", "_seconds"))],
)
async def test_an_absurd_duration_is_ignored(engine: AsyncEngine, name: str) -> None:
    async with engine.begin() as c:
        await set_setting(c, f"pipeline.{name}", 10**18)
        assert await get_pipeline_settings(c) == PipelineSettings()


def test_a_whole_number_too_large_for_a_float_is_out_of_range_not_an_error() -> None:
    for name in ("escalation_multiple", "learning_days"):
        with pytest.raises(ValueError):
            store._validated(name, 10**400)
