import dataclasses
from typing import Any

import pytest

from panoptes.pipeline.types import Level
from panoptes.store.settings import VOLUME_PRESETS, PipelineSettings, volume_of


def test_the_presets_are_the_documented_ones() -> None:
    assert {name: dict(values) for name, values in VOLUME_PRESETS.items()} == {
        "frugal": {
            "interval_seconds": 900,
            "triage_min_level": 40,
            "triage_samples": 1,
            "samples_first": 3,
            "samples_recent": 3,
            "escalation_multiple": 10.0,
            "triage_max_groups": 10,
            "triage_first_sightings": False,
            "triage_context_lines": 0,
        },
        "balanced": {
            "interval_seconds": 300,
            "triage_min_level": 30,
            "triage_samples": 3,
            "samples_first": 3,
            "samples_recent": 3,
            "escalation_multiple": 5.0,
            "triage_max_groups": 25,
            "triage_first_sightings": False,
            "triage_context_lines": 0,
        },
        "thorough": {
            "interval_seconds": 300,
            "triage_min_level": 30,
            "triage_samples": 10,
            "samples_first": 5,
            "samples_recent": 5,
            "escalation_multiple": 3.0,
            "triage_max_groups": 50,
            "triage_first_sightings": True,
            "triage_context_lines": 2,
        },
    }


def test_the_presets_cannot_be_changed() -> None:
    with pytest.raises(TypeError):
        VOLUME_PRESETS["frugal"]["interval_seconds"] = 30  # type: ignore[index]


def test_defaults_are_balanced() -> None:
    assert volume_of(PipelineSettings()) == "balanced"


@pytest.mark.parametrize("name", ["frugal", "balanced", "thorough"])
def test_each_preset_is_recognised(name: str) -> None:
    values: dict[str, Any] = dict(VOLUME_PRESETS[name])
    values["triage_min_level"] = Level(values["triage_min_level"])
    assert volume_of(PipelineSettings(**values)) == name


@pytest.mark.parametrize(
    "change",
    [
        {"interval_seconds": 600},
        {"triage_samples": 4},
        {"escalation_multiple": 4.0},
        {"triage_first_sightings": True},
        {"triage_context_lines": 1},
        {"triage_min_level": Level.ERROR},
    ],
)
def test_any_edit_makes_custom(change: dict[str, object]) -> None:
    assert volume_of(dataclasses.replace(PipelineSettings(), **change)) == "custom"  # type: ignore[arg-type]


def test_settings_outside_the_presets_leave_the_preset_as_it_is() -> None:
    assert (
        volume_of(PipelineSettings(min_level=Level.ERROR, unhealthy_after_minutes=7)) == "balanced"
    )
