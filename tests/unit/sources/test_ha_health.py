from datetime import UTC, datetime
from typing import Any

import pytest

from fakes.home_assistant import config_entry, device, entity, label, repair, state, trace
from panoptes.pipeline.observations import Observation
from panoptes.sources.ha_health import (
    integrations,
    newest_start_ms,
    offline_devices,
    repairs,
    run_errors,
)


def ms(hour: int, minute: int = 0) -> int:
    return int(datetime(2026, 11, 16, hour, minute, tzinfo=UTC).timestamp() * 1000)


def started(hour: int, minute: int = 0) -> dict[str, str]:
    moment = datetime(2026, 11, 16, hour, minute, tzinfo=UTC).isoformat()
    return {"start": moment, "finish": moment}


def keys(found: list[Observation]) -> list[str]:
    return [o.key for o in found]


# --- repairs -------------------------------------------------------------------------------------


def test_an_open_repair_is_raised_and_an_ignored_one_is_not() -> None:
    found = repairs(
        [
            repair("example_deprecated_yaml", domain="example_integration"),
            repair("example_ignored", ignored=True),
        ]
    )
    assert found == [
        Observation(
            "repair:example_integration:example_deprecated_yaml",
            "A repair is open in Home Assistant: example_integration, example_deprecated_yaml",
            "Home Assistant lists it under Settings, Repairs, with the severity warning.",
            hard_rule=False,
        )
    ]


def test_a_fixable_repair_says_so() -> None:
    [found] = repairs([repair("example_fixable", severity="error", is_fixable=True)])
    assert found.detail.endswith("It offers to fix it there.")
    assert "severity error" in found.detail


@pytest.mark.parametrize(
    "record",
    [
        "not a record",
        {"domain": "example_integration"},
        {"domain": 3, "issue_id": "x", "ignored": False},
        {"domain": "example_integration", "issue_id": "", "ignored": False},
        {"domain": "example_integration", "issue_id": "x" * 300, "ignored": False},
    ],
)
def test_a_repair_that_cannot_be_read_is_left_out(record: Any) -> None:
    assert repairs([record]) == []


# --- integrations --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry_state", "reported"),
    [
        ("loaded", False),
        ("not_loaded", False),
        ("setup_in_progress", False),
        ("unload_in_progress", False),
        ("setup_error", True),
        ("setup_retry", True),
        ("failed_unload", True),
        ("migration_error", True),
    ],
)
def test_an_integration_is_raised_only_in_a_failed_state(entry_state: str, reported: bool) -> None:
    found = integrations([config_entry("entry0001", "example_heating", "Thermostat", entry_state)])
    assert keys(found) == (["integration:entry0001"] if reported else [])


def test_a_failed_integration_names_its_title_and_gives_its_reason() -> None:
    [found] = integrations(
        [
            config_entry(
                "entry0003",
                "example_heating",
                "Example thermostat",
                "setup_error",
                reason="Synthetic setup failure",
            )
        ]
    )
    assert found.title == "An integration is not working in Home Assistant: Example thermostat"
    assert found.detail == (
        "It failed to set up (setup_error). The integration is example_heating. "
        "Home Assistant gives the reason: Synthetic setup failure"
    )
    assert not found.hard_rule


def test_an_integration_without_a_title_is_named_by_its_domain() -> None:
    [found] = integrations([config_entry("entry0002", "example_weather", "", "setup_retry")])
    assert found.title.endswith(": example_weather")
    assert "Home Assistant gives the reason" not in found.detail


def test_a_name_is_one_line_and_bounded() -> None:
    [found] = integrations(
        [
            config_entry(
                "entry0002", "example_weather", "Line one\nline\ttwo" + "x" * 500, "setup_retry"
            )
        ]
    )
    name = found.title.split(": ", 1)[1]
    assert "\n" not in name
    assert name.startswith("Line one line two")
    assert len(name.encode()) <= 220


# --- offline devices -----------------------------------------------------------------------------

LABELS = [
    label("expected_offline", "Expected offline"),
    label("example_away", "Expected_Offline"),
    label("example_living_room", "Living room"),
]


def offline(
    devices: list[dict[str, Any]],
    entities: list[dict[str, Any]],
    states: list[dict[str, Any]],
    *,
    labels: list[dict[str, Any]] = LABELS,
    setting: str = "expected_offline",
) -> list[str]:
    return keys(offline_devices(devices, entities, states, labels, label=setting))


