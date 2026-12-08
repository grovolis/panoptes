import dataclasses
import logging
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import CHECK_KEY
from panoptes.db import schema
from panoptes.pipeline.types import Level
from panoptes.store import settings as store
from panoptes.store.pipeline import LEASE_KEY
from panoptes.store.settings import (
    InvalidSettings,
    PipelineSettings,
    get_pipeline_settings,
    pipeline_bounds,
    pipeline_defaults,
    pipeline_lengths,
    set_pipeline_settings,
    set_setting,
)

# Every row but the secret key's check, which every migrated database holds.
# The key check, and the mark the upgrade leaves for the first pass's stories, are not settings.
OURS = schema.settings.c.key.not_in([CHECK_KEY, "stories:first_pass"])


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
        "unhealthy_after_minutes": 5,
        "restart_loop_count": 3,
        "restart_loop_minutes": 10,
        "unreachable_after_minutes": 10,
        "silence_after_hours": 3,
        "max_new_issues_per_stream_run": 50,
        "max_patterns_per_stream": 5000,
        "triage_max_groups": 25,
        "triage_samples": 3,
        "triage_min_level": Level.WARNING,
        "triage_first_sightings": False,
        "triage_context_lines": 0,
        "first_read_entries": 500,
        "ha_expected_offline_label": "expected_offline",
        "keep_runs_days": 90,
        "keep_resolved_days": 90,
        "keep_digests_days": 365,
        "keep_placeholders_days": 180,
        "keep_gone_days": 7,
    }


async def test_every_field_can_be_overridden(engine: AsyncEngine) -> None:
    overrides: dict[str, object] = {field.name: 7 for field in dataclasses.fields(PipelineSettings)}
    overrides["escalation_multiple"] = 2.5
    overrides["interval_seconds"] = 60
    overrides["max_batch_bytes"] = 2_097_152
    overrides["min_level"] = Level.ERROR
    overrides["max_patterns_per_stream"] = 700
    overrides["triage_min_level"] = Level.ERROR
    overrides["triage_first_sightings"] = True
    overrides["triage_context_lines"] = 4
    overrides["first_read_entries"] = 70
    overrides["ha_expected_offline_label"] = "away"
    overrides["keep_digests_days"] = 30
    overrides["keep_placeholders_days"] = 31
    async with engine.begin() as c:
        for name, value in overrides.items():
            await set_setting(c, f"pipeline.{name}", value)
        assert dataclasses.asdict(await get_pipeline_settings(c)) == overrides


async def test_set_setting_replaces_an_existing_value(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await set_setting(c, "pipeline.silence_after_hours", 5)
        await set_setting(c, "pipeline.silence_after_hours", 1)
        assert (await get_pipeline_settings(c)).silence_after_hours == 1
        rows = (await c.execute(sa.select(schema.settings.c.key).where(OURS))).scalars().all()
    assert rows == ["pipeline.silence_after_hours"]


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
    ("pipeline.first_read_entries", 49),
    ("pipeline.first_read_entries", 5_001),
    ("pipeline.ha_expected_offline_label", ""),
    ("pipeline.ha_expected_offline_label", "   "),
    ("pipeline.ha_expected_offline_label", "x" * 61),
    ("pipeline.ha_expected_offline_label", 7),
    ("pipeline.ha_expected_offline_label", None),
    ("pipeline.ha_expected_offline_label", "away\nhome"),
    ("pipeline.no_such_field", 5),
    ("pipeline.", 5),
    ("pipeline.interval_seconds.extra", 5),
]


@pytest.mark.parametrize(("key", "value"), BAD_VALUES)
async def test_unknown_or_ill_typed_setting_is_ignored_not_fatal(
    engine: AsyncEngine, key: str, value: object
) -> None:
    async with engine.begin() as c:
        await set_setting(c, "pipeline.silence_after_hours", 9)
        await set_setting(c, key, value)
        result = await get_pipeline_settings(c)
    assert result == dataclasses.replace(PipelineSettings(), silence_after_hours=9)


