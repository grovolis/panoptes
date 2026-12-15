from datetime import UTC, datetime
from typing import Any

import pytest

from fakes.home_assistant import config_entry, device, entity, label, repair, state, trace
from panoptes.pipeline.observations import Observation
from panoptes.sources.ha_health import (
    GROUP_AFTER,
    OFFLINE_CAP,
    integrations,
    offline_devices,
    repairs,
    run_errors,
    run_names,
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


# --- devices that share a name -------------------------------------------------------------------

PLUG = "A device is offline in Home Assistant: Kitchen Plug"
PLUG_ENTRIES = [
    config_entry("e1", "plug_cloud", "Plug Cloud"),
    config_entry("e2", "plug_local", "Plug Local"),
]


def plug_titles(
    devices: list[Any], entries: list[Any], *, online: tuple[str, ...] = ()
) -> list[str]:
    """The titles of the devices that are offline, each with one entity of its own that is
    unavailable unless its id is in `online`."""
    entities = [entity(f"sensor.{d['id']}", d["id"]) for d in devices]
    states = [
        state(f"sensor.{d['id']}", "on" if d["id"] in online else "unavailable") for d in devices
    ]
    return [
        found.title
        for found in offline_devices(
            devices, entities, states, LABELS, label="expected_offline", entries=entries
        )
    ]


def test_shared_name_adds_integration() -> None:
    assert plug_titles(
        [device("dead", "Kitchen Plug", ["e1"]), device("live", "Kitchen Plug", ["e2"])],
        PLUG_ENTRIES,
        online=("live",),
    ) == [f"{PLUG} (Plug Cloud)"]


def test_the_key_of_a_device_that_shares_a_name_is_unchanged() -> None:
    found = offline_devices(
        [device("dead", "Kitchen Plug", ["e1"]), device("live", "Kitchen Plug", ["e2"])],
        [entity("sensor.dead", "dead")],
        [state("sensor.dead", "unavailable")],
        LABELS,
        label="expected_offline",
        entries=PLUG_ENTRIES,
    )
    assert keys(found) == ["device_offline:dead"]


def test_unique_name_adds_nothing() -> None:
    assert plug_titles([device("dead", "Kitchen Plug", ["e1"])], PLUG_ENTRIES) == [PLUG]


def test_shared_name_same_integration_adds_nothing() -> None:
    assert plug_titles(
        [device("dead", "Kitchen Plug", ["e1"]), device("live", "Kitchen Plug", ["e1"])],
        PLUG_ENTRIES,
        online=("live",),
    ) == [PLUG]


def test_shared_name_without_entry_title() -> None:
    # The offline device's entry is not in the registry's answer, and one has no entry at all.
    assert plug_titles(
        [device("dead", "Kitchen Plug", ["gone"]), device("live", "Kitchen Plug", ["e2"])],
        PLUG_ENTRIES,
        online=("live",),
    ) == [PLUG]
    assert plug_titles(
        [device("dead", "Kitchen Plug", []), device("live", "Kitchen Plug", ["e2"])],
        PLUG_ENTRIES,
        online=("live",),
    ) == [PLUG]


def test_shared_name_with_a_twin_that_has_no_entry_still_adds_the_integration() -> None:
    assert plug_titles(
        [device("dead", "Kitchen Plug", ["e1"]), device("live", "Kitchen Plug", [])],
        PLUG_ENTRIES,
        online=("live",),
    ) == [f"{PLUG} (Plug Cloud)"]


def test_three_of_one_name_in_two_integrations() -> None:
    entries = [config_entry("e1", "plug_cloud", "Plug Cloud" + "x" * 500), PLUG_ENTRIES[1]]
    titles = plug_titles(
        [
            device("a", "Kitchen Plug", ["e1"]),
            device("b", "Kitchen Plug", ["e2"]),
            device("c", "Kitchen Plug", ["e2"]),
        ],
        entries,
    )
    assert len(titles) == 3
    assert titles[0].startswith(f"{PLUG} (Plug Cloud")
    assert titles[1] == titles[2] == f"{PLUG} (Plug Local)"
    # The integration's title is bounded, and the title whole ends with its bracket.
    name_part = titles[0].removeprefix("A device is offline in Home Assistant: ")
    assert len(name_part.encode()) <= 200
    assert name_part.endswith(")")


def test_a_long_name_and_a_long_integration_stay_within_the_bound() -> None:
    entries = [config_entry("e1", "plug_cloud", "Plug Cloud" + "x" * 500), PLUG_ENTRIES[1]]
    long_name = "Kitchen Plug " + "é" * 500
    titles = plug_titles(
        [device("a", long_name, ["e1"]), device("b", long_name, ["e2"])],
        entries,
    )
    assert len(titles) == 2
    for title in titles:
        name_part = title.removeprefix("A device is offline in Home Assistant: ")
        assert len(name_part.encode()) <= 200
        assert name_part.endswith(")")
        assert name_part.startswith("Kitchen Plug ")


def test_a_shared_name_is_the_one_shown_so_the_owners_name_counts() -> None:
    devices = [
        device("dead", "Plug", ["e1"], name_by_user="Kitchen Plug"),
        device("live", "Kitchen Plug", ["e2"]),
        device("other", "Plug", ["e2"]),
    ]
    assert plug_titles(devices, PLUG_ENTRIES, online=("live", "other")) == [f"{PLUG} (Plug Cloud)"]


def test_a_device_given_another_name_by_its_owner_does_not_share_the_integrations() -> None:
    devices = [
        device("dead", "Kitchen Plug", ["e1"], name_by_user="Hall Plug"),
        device("live", "Kitchen Plug", ["e2"]),
    ]
    assert plug_titles(devices, PLUG_ENTRIES, online=("live",)) == [
        "A device is offline in Home Assistant: Hall Plug"
    ]


def test_a_disabled_device_does_not_share_the_name() -> None:
    assert plug_titles(
        [
            device("dead", "Kitchen Plug", ["e1"]),
            device("live", "Kitchen Plug", ["e2"], disabled_by="user"),
        ],
        PLUG_ENTRIES,
        online=("live",),
    ) == [PLUG]


def test_a_grouped_observation_keeps_its_wording() -> None:
    devices, entities, states = many_offline(11, "e1")
    devices.append(device("live", "Example sensor 0", ["e2"]))
    [found] = offline_devices(
        devices, entities, states, LABELS, label="expected_offline", entries=PLUG_ENTRIES
    )
    assert found.title == "Many devices of an integration are offline in Home Assistant: Plug Cloud"


# --- devices of a failed or broken integration ---------------------------------------------------


def many_offline(count: int, entry_id: str, *, prefix: str = "device") -> tuple[list[Any], ...]:
    devices = [device(f"{prefix}{n:04d}", f"Example sensor {n}", [entry_id]) for n in range(count)]
    entities = [entity(f"sensor.{prefix}_{n}", f"{prefix}{n:04d}") for n in range(count)]
    states = [state(f"sensor.{prefix}_{n}", "unavailable") for n in range(count)]
    return devices, entities, states


def test_the_devices_of_a_failed_integration_are_left_to_its_own_observation() -> None:
    entries = [config_entry("entry0003", "example_zigbee", "Example coordinator", "setup_retry")]
    devices, entities, states = many_offline(50, "entry0003")
    assert keys(integrations(entries)) == ["integration:entry0003"]
    found = offline_devices(
        devices, entities, states, LABELS, label="expected_offline", entries=entries
    )
    assert found == []


def test_a_device_in_a_failed_entry_and_another_is_left_out() -> None:
    entries = [
        config_entry("entry0001", "example_bridge", "Bridge"),
        config_entry("entry0002", "example_cloud", "Cloud", "setup_error"),
    ]
    devices = [device("device0001", "Example lamp", ["entry0001", "entry0002"])]
    entities = [entity("light.a", "device0001")]
    states = [state("light.a", "unavailable")]
    assert offline_devices(devices, entities, states, [], label="x", entries=entries) == []


def test_more_devices_of_one_entry_offline_than_the_limit_are_one_observation() -> None:
    entries = [config_entry("entry0001", "example_mqtt", "Example bridge")]
    devices, entities, states = many_offline(30, "entry0001")
    [found] = offline_devices(
        devices, entities, states, LABELS, label="expected_offline", entries=entries
    )
    assert found.key == "devices_offline:entry0001"
    # The title is kept from the first pass that raises it, so the count is in the detail.
    assert found.title == (
        "Many devices of an integration are offline in Home Assistant: Example bridge"
    )
    assert not found.hard_rule
    shown = "; ".join(f"Example sensor {n}" for n in range(GROUP_AFTER))
    assert found.detail == (
        "30 of its devices are offline: every entity in use of each of them is unavailable. "
        f"Among them: {shown}; and 20 more."
    )


def test_up_to_the_limit_the_devices_of_one_entry_are_each_their_own() -> None:
    entries = [config_entry("entry0001", "example_mqtt", "Example bridge")]
    devices, entities, states = many_offline(GROUP_AFTER, "entry0001")
    found = offline_devices(
        devices, entities, states, LABELS, label="expected_offline", entries=entries
    )
    assert len(found) == GROUP_AFTER
    assert {o.key.split(":")[0] for o in found} == {"device_offline"}
    three, entities, states = many_offline(3, "entry0001")
    assert keys(offline_devices(three, entities, states, [], label="x", entries=entries)) == [
        "device_offline:device0000",
        "device_offline:device0001",
        "device_offline:device0002",
    ]


def test_a_device_in_several_entries_counts_under_its_first() -> None:
    devices, entities, states = many_offline(12, "entry0001")
    devices[0]["config_entries"] = ["entry0002", "entry0001"]
    found = offline_devices(devices, entities, states, [], label="x")
    assert sorted(keys(found)) == ["device_offline:device0000", "devices_offline:entry0001"]
    # An entry the registry does not hold is named by its id.
    assert next(o for o in found if o.key.startswith("devices")).title == (
        "Many devices of an integration are offline in Home Assistant: entry0001"
    )


def test_devices_without_an_entry_are_never_grouped() -> None:
    devices, entities, states = many_offline(12, "entry0001")
    for record in devices:
        record["config_entries"] = []
    assert len(offline_devices(devices, entities, states, [], label="x")) == 12


def test_more_offline_observations_than_the_cap_are_one_for_every_device() -> None:
    devices, entities, states = [], [], []
    for n in range(40):
        one, its_entities, its_states = many_offline(1, f"entry{n:04d}", prefix=f"d{n:02d}x")
        devices += one
        entities += its_entities
        states += its_states
    [found] = offline_devices(devices, entities, states, [], label="x")
    assert found.key == "devices_offline:all"
    assert found.title == "Many devices are offline in Home Assistant"
    assert not found.hard_rule
    shown = "; ".join("Example sensor 0" for _ in range(10))
    assert found.detail == (
        "40 devices are offline: every entity in use of each of them is unavailable. "
        f"Among them: {shown}; and 30 more."
    )


def test_a_group_counts_once_towards_the_cap_and_all_its_devices_in_the_count() -> None:
    devices, entities, states = many_offline(30, "entry0001")
    for n in range(OFFLINE_CAP - 1):
        one, its_entities, its_states = many_offline(1, f"entry{n + 2:04d}", prefix=f"d{n:02d}x")
        devices += one
        entities += its_entities
        states += its_states
    found = offline_devices(devices, entities, states, [], label="x")
    assert len(found) == OFFLINE_CAP
    one, its_entities, its_states = many_offline(1, "entry0999", prefix="last")
    [capped] = offline_devices(
        devices + one, entities + its_entities, states + its_states, [], label="x"
    )
    assert capped.key == "devices_offline:all"
    assert capped.detail.startswith(f"{30 + OFFLINE_CAP} devices are offline:")


# --- automation and script errors ----------------------------------------------------------------


def errors(traces: list[Any], domain: str = "automation", **kwargs: Any) -> list[Observation]:
    found, _ = run_errors(traces, domain=domain, **{"after_ms": ms(5), **kwargs})
    return found


def test_a_failed_run_is_an_event_not_a_state_that_lasts() -> None:
    failed = trace("automation", "example_night", "run0002", "error", timestamp=started(6))
    [found] = errors([failed])
    assert found.lasting is False


def test_an_error_run_after_the_cut_off_is_raised() -> None:
    found, runs = run_errors(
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
    assert runs == [(ms(6), "run0002")]


def test_a_script_error_has_its_own_key_and_words() -> None:
    [found] = errors(
        [trace("script", "example_scene", "run0004", "error", timestamp=started(6))],
        domain="script",
    )
    assert found.key == "script_error:example_scene"
    assert found.title == "A script failed in Home Assistant: example_scene"


@pytest.mark.parametrize("at", [ms(6), ms(7)])
def test_an_error_run_at_or_before_the_cut_off_is_not_raised(at: int) -> None:
    traces = [trace("automation", "example_night", "run0002", "error", timestamp=started(6))]
    assert errors(traces, after_ms=at) == []


def test_a_run_already_reported_is_not_raised_again() -> None:
    traces = [
        trace("automation", "example_night", "run0002", "error", timestamp=started(6)),
        trace("automation", "example_night", "run0003", "error", timestamp=started(7)),
    ]
    found, runs = run_errors(traces, domain="automation", after_ms=ms(5), reported={"run0003"})
    assert runs == [(ms(6), "run0002")]
    assert found[0].detail.startswith("A run that started at 2026-11-16 06:00:00 UTC")
    assert errors(traces, reported={"run0002", "run0003"}) == []


@pytest.mark.parametrize("execution", ["finished", "failed_conditions", "aborted", None])
def test_only_an_error_is_a_failure(execution: str | None) -> None:
    traces = [trace("automation", "example_night", "run0002", execution, timestamp=started(6))]
    assert errors(traces) == []


def test_several_error_runs_of_one_automation_are_one_observation_about_the_newest() -> None:
    found, runs = run_errors(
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
    [one] = found
    assert one.detail.endswith("07:00:00 UTC stopped with an error: A later error")
    assert sorted(runs) == [(ms(6), "run0002"), (ms(7), "run0005")]


def test_traces_of_the_other_domain_are_left_out() -> None:
    traces = [trace("script", "example_scene", "run0004", "error", timestamp=started(6))]
    assert errors(traces) == []


@pytest.mark.parametrize(
    "timestamp",
    [None, "2026-11-16", {"start": "not a time"}, {"start": "2026-11-16T06:00:00"}, {"start": 3}],
)
def test_a_run_without_a_readable_start_is_left_out(timestamp: Any) -> None:
    traces = [trace("automation", "example_night", "run0002", "error", timestamp=timestamp)]
    assert errors(traces) == []


def test_a_run_without_a_run_id_is_left_out() -> None:
    traces = [trace("automation", "example_night", "", "error", timestamp=started(6))]
    assert errors(traces) == []


def test_a_run_is_named_by_its_friendly_name() -> None:
    states = [
        state(
            "automation.night_lights",
            "on",
            attributes={"id": "1700000000001", "friendly_name": "Night\nlights"},
        ),
        state("automation.other", "on", attributes={"id": "1700000000002"}),
        state("script.example_scene", "off", attributes={"friendly_name": "Evening scene"}),
        state("light.lamp", "on", attributes={"id": "1700000000003", "friendly_name": "Lamp"}),
        "not a state",
    ]
    assert run_names(states, domain="automation") == {"1700000000001": "Night lights"}
    assert run_names(states, domain="script") == {"example_scene": "Evening scene"}
    traces = [
        trace("automation", "1700000000001", "run1", "error", timestamp=started(6)),
        trace("automation", "1700000000002", "run2", "error", timestamp=started(6)),
    ]
    names = run_names(states, domain="automation")
    assert sorted(o.title for o in errors(traces, names=names)) == [
        "An automation failed in Home Assistant: 1700000000002",
        "An automation failed in Home Assistant: Night lights",
    ]