def test_a_device_whose_every_entity_is_unavailable_is_offline() -> None:
    found = offline_devices(
        [device("device0001", "Example lamp", [])],
        [entity("light.example_lamp", "device0001"), entity("sensor.example_power", "device0001")],
        [state("light.example_lamp", "unavailable"), state("sensor.example_power", "unavailable")],
        LABELS,
        label="expected_offline",
    )
    assert found == [
        Observation(
            "device_offline:device0001",
            "A device is offline in Home Assistant: Example lamp",
            "Every one of its 2 entities is unavailable.",
            hard_rule=False,
        )
    ]


def test_the_name_the_owner_gave_a_device_comes_first() -> None:
    [found] = offline_devices(
        [device("device0001", "Example lamp", [], name_by_user="Desk lamp")],
        [entity("light.example_lamp", "device0001")],
        [state("light.example_lamp", "unavailable")],
        LABELS,
        label="expected_offline",
    )
    assert found.title.endswith(": Desk lamp")


def test_a_device_partly_unavailable_is_not_offline() -> None:
    assert (
        offline(
            [device("device0001", "Example lamp", [])],
            [entity("light.a", "device0001"), entity("sensor.b", "device0001")],
            [state("light.a", "unavailable"), state("sensor.b", "on")],
        )
        == []
    )


def test_an_entity_without_a_state_is_not_taken_for_unavailable() -> None:
    assert (
        offline(
            [device("device0001", "Example lamp", [])],
            [entity("light.a", "device0001"), entity("sensor.b", "device0001")],
            [state("light.a", "unavailable")],
        )
        == []
    )


def test_unavailable_entities_of_other_devices_do_not_count() -> None:
    assert (
        offline(
            [device("device0001", "Example lamp", [])],
            [entity("light.a", "device0001"), entity("light.b", "device0002")],
            [state("light.a", "on"), state("light.b", "unavailable")],
        )
        == []
    )


@pytest.mark.parametrize("field", ["disabled_by", "hidden_by"])
def test_disabled_and_hidden_entities_are_left_out(field: str) -> None:
    devices = [device("device0001", "Example lamp", [])]
    states = [state("light.a", "unavailable"), state("sensor.b", "on")]
    # The one entity that is available is out of the count, so the device is offline.
    out = {field: "user"}
    entities = [entity("light.a", "device0001"), entity("sensor.b", "device0001", **out)]
    assert offline(devices, entities, states) == ["device_offline:device0001"]
    # And a device whose unavailable entity is out of the count is not.
    entities = [entity("light.a", "device0001", **out), entity("sensor.b", "device0001")]
    assert offline(devices, entities, states) == []


def test_a_device_with_only_hidden_or_disabled_entities_is_never_offline() -> None:
    assert (
        offline(
            [device("device0001", "Example lamp", [])],
            [
                entity("light.a", "device0001", hidden_by="user"),
                entity("sensor.b", "device0001", disabled_by="integration"),
            ],
            [state("light.a", "unavailable"), state("sensor.b", "unavailable")],
        )
        == []
    )


def test_a_device_with_no_entities_is_never_offline() -> None:
    assert offline([device("device0001", "Example hub", [])], [], []) == []


def test_a_disabled_device_is_skipped() -> None:
    assert (
        offline(
            [device("device0001", "Example lamp", [], disabled_by="user")],
            [entity("light.a", "device0001")],
            [state("light.a", "unavailable")],
        )
        == []
    )


@pytest.mark.parametrize(
    ("setting", "carried"),
    [
        # By name, whatever the case.
        ("expected offline", "expected_offline"),
        ("EXPECTED OFFLINE", "expected_offline"),
        # By id.
        ("expected_offline", "expected_offline"),
        # Two labels share the name in another case; either is matched.
        ("expected_offline", "example_away"),
    ],
)
@pytest.mark.parametrize("on", ["device", "entity"])
def test_the_expected_offline_label_keeps_a_device_out(setting: str, carried: str, on: str) -> None:
    devices = [device("device0001", "Example lamp", [], labels=[carried] if on == "device" else [])]
    entities = [
        entity("light.a", "device0001", labels=[carried] if on == "entity" else []),
        entity("sensor.b", "device0001"),
    ]
    states = [state("light.a", "unavailable"), state("sensor.b", "unavailable")]
    assert offline(devices, entities, states, setting=setting) == []


def test_another_label_does_not_keep_a_device_out() -> None:
    devices = [device("device0001", "Example lamp", [], labels=["example_living_room"])]
    entities = [entity("light.a", "device0001", labels=["example_living_room"])]
    states = [state("light.a", "unavailable")]
    assert offline(devices, entities, states) == ["device_offline:device0001"]