async def test_a_value_that_is_not_json_is_ignored_not_fatal(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    async with engine.begin() as c:
        await c.execute(
            sa.text("INSERT INTO settings (key, value) VALUES (:key, :value)"),
            [
                {"key": "pipeline.interval_seconds", "value": "{not json"},
                {"key": "pipeline.silence_after_hours", "value": 4},
            ],
        )
        result = await get_pipeline_settings(c)
    assert result == PipelineSettings(silence_after_hours=4)
    assert "pipeline.interval_seconds" in caplog.text


async def test_each_bad_key_is_warned_about_once_and_its_value_is_not_echoed(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    marker = "hunter2-not-a-real-value"
    async with engine.begin() as c:
        await set_setting(c, "pipeline.interval_seconds", marker)
        await set_setting(c, "pipeline.surprise", marker)
        await set_setting(c, "pipeline.silence_after_hours", -1)
        with caplog.at_level(logging.WARNING, logger=store.__name__):
            for _ in range(3):
                await get_pipeline_settings(c)
    warned = [record.getMessage() for record in caplog.records]
    assert len(warned) == 3
    for key in ("pipeline.interval_seconds", "pipeline.surprise", "pipeline.silence_after_hours"):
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
    assert set(store._BOUNDS) == names - store._BOOLEANS - set(store._TEXTS)
    assert frozenset({"triage_first_sightings"}) == store._BOOLEANS
    assert store._TEXTS == {"ha_expected_offline_label": (1, 60)}
    for name, (low, high) in store._TEXTS.items():
        assert low <= len(getattr(PipelineSettings(), name)) <= high, name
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
    for name in ("escalation_multiple", "silence_after_hours"):
        with pytest.raises(ValueError):
            store._validated(name, 10**400)


def test_the_bounds_and_defaults_cover_the_same_names_and_are_copies() -> None:
    assert pipeline_bounds().keys() == pipeline_defaults().keys() - {
        "triage_first_sightings",
        "ha_expected_offline_label",
    }
    assert pipeline_lengths() == {"ha_expected_offline_label": (1, 60)}
    assert pipeline_defaults()["ha_expected_offline_label"] == "expected_offline"
    assert pipeline_defaults()["triage_first_sightings"] is False
    assert type(pipeline_defaults()["triage_min_level"]) is int
    assert pipeline_bounds()["interval_seconds"] == (30, 86_400)
    assert pipeline_defaults()["interval_seconds"] == 300
    assert pipeline_defaults()["min_level"] == 30
    assert type(pipeline_defaults()["min_level"]) is int
    assert pipeline_defaults()["escalation_multiple"] == 5.0
    pipeline_bounds()["interval_seconds"] = (1, 2)
    pipeline_defaults()["interval_seconds"] = 1
    assert pipeline_bounds()["interval_seconds"] == (30, 86_400)
    assert pipeline_defaults()["interval_seconds"] == 300


async def test_set_pipeline_settings_writes_valid_values(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await set_pipeline_settings(c, {"interval_seconds": 600, "min_level": 40})
        result = await get_pipeline_settings(c)
        keys = (await c.execute(sa.select(schema.settings.c.key).where(OURS))).scalars().all()
    assert (result.interval_seconds, result.min_level) == (600, Level.ERROR)
    assert sorted(keys) == ["pipeline.interval_seconds", "pipeline.min_level"]


async def test_set_pipeline_settings_stores_a_whole_number_for_a_float_as_a_float(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as c:
        await set_pipeline_settings(c, {"escalation_multiple": 2})
        stored = (
            await c.execute(
                sa.select(sa.cast(schema.settings.c.value, sa.Text)).where(
                    schema.settings.c.key == "pipeline.escalation_multiple"
                )
            )
        ).scalar_one()
        assert (await get_pipeline_settings(c)).escalation_multiple == 2.0
    assert stored in ("2", "2.0")


async def test_set_pipeline_settings_replaces_and_leaves_the_rest(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await set_pipeline_settings(c, {"samples_first": 5, "samples_recent": 6})
        await set_pipeline_settings(c, {"samples_first": 7})
        result = await get_pipeline_settings(c)
    assert (result.samples_first, result.samples_recent) == (7, 6)


async def test_an_empty_write_is_fine(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await set_pipeline_settings(c, {})
        assert await get_pipeline_settings(c) == PipelineSettings()


@pytest.mark.parametrize(
    ("values", "field"),
    [
        ({"lease.run": {}}, "lease.run"),
        ({"pipeline.interval_seconds": 100}, "pipeline.interval_seconds"),
        ({"run": 1}, "run"),
        ({"interval_seconds": 10}, "interval_seconds"),
        ({"interval_seconds": True}, "interval_seconds"),
        ({"interval_seconds": 100.5}, "interval_seconds"),
        ({"min_level": 35}, "min_level"),
        ({"min_level": "30"}, "min_level"),
        ({"escalation_multiple": "5"}, "escalation_multiple"),
        ({"escalation_multiple": float("nan")}, "escalation_multiple"),
        ({"max_batch_bytes": 10**40}, "max_batch_bytes"),
        ({"triage_first_sightings": 1}, "triage_first_sightings"),
        ({"triage_first_sightings": "true"}, "triage_first_sightings"),
        ({"triage_first_sightings": None}, "triage_first_sightings"),
        ({"triage_context_lines": True}, "triage_context_lines"),
        ({"triage_context_lines": 6}, "triage_context_lines"),
        ({"triage_min_level": 25}, "triage_min_level"),
        ({"triage_samples": False}, "triage_samples"),
        ({"first_read_entries": 5_001}, "first_read_entries"),
        ({"ha_expected_offline_label": ""}, "ha_expected_offline_label"),
        ({"ha_expected_offline_label": "x" * 61}, "ha_expected_offline_label"),
        ({"ha_expected_offline_label": 1}, "ha_expected_offline_label"),
        ({"ha_expected_offline_label": "tab\there"}, "ha_expected_offline_label"),
    ],
)
async def test_set_pipeline_settings_refuses_and_writes_nothing(
    engine: AsyncEngine, values: dict[str, object], field: str
) -> None:
    async with engine.begin() as c:
        with pytest.raises(InvalidSettings) as refused:
            await set_pipeline_settings(c, {"samples_first": 5, **values})
        assert field in refused.value.fields
        assert (await get_pipeline_settings(c)).samples_first == 3
        assert (
            await c.execute(sa.select(sa.func.count()).select_from(schema.settings).where(OURS))
        ).scalar_one() == 0


@pytest.mark.parametrize(
    ("values", "sentences"),
    [
        ({"x": 1}, {"x": "Not a setting."}),
        (
            {"interval_seconds": 10},
            {"interval_seconds": "Must be a whole number from 30 to 86400."},
        ),
        (
            {"escalation_multiple": "a"},
            {"escalation_multiple": "Must be a number from 1 to 1000."},
        ),
        ({"min_level": 35}, {"min_level": "Must be one of 10, 20, 30, 40 or 50."}),
        ({"min_level": 60}, {"min_level": "Must be one of 10, 20, 30, 40 or 50."}),
        (
            {"triage_min_level": 35},
            {"triage_min_level": "Must be one of 10, 20, 30, 40 or 50."},
        ),
        ({"triage_first_sightings": 1}, {"triage_first_sightings": "Must be true or false."}),
        (
            {"triage_context_lines": True},
            {"triage_context_lines": "Must be a whole number from 0 to 5."},
        ),
        (
            {"first_read_entries": 10},
            {"first_read_entries": "Must be a whole number from 50 to 5000."},
        ),
        (
            {"ha_expected_offline_label": " "},
            {"ha_expected_offline_label": "Must be text of 1 to 60 characters."},
        ),
    ],
)
async def test_each_refusal_is_one_sentence(
    engine: AsyncEngine, values: dict[str, object], sentences: dict[str, str]
) -> None:
    async with engine.begin() as c:
        with pytest.raises(InvalidSettings) as refused:
            await set_pipeline_settings(c, values)
    assert refused.value.fields == sentences


async def test_booleans_are_validated(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    async with engine.begin() as c:
        await set_pipeline_settings(c, {"triage_first_sightings": True, "triage_context_lines": 5})
        result = await get_pipeline_settings(c)
        assert result.triage_first_sightings is True and result.triage_context_lines == 5
        await set_pipeline_settings(c, {"triage_first_sightings": False})
        assert (await get_pipeline_settings(c)).triage_first_sightings is False
        # A stored number is not read as a boolean, nor a stored boolean as a count.
        await set_setting(c, "pipeline.triage_first_sightings", 1)
        await set_setting(c, "pipeline.triage_context_lines", True)
        assert await get_pipeline_settings(c) == PipelineSettings()
    assert len(caplog.records) == 2


async def test_the_expected_offline_label_is_text(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await set_pipeline_settings(c, {"ha_expected_offline_label": "Away for the winter"})
        assert (await get_pipeline_settings(c)).ha_expected_offline_label == "Away for the winter"
        await set_pipeline_settings(c, {"ha_expected_offline_label": "x" * 60})
        assert (await get_pipeline_settings(c)).ha_expected_offline_label == "x" * 60


@pytest.mark.parametrize("level", list(Level))
async def test_triage_min_level_is_returned_as_a_level(engine: AsyncEngine, level: Level) -> None:
    async with engine.begin() as c:
        await set_setting(c, "pipeline.triage_min_level", int(level))
        assert (await get_pipeline_settings(c)).triage_min_level is level


async def test_every_bad_field_is_named_at_once(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        with pytest.raises(InvalidSettings) as refused:
            await set_pipeline_settings(
                c, {"interval_seconds": 1, "min_level": 1, "lease.run": 1, "silence_after_hours": 3}
            )
    assert set(refused.value.fields) == {"interval_seconds", "min_level", "lease.run"}


async def test_the_refusal_does_not_echo_the_value(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        with pytest.raises(InvalidSettings) as refused:
            await set_pipeline_settings(c, {"interval_seconds": "hunter2-secret"})
    assert "hunter2" not in str(refused.value) and "hunter2" not in repr(refused.value.fields)


async def test_lease_rows_are_untouched_by_settings_writes(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        await set_setting(c, LEASE_KEY, {"holder": "h"})
        await set_pipeline_settings(c, {"silence_after_hours": 2})
        with pytest.raises(InvalidSettings):
            await set_pipeline_settings(c, {LEASE_KEY: {}})
        stored = (
            await c.execute(
                sa.select(schema.settings.c.value).where(schema.settings.c.key == LEASE_KEY)
            )
        ).scalar_one()
    assert stored == {"holder": "h"}
    assert not any(name.startswith("lease") for name in pipeline_defaults())
    assert not any(name.startswith("lease") for name in pipeline_bounds())