def test_the_label_on_a_hidden_entity_does_not_keep_a_device_out() -> None:
    devices = [device("device0001", "Example lamp", [])]
    entities = [
        entity("light.a", "device0001"),
        entity("sensor.b", "device0001", hidden_by="user", labels=["expected_offline"]),
    ]
    states = [state("light.a", "unavailable"), state("sensor.b", "unavailable")]
    assert offline(devices, entities, states) == ["device_offline:device0001"]


def test_a_label_id_missing_from_the_registry_still_matches_the_setting() -> None:
    devices = [device("device0001", "Example lamp", [], labels=["expected_offline"])]
    entities = [entity("light.a", "device0001")]
    states = [state("light.a", "unavailable")]
    assert offline(devices, entities, states, labels=[]) == []


@pytest.mark.parametrize(
    ("devices", "entities", "states"),
    [
        (["not a device"], [entity("light.a", "device0001")], [state("light.a", "unavailable")]),
        (
            [device("device0001", "Example lamp", [])],
            ["not an entity", {"entity_id": 3, "device_id": "device0001"}],
            [state("light.a", "unavailable")],
        ),
        (
            [{**device("device0001", "Example lamp", []), "labels": "expected_offline"}],
            [entity("light.a", "device0001")],
            ["not a state", {"entity_id": "light.a", "state": 3}],
        ),
    ],
)
def test_records_that_cannot_be_read_are_left_out(
    devices: list[Any], entities: list[Any], states: list[Any]
) -> None:
    assert offline(devices, entities, states) == []


# --- automation and script errors ----------------------------------------------------------------


def test_an_error_run_after_the_last_pass_is_raised() -> None:
    found = run_errors(
        [trace("automation", "example_night", "run0002", "error", timestamp=started(6))],
        domain="automation",
        after_ms=ms(5),
    )
    assert found == [
        Observation(
            "automation_error:example_night",
            "An automation failed in Home Assistant: example_night",
            "A run that started at 2026-11-16 06:00:00 UTC stopped with an error: Synthetic error",
            hard_rule=False,
        )
    ]


def test_a_script_error_has_its_own_key_and_words() -> None:
    [found] = run_errors(
        [trace("script", "example_scene", "run0004", "error", timestamp=started(6))],
        domain="script",
        after_ms=ms(5),
    )
    assert found.key == "script_error:example_scene"
    assert found.title == "A script failed in Home Assistant: example_scene"


@pytest.mark.parametrize("at", [ms(6), ms(7)])
def test_an_error_run_at_or_before_the_last_pass_is_not_raised_again(at: int) -> None:
    traces = [trace("automation", "example_night", "run0002", "error", timestamp=started(6))]
    assert run_errors(traces, domain="automation", after_ms=at) == []


@pytest.mark.parametrize("execution", ["finished", "failed_conditions", "aborted", None])
def test_only_an_error_is_a_failure(execution: str | None) -> None:
    traces = [trace("automation", "example_night", "run0002", execution, timestamp=started(6))]
    assert run_errors(traces, domain="automation", after_ms=ms(5)) == []


def test_several_error_runs_of_one_automation_are_one_observation_about_the_newest() -> None:
    [found] = run_errors(
        [
            trace("automation", "example_night", "run0002", "error", timestamp=started(6)),
            trace(
                "automation",
                "example_night",
                "run0005",
                "error",
                timestamp=started(7),
                error="A later error",
            ),
        ],
        domain="automation",
        after_ms=ms(5),
    )
    assert found.detail.endswith("07:00:00 UTC stopped with an error: A later error")


def test_traces_of_the_other_domain_are_left_out() -> None:
    traces = [trace("script", "example_scene", "run0004", "error", timestamp=started(6))]
    assert run_errors(traces, domain="automation", after_ms=ms(5)) == []


@pytest.mark.parametrize(
    "timestamp",
    [None, "2026-11-16", {"start": "not a time"}, {"start": "2026-11-16T06:00:00"}, {"start": 3}],
)
def test_a_run_without_a_readable_start_is_left_out(timestamp: Any) -> None:
    traces = [trace("automation", "example_night", "run0002", "error", timestamp=timestamp)]
    assert run_errors(traces, domain="automation", after_ms=ms(5)) == []


def test_the_newest_start_counts_only_runs_that_have_ended() -> None:
    traces = [
        trace("automation", "a", "run1", "finished", timestamp=started(6)),
        trace("automation", "b", "run2", "error", timestamp=started(7)),
        # Still going: an error at its end is still to come, and must stay after the mark.
        trace("automation", "c", "run3", None, timestamp=started(8)),
        trace("script", "d", "run4", "finished", timestamp=started(9)),
        "not a trace",
    ]
    assert newest_start_ms(traces, domain="automation") == ms(7)
    assert newest_start_ms(traces, domain="script") == ms(9)
    assert newest_start_ms([], domain="script") is None
