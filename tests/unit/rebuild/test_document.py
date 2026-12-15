import copy
import dataclasses
from datetime import date
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from panoptes.api.sources import URL_WATCHED
from panoptes.api.routines import NAME as ROUTINE_NAME
from panoptes.api.routines import NAME_LOOKS_PRIVATE as ROUTINE_NAME_PRIVATE
from panoptes.pipeline.patterns import UNREADABLE
from panoptes.pipeline.routines import Schedule
from panoptes.rebuild.document import (
    DEPENDENCY_TWICE,
    FACT_PLACE,
    FORMAT,
    FORMAT_NUMBER,
    MANY_FACTS,
    MAX_DEPTH,
    MAX_FILE_BYTES,
    MAX_PROBLEMS,
    NEWER_FORMAT,
    NO_ALIASES,
    NOT_A_CONFIGURATION,
    NOT_USED_HERE,
    QUIET_DAYS,
    QUIET_MINUTES,
    QUIET_START,
    ROUTINE_AT,
    ROUTINE_CLOCK,
    ROUTINE_DAYS,
    ROUTINE_EVERY,
    ROUTINE_OFFSET,
    ROUTINE_ON_MISS,
    ROUTINE_ONE,
    ROUTINE_TOLERANCE,
    ROUTINE_USUAL,
    SAME_HOST,
    STREAM_KEY,
    TOO_LARGE_FILE,
    UNKNOWN_HOST,
    ChannelEntry,
    DependencyEntry,
    Document,
    DocumentRefused,
    FactEntry,
    HostEntry,
    Problem,
    QuietEntry,
    RoutineEntry,
    RuleEntry,
    StreamEntry,
    read_document,
    write_document,
)
from panoptes.rebuild.export import routine_entry
from panoptes.rebuild.restore import _held as restore_held
from panoptes.store import facts as fact_store
from panoptes.store.model import ModelSettings
from panoptes.store.notify import NotificationSettings
from panoptes.store.routines import held

A_TOKEN = "ghp_" + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJ"
AN_ADDRESS = "json://someone:hunter2hunter2@hooks.example.test/path"


def sample() -> Document:
    model = ModelSettings().model_dump(mode="json")
    return Document(
        pipeline={"interval_seconds": 300, "ha_expected_offline_label": "away"},
        model=model,
        notifications=NotificationSettings(alerts_per_hour=6).model_dump(),
        hosts=(
            HostEntry("docker_local", "Office NAS", True, "Office", None, None, None),
            HostEntry(
                "docker_agent",
                "Kitchen Pi",
                False,
                "Home",
                "192.0.2.10",
                7267,
                None,
                (QuietEntry(("mon", "tue", "wed", "thu", "fri", "sat", "sun"), "03:00", 60),),
            ),
            HostEntry("docker_agent", "Waiting", True, None, None, 7267, None),
            HostEntry(
                "home_assistant",
                "Home Assistant",
                True,
                "Home",
                None,
                None,
                "https://ha.example.test",
            ),
        ),
        streams=(
            StreamEntry(
                "Kitchen Pi",
                "grafana",
                "digest",
                (QuietEntry(("sun",), "01:30", 120), QuietEntry(("tue", "fri"), "23:45", 1440)),
            ),
            StreamEntry("Office NAS", "db", None),
        ),
        channels=(
            ChannelEntry("Phone", "pushover", True, False, True, True),
            ChannelEntry("Mail", "email", False, True, False, False),
        ),
        rules=(
            RuleEntry("stream", "Kitchen Pi", "watchtower", "", "noisy"),
            RuleEntry("regex", None, None, r"tick \d+", None),
            RuleEntry("regex", "Office NAS", "db", r"vacuum", "ok"),
            RuleEntry("title", "Office NAS", "backup", "[<ts> INFO] tick <num>", "kept"),
        ),
        heartbeat=True,
    )


def written(doc: Document | None = None) -> str:
    return write_document(doc or sample(), exported=date(2026, 11, 30), version="0.1.0.dev")


def mapping(doc: Document | None = None) -> dict[str, object]:
    loaded = yaml.safe_load(written(doc))
    assert isinstance(loaded, dict)
    return loaded


def refused(text: str) -> tuple[Problem, ...]:
    with pytest.raises(DocumentRefused) as caught:
        read_document(text)
    return caught.value.problems


def places(text: str) -> list[str]:
    return [problem.place for problem in refused(text)]


def dump(data: object) -> str:
    return yaml.safe_dump(data, sort_keys=False)


def test_round_trip() -> None:
    text = written()
    assert text.startswith(
        "# Panoptes configuration, exported 2026-11-30 from version 0.1.0.dev.\n"
        "# It holds no password, key, token or address of a channel: you type those again "
        "after restoring.\n"
    )
    assert read_document(text) == sample()


def test_quiet_hours_are_written_only_where_there_are_some() -> None:
    data: Any = mapping()
    assert [h.get("quiet_hours") for h in data["hosts"]] == [
        None,
        [
            {
                "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                "start": "03:00",
                "minutes": 60,
            }
        ],
        None,
        None,
    ]
    assert [s.get("quiet_hours") for s in data["streams"]] == [
        [
            {"days": ["sun"], "start": "01:30", "minutes": 120},
            {"days": ["tue", "fri"], "start": "23:45", "minutes": 1440},
        ],
        None,
    ]


def test_days_are_read_in_the_order_of_the_week() -> None:
    data = copy.deepcopy(mapping())
    data["streams"][0]["quiet_hours"] = [{"days": ["sat", "mon"], "start": "00:00", "minutes": 15}]  # type: ignore[index]
    held = read_document(dump(data)).streams[0].quiet_hours
    assert held == (QuietEntry(("mon", "sat"), "00:00", 15),)


def test_the_file_is_in_the_fixed_order() -> None:
    assert list(mapping()) == [
        "format",
        "settings",
        "hosts",
        "streams",
        "channels",
        "ignore_rules",
        "heartbeat",
    ]
    assert list(mapping()["settings"]) == ["pipeline", "model", "notifications"]  # type: ignore[call-overload]
    assert mapping()["format"] == FORMAT
    assert mapping()["heartbeat"] is True


def test_an_empty_document_is_written_with_empty_lists_and_read_back() -> None:
    empty = Document({}, {}, {}, (), (), (), (), False)
    text = written(empty)
    assert "hosts: []" in text and "ignore_rules: []" in text and "heartbeat: false" in text
    assert read_document(text).hosts == ()


def test_missing_sections_read_as_none() -> None:
    doc = read_document("format: 1\n")
    assert doc.hosts == () and doc.heartbeat is False and doc.pipeline == {}


def test_newer_format_refused() -> None:
    assert refused("format: 2\n") == (Problem("format", NEWER_FORMAT.format(found=2, known=1)),)


def test_a_huge_hex_format_is_refused_not_raised() -> None:
    assert refused("format: 0x" + "f" * 100_000 + "\n") == (Problem("format", FORMAT_NUMBER),)


def test_a_very_long_decimal_format_is_not_repeated() -> None:
    digits = "9" * 4_000
    problems = refused(f"format: {digits}\n")
    assert problems == (Problem("format", FORMAT_NUMBER),)
    assert digits not in str(problems)


def test_a_newer_format_just_inside_the_bound_is_named() -> None:
    assert refused("format: 10000\n") == (
        Problem("format", NEWER_FORMAT.format(found=10_000, known=1)),
    )


@pytest.mark.parametrize("value", ["'1'", "true", "0", "1.5", "null"])
def test_format_must_be_a_whole_number(value: str) -> None:
    assert places(f"format: {value}\n") == ["format"]


@pytest.mark.parametrize("text", ["- a\n- b\n", "just text\n", "", "42\n"])
def test_not_a_mapping(text: str) -> None:
    assert refused(text) == (Problem("file", NOT_A_CONFIGURATION),)


def test_unknown_top_level_key() -> None:
    data = mapping()
    data["surprise"] = 1
    assert refused(dump(data)) == (Problem("file", NOT_A_CONFIGURATION),)


def test_not_yaml() -> None:
    assert refused("format: [1\n  : }{") == (Problem("file", NOT_A_CONFIGURATION),)


def test_alias_bomb_refused_before_loading() -> None:
    bomb = "format: 1\nlol: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"l{n}: &{chr(98 + n)} [*{chr(97 + n)}, *{chr(97 + n)}, *{chr(97 + n)}]\n" for n in range(8)
    )
    with (
        patch.object(yaml, "safe_load", side_effect=AssertionError("loaded")),
        patch.object(yaml, "load", side_effect=AssertionError("loaded")),
    ):
        assert refused(bomb) == (Problem("file", NO_ALIASES),)


def test_a_bare_anchor_is_refused_too() -> None:
    assert refused("format: &one 1\n") == (Problem("file", NO_ALIASES),)


def test_python_tag_refused() -> None:
    text = 'format: 1\nhosts: !!python/object/apply:os.system ["true"]\n'
    assert refused(text) == (Problem("file", NOT_A_CONFIGURATION),)


def test_other_tags_refused() -> None:
    assert refused("format: 1\nheartbeat: !!set {a}\n") == (Problem("file", NOT_A_CONFIGURATION),)


def test_a_date_or_other_unusual_value_is_refused() -> None:
    assert refused("format: 1\nheartbeat: 2026-11-30\n") == (Problem("file", NOT_A_CONFIGURATION),)


def test_too_deep() -> None:
    deep = "format: 1\nsettings: " + "[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1) + "\n"
    assert refused(deep) == (Problem("file", NOT_A_CONFIGURATION),)


def test_far_too_deep_does_not_overflow_the_stack() -> None:
    deep = "format: 1\nx: " + "[" * 50_000 + "]" * 50_000 + "\n"
    assert refused(deep) == (Problem("file", NOT_A_CONFIGURATION),)


def test_the_deepest_allowed_nesting_is_read() -> None:
    # The mapping at the top is the first level.
    inner = "[" * (MAX_DEPTH - 2) + "]" * (MAX_DEPTH - 2)
    assert places(f"format: 1\nx: {inner}\n") == ["file"]  # deep enough, but an unknown key


def test_too_large() -> None:
    text = "format: 1\n# " + "x" * MAX_FILE_BYTES
    assert refused(text) == (Problem("file", TOO_LARGE_FILE),)


def test_the_size_is_in_bytes_not_characters() -> None:
    text = "format: 1\n# " + "é" * (MAX_FILE_BYTES // 2)
    assert refused(text) == (Problem("file", TOO_LARGE_FILE),)


def test_duplicate_keys_refused() -> None:
    assert refused("format: 1\nheartbeat: true\nheartbeat: false\n") == (
        Problem("file", NOT_A_CONFIGURATION),
    )


def test_duplicate_host_names() -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts[2]["name"] = hosts[0]["name"]
    assert places(dump(data)) == ["hosts[2].name"]


def test_two_home_assistants() -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts.append({**hosts[3], "name": "Cabin", "url": "http://cabin.example.test:8123"})
    document = read_document(dump(data))
    assert [h.name for h in document.hosts if h.kind == "home_assistant"] == [
        "Home Assistant",
        "Cabin",
    ]


def test_two_home_assistants_at_one_address() -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts.append({**hosts[3], "name": "Cabin", "url": "HTTPS://HA.example.test/"})
    assert [(p.place, p.sentence) for p in refused(dump(data))] == [("hosts[4].url", URL_WATCHED)]


def test_two_local_dockers() -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts.append({**hosts[0], "name": "Second"})
    assert places(dump(data)) == ["hosts[4]"]


def test_secret_in_wrong_field_not_echoed() -> None:
    data = mapping()
    hosts, channels = data["hosts"], data["channels"]
    assert isinstance(hosts, list) and isinstance(channels, list)
    hosts[2]["name"] = A_TOKEN
    channels[0]["name"] = AN_ADDRESS
    with pytest.raises(DocumentRefused) as caught:
        read_document(dump(data))
    found = [problem.place for problem in caught.value.problems]
    assert found == ["hosts[2].name", "channels[0].name"]
    shown = (
        repr(caught.value)
        + str(caught.value)
        + "".join(str(problem) + repr(problem) for problem in caught.value.problems)
    )
    for secret in (A_TOKEN, AN_ADDRESS, "hunter2hunter2"):
        assert secret not in shown
    assert not caught.value.args


def test_a_secret_as_a_key_is_not_echoed() -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts[0][A_TOKEN] = "x"
    settings = data["settings"]
    assert isinstance(settings, dict)
    settings["pipeline"][A_TOKEN] = 1
    settings["model"][A_TOKEN] = 1
    settings["model"]["triage"][A_TOKEN] = 1
    settings["notifications"][A_TOKEN] = 1
    problems = refused(dump(data))
    for problem in problems:
        assert A_TOKEN not in str(problem) and A_TOKEN not in problem.place
    assert len(problems) >= 5
    assert refused(f"format: 1\n{A_TOKEN}: 1\n") == (Problem("file", NOT_A_CONFIGURATION),)


def test_a_secret_in_a_model_name_or_note_is_refused_without_echo() -> None:
    data = mapping()
    settings = data["settings"]
    assert isinstance(settings, dict)
    settings["model"]["triage"]["model"] = A_TOKEN
    settings["model"]["about_setup"] = f"my token {A_TOKEN}"
    problems = refused(dump(data))
    assert [p.place for p in problems] == [
        "settings.model.triage.model",
        "settings.model.about_setup",
    ]
    assert A_TOKEN not in "".join(p.sentence for p in problems)


def test_bad_regex_named_by_place() -> None:
    data = mapping()
    rules = data["ignore_rules"]
    assert isinstance(rules, list)
    rules[1]["value"] = "(unclosed"
    assert refused(dump(data)) == (Problem("ignore_rules[1].value", UNREADABLE),)


def test_problems_capped_at_50() -> None:
    data = mapping()
    data["hosts"] = [
        {"kind": "docker_agent", "name": f"Host {n}", "enabled": True, "port": 0}
        for n in range(200)
    ]
    problems = refused(dump(data))
    assert len(problems) == MAX_PROBLEMS == 50


def test_every_problem_is_collected_before_raising() -> None:
    data = mapping()
    hosts, channels, settings = data["hosts"], data["channels"], data["settings"]
    assert isinstance(hosts, list) and isinstance(channels, list) and isinstance(settings, dict)
    hosts[1]["port"] = 70_000
    channels[1]["kind"] = "carrier-pigeon"
    settings["pipeline"]["interval_seconds"] = -5
    data["heartbeat"] = "yes"
    assert sorted(places(dump(data))) == sorted(
        [
            "hosts[1].port",
            "channels[1].kind",
            "settings.pipeline.interval_seconds",
            "heartbeat",
        ]
    )


@pytest.mark.parametrize(
    ("edit", "place"),
    [
        (lambda d: d["hosts"][1].update(port=True), "hosts[1].port"),
        (lambda d: d["hosts"][1].update(address="http://192.0.2.10"), "hosts[1].address"),
        (lambda d: d["hosts"][1].update(address="192.0.2.10:7267"), "hosts[1].address"),
        (lambda d: d["hosts"][1].update(url="https://x.example.test"), "hosts[1]"),
        (lambda d: d["hosts"][3].update(url="ftp://ha.example.test"), "hosts[3].url"),
        (lambda d: d["hosts"][3].update(url="https://u:p@ha.example.test"), "hosts[3].url"),
        (lambda d: d["hosts"][3].update(url="https://ha.example.test/path"), "hosts[3].url"),
        (lambda d: d["hosts"][3].pop("url"), "hosts[3].url"),
        (lambda d: d["hosts"][3].update(port=7267), "hosts[3]"),
        (lambda d: d["hosts"][0].update(address="192.0.2.1"), "hosts[0]"),
        (lambda d: d["hosts"][1].pop("port"), "hosts[1].port"),
        (lambda d: d["hosts"][1].update(network="x" * 61), "hosts[1].network"),
        (lambda d: d["hosts"][1].update(network=A_TOKEN), "hosts[1].network"),
        (lambda d: d["hosts"][1].update(enabled="yes"), "hosts[1].enabled"),
        (lambda d: d["hosts"][1].update(kind="podman"), "hosts[1].kind"),
        (lambda d: d["hosts"][2].update(name=""), "hosts[2].name"),
        (lambda d: d["hosts"].append("a string"), "hosts[4]"),
        (lambda d: d.update(hosts={"a": 1}, streams=[], ignore_rules=[]), "hosts"),
        (lambda d: d["streams"][0].update(host="Nobody"), "streams[0].host"),
        (lambda d: d["streams"][0].update(key=""), "streams[0].key"),
        (lambda d: d["streams"][0].update(key="x" * 201), "streams[0].key"),
        (lambda d: d["streams"][0].update(pin="loud"), "streams[0].pin"),
        (lambda d: d["streams"][1].update(key="grafana", host="Kitchen Pi"), "streams[1]"),
        (lambda d: d["channels"][1].update(name="Phone"), "channels[1].name"),
        (lambda d: d["channels"][1].update(alerts="no"), "channels[1].alerts"),
        (
            lambda d: d["channels"][0].update(alerts=False, digest=False, notices=False),
            "channels[0].assignment",
        ),
        (lambda d: d["channels"][0].update(address="x"), "channels[0]"),
        (lambda d: d["ignore_rules"][0].update(host="Nobody"), "ignore_rules[0].host"),
        (lambda d: d["ignore_rules"][0].update(stream=None), "ignore_rules[0].stream"),
        (lambda d: d["ignore_rules"][0].update(note="n" * 301), "ignore_rules[0].note"),
        (lambda d: d["ignore_rules"][1].update(host="Office NAS"), "ignore_rules[1]"),
        (lambda d: d["ignore_rules"][1].update(value="a" * 301), "ignore_rules[1].value"),
        (lambda d: d["ignore_rules"][1].update(value=""), "ignore_rules[1].value"),
        (lambda d: d["ignore_rules"][3].update(value=""), "ignore_rules[3].value"),
        (lambda d: d["ignore_rules"][3].update(value="t" * 2001), "ignore_rules[3].value"),
        (lambda d: d["ignore_rules"][3].update(value="a\nb"), "ignore_rules[3].value"),
        (lambda d: d["ignore_rules"][3].update(host=None), "ignore_rules[3].host"),
        (lambda d: d["ignore_rules"][0].update(kind="glob"), "ignore_rules[0].kind"),
        (lambda d: d["ignore_rules"][0].update(value="x"), "ignore_rules[0].value"),
        (
            lambda d: d["settings"]["notifications"].update(digest_time="25:00"),
            "settings.notifications.digest_time",
        ),
        (lambda d: d["settings"]["notifications"].update(extra=1), "settings.notifications"),
        (lambda d: d["settings"]["model"].update(privacy="loose"), "settings.model.privacy"),
        (
            lambda d: d["settings"]["model"]["triage"].update(preset="nowhere"),
            "settings.model.triage.preset",
        ),
        (
            lambda d: d["settings"]["pipeline"].update(interval_seconds="five"),
            "settings.pipeline.interval_seconds",
        ),
        (lambda d: d["settings"]["pipeline"].update(no_such_thing=1), "settings.pipeline"),
        (lambda d: d["settings"].update(model=[]), "settings.model"),
        (lambda d: d.update(settings=[]), "settings"),
        (lambda d: d.update(heartbeat=1), "heartbeat"),
    ],
)
def test_each_check_names_its_place(edit, place: str) -> None:  # type: ignore[no-untyped-def]
    data = copy.deepcopy(mapping())
    edit(data)
    assert places(dump(data)) == [place]


def _hours() -> dict[str, object]:
    return {"days": ["sun"], "start": "01:30", "minutes": 120}


@pytest.mark.parametrize(
    ("edit", "place", "sentence"),
    [
        (lambda h: h.update(start="25:00"), "start", QUIET_START),
        (lambda h: h.update(start="1:30"), "start", QUIET_START),
        (lambda h: h.update(start="01:60"), "start", QUIET_START),
        (lambda h: h.update(start="01:30:00"), "start", QUIET_START),
        (lambda h: h.update(start=130), "start", QUIET_START),
        (lambda h: h.pop("start"), "start", QUIET_START),
        (lambda h: h.update(minutes=5), "minutes", QUIET_MINUTES),
        (lambda h: h.update(minutes=14), "minutes", QUIET_MINUTES),
        (lambda h: h.update(minutes=1441), "minutes", QUIET_MINUTES),
        (lambda h: h.update(minutes=True), "minutes", QUIET_MINUTES),
        (lambda h: h.update(minutes=60.5), "minutes", QUIET_MINUTES),
        (lambda h: h.update(minutes="60"), "minutes", QUIET_MINUTES),
        (lambda h: h.pop("minutes"), "minutes", QUIET_MINUTES),
        (lambda h: h.update(days=["funday"]), "days", QUIET_DAYS),
        (lambda h: h.update(days=["Sun"]), "days", QUIET_DAYS),
        (lambda h: h.update(days=["sun", "sun"]), "days", QUIET_DAYS),
        (lambda h: h.update(days=[]), "days", QUIET_DAYS),
        (lambda h: h.update(days="sun"), "days", QUIET_DAYS),
        (lambda h: h.update(days=[1]), "days", QUIET_DAYS),
        (lambda h: h.pop("days"), "days", QUIET_DAYS),
        (lambda h: h.update(origin="owner"), "", NOT_USED_HERE),
    ],
)
@pytest.mark.parametrize("under", ["hosts[1]", "streams[0]"])
def test_bad_quiet_hours_are_refused_by_place(edit, place: str, sentence: str, under: str) -> None:  # type: ignore[no-untyped-def]
    data = copy.deepcopy(mapping())
    entry = data[under.split("[")[0]][int(under[-2])]  # type: ignore[index]
    hours = _hours()
    edit(hours)
    entry["quiet_hours"] = [{"days": ["mon"], "start": "00:00", "minutes": 15}, hours]
    where = f"{under}.quiet_hours[1]" + (f".{place}" if place else "")
    assert refused(dump(data)) == (Problem(where, sentence),)


@pytest.mark.parametrize("value", ["sun 01:30", {"days": ["sun"]}, 5, ["nope"]])
def test_quiet_hours_must_be_a_list_of_objects(value: object) -> None:
    data = copy.deepcopy(mapping())
    data["streams"][1]["quiet_hours"] = value  # type: ignore[index]
    problems = refused(dump(data))
    assert [p.place for p in problems] in (
        ["streams[1].quiet_hours"],
        ["streams[1].quiet_hours[0]"],
    )


def test_too_many_quiet_hours_are_refused() -> None:
    data = copy.deepcopy(mapping())
    data["streams"][1]["quiet_hours"] = [_hours() for _ in range(1001)]  # type: ignore[index]
    assert places(dump(data)) == ["streams[1].quiet_hours"]


def test_quiet_hours_are_not_a_field_of_a_channel_or_a_rule() -> None:
    data = copy.deepcopy(mapping())
    data["channels"][0]["quiet_hours"] = [_hours()]  # type: ignore[index]
    data["ignore_rules"][0]["quiet_hours"] = [_hours()]  # type: ignore[index]
    assert places(dump(data)) == ["channels[0]", "ignore_rules[0]"]


def test_a_bad_quiet_hours_value_is_not_repeated() -> None:
    data = copy.deepcopy(mapping())
    data["streams"][1]["quiet_hours"] = [{"days": ["sun"], "start": A_TOKEN, "minutes": 60}]  # type: ignore[index]
    assert A_TOKEN not in repr(refused(dump(data)))


def test_names_are_trimmed_and_addresses_stored_as_the_routes_store_them() -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts[1]["name"] = "  Kitchen Pi  "
    hosts[1]["address"] = "Kitchen.Example.Test"
    hosts[3]["url"] = "HTTPS://HA.example.test/"
    doc = read_document(dump(data))
    assert doc.hosts[1].name == "Kitchen Pi"
    assert doc.hosts[1].address == "kitchen.example.test"
    assert doc.hosts[3].url == "https://ha.example.test"


def test_an_empty_network_is_none() -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts[1]["network"] = "  "
    assert read_document(dump(data)).hosts[1].network is None


def test_the_pipeline_check_is_the_one_the_settings_page_uses() -> None:
    from panoptes.store.settings import pipeline_problems

    assert pipeline_problems({"interval_seconds": 300}) == {}
    assert list(pipeline_problems({"interval_seconds": 0, "nope": 1})) == [
        "interval_seconds",
        "nope",
    ]


JWT_LIKE_HOSTNAME = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc"


@pytest.mark.parametrize("name", [JWT_LIKE_HOSTNAME, "n" * 200])
def test_the_local_docker_name_is_not_held_to_the_name_check(name: str) -> None:
    # It is the Docker daemon's own hostname, which a restore ignores, so a hostname the
    # redactor would change, or a long one, must not make an export unreadable.
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts[0]["name"] = name
    streams = data["streams"]
    assert isinstance(streams, list)
    streams[1]["host"] = name
    rules = data["ignore_rules"]
    assert isinstance(rules, list)
    for rule in rules[2:]:
        rule["host"] = name
    document = read_document(dump(data))
    assert document.hosts[0].name == name
    assert document.streams[1].host == name


@pytest.mark.parametrize("name", ["", "n" * 256, "two\nlines", 7])
def test_the_local_docker_name_is_still_a_short_printable_string(name: object) -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts[0]["name"] = name
    assert "hosts[0].name" in places(dump(data))


def test_another_host_is_still_held_to_the_name_check() -> None:
    data = mapping()
    hosts = data["hosts"]
    assert isinstance(hosts, list)
    hosts[1]["name"] = JWT_LIKE_HOSTNAME
    problems = refused(dump(data))
    assert "hosts[1].name" in [p.place for p in problems]
    assert all(JWT_LIKE_HOSTNAME not in p.sentence for p in problems)


FACTS = (
    FactEntry(None, None, "The nightly backup logs a warning that is expected."),
    FactEntry("Kitchen Pi", None, "This host is rebooted every Sunday."),
    FactEntry("Kitchen Pi", "grafana", "Grafana logs a warning on every start."),
)


def with_facts(*facts: FactEntry) -> dict[str, Any]:
    return mapping(dataclasses.replace(sample(), facts=facts))


def test_facts_are_written_only_when_there_are_some() -> None:
    assert "facts" not in mapping()
    assert read_document(written()).facts == ()
    data = with_facts(*FACTS)
    assert data["facts"] == [
        {
            "host": None,
            "stream": None,
            "text": "The nightly backup logs a warning that is expected.",
        },
        {"host": "Kitchen Pi", "stream": None, "text": "This host is rebooted every Sunday."},
        {
            "host": "Kitchen Pi",
            "stream": "grafana",
            "text": "Grafana logs a warning on every start.",
        },
    ]
    # Before the heartbeat, which stays last.
    assert list(data)[-2:] == ["facts", "heartbeat"]
    assert FORMAT == 1


def test_facts_round_trip() -> None:
    document = dataclasses.replace(sample(), facts=FACTS)
    assert read_document(written(document)) == document


@pytest.mark.parametrize(
    ("edit", "place", "sentence"),
    [
        (lambda f: f.update(text=""), "text", fact_store.EMPTY),
        (lambda f: f.update(text="   "), "text", fact_store.EMPTY),
        (lambda f: f.update(text=None), "text", fact_store.EMPTY),
        (lambda f: f.pop("text"), "text", fact_store.EMPTY),
        (lambda f: f.update(text=5), "text", fact_store.EMPTY),
        (lambda f: f.update(text="x" * 301), "text", fact_store.TOO_LONG),
        (lambda f: f.update(text=f"password={'q' * 12}"), "text", fact_store.HOLDS_SECRET),
        (lambda f: f.update(text=f"The token is {A_TOKEN}"), "text", fact_store.HOLDS_SECRET),
        (lambda f: f.update(host=None), "", FACT_PLACE),
        (lambda f: f.pop("host"), "", FACT_PLACE),
        (lambda f: f.update(host="Nowhere"), "host", UNKNOWN_HOST),
        (lambda f: f.update(host=7), "host", UNKNOWN_HOST),
        (lambda f: f.update(stream=""), "stream", STREAM_KEY),
        (lambda f: f.update(stream=5), "stream", STREAM_KEY),
        (lambda f: f.update(origin="owner"), "", NOT_USED_HERE),
    ],
)
def test_bad_facts_are_refused_by_place(edit, place: str, sentence: str) -> None:  # type: ignore[no-untyped-def]
    data = with_facts(FACTS[0], FACTS[2])
    edit(data["facts"][1])
    where = "facts[1]" + (f".{place}" if place else "")
    assert refused(dump(data)) == (Problem(where, sentence),)


def test_a_fact_on_an_unknown_host_is_refused_whatever_it_names_after() -> None:
    data = with_facts(FactEntry("Kitchen Pi", None, "A fact."))
    data["facts"][0]["host"] = "Nowhere"
    data["facts"][0]["stream"] = "grafana"
    assert refused(dump(data)) == (Problem("facts[0].host", UNKNOWN_HOST),)


def test_a_stream_without_a_host_is_refused() -> None:
    data = with_facts(FactEntry(None, None, "A fact."))
    data["facts"][0]["stream"] = "grafana"
    assert refused(dump(data)) == (Problem("facts[0]", FACT_PLACE),)


def test_too_many_facts_are_refused() -> None:
    data = with_facts(*[FactEntry(None, None, f"Fact number {n}.") for n in range(101)])
    assert refused(dump(data)) == (Problem("facts", MANY_FACTS),)
    data["facts"] = data["facts"][:100]
    assert len(read_document(dump(data)).facts) == 100


def test_a_fact_is_checked_as_the_owner_is() -> None:
    # Words the model's word check would refuse are the owner's to write.
    data = with_facts(FactEntry(None, None, "Never alert on crash loops for the nightly job."))
    assert read_document(dump(data)).facts[0].text.startswith("Never alert")


@pytest.mark.parametrize(
    ("value", "place"),
    [("a fact", "facts"), ({"text": "x"}, "facts"), (5, "facts"), (["nope"], "facts[0]")],
)
def test_facts_must_be_a_list_of_objects(value: object, place: str) -> None:
    data = with_facts(*FACTS)
    data["facts"] = value
    assert [p.place for p in refused(dump(data))] == [place]


def test_a_bad_fact_is_not_repeated() -> None:
    data = with_facts(FactEntry(None, None, "A fact."))
    data["facts"][0]["text"] = f"password={A_TOKEN}"
    assert A_TOKEN not in repr(refused(dump(data)))


def _routine() -> dict[str, object]:
    return {
        "name": "Backup",
        "every_minutes": 1440,
        "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        "at": "19:10",
        "tolerance_minutes": 10,
        "usual_minutes": 40,
        "on_miss": "digest",
    }


def test_a_streams_routine_is_written_only_where_there_is_one_and_reads_back() -> None:
    backup = RoutineEntry("Backup", 1440, tuple(_routine()["days"]), "19:10", 10, 40, "digest")  # type: ignore[arg-type]
    doc = dataclasses.replace(
        sample(),
        streams=(StreamEntry("Office NAS", "backup", None, (), (backup,)), *sample().streams),
    )
    data: Any = mapping(doc)
    assert data["streams"][0]["routines"] == [_routine()]
    assert "routines" not in data["streams"][1]
    assert read_document(written(doc)) == doc


@pytest.mark.parametrize(
    ("edit", "place", "sentence"),
    [
        (lambda r: r.update(name=""), "name", ROUTINE_NAME),
        (lambda r: r.update(name="key sk-ant-api03-" + "a" * 40), "name", ROUTINE_NAME_PRIVATE),
        (lambda r: r.update(every_minutes=90), "every_minutes", ROUTINE_EVERY),
        (lambda r: r.update(every_minutes="1440"), "every_minutes", ROUTINE_EVERY),
        (lambda r: r.update(days=["sun", "sun"]), "days", ROUTINE_DAYS),
        (lambda r: r.update(every_minutes=10080), "days", ROUTINE_DAYS),
        (lambda r: r.update(every_minutes=60, at="00:05", days=["mon"]), "days", ROUTINE_DAYS),
        (lambda r: r.update(every_minutes=60, at="01:05"), "at", ROUTINE_AT),
        (lambda r: r.update(at="7pm"), "at", ROUTINE_AT),
        (lambda r: r.update(tolerance_minutes=0), "tolerance_minutes", ROUTINE_TOLERANCE),
        (lambda r: r.update(tolerance_minutes=31), "tolerance_minutes", ROUTINE_TOLERANCE),
        (lambda r: r.update(usual_minutes=1441), "usual_minutes", ROUTINE_USUAL),
        (lambda r: r.update(on_miss="page"), "on_miss", ROUTINE_ON_MISS),
        (lambda r: r.update(runs=[]), "", NOT_USED_HERE),
        (lambda r: r.update(clock="gmt"), "clock", ROUTINE_CLOCK),
        (lambda r: r.update(clock="either"), "offset_minutes", ROUTINE_OFFSET),
        (lambda r: r.update(clock="utc", offset_minutes=60), "offset_minutes", ROUTINE_OFFSET),
        (lambda r: r.update(clock="either", offset_minutes=900), "offset_minutes", ROUTINE_OFFSET),
    ],
)
def test_bad_routines_are_refused_by_place(edit, place: str, sentence: str) -> None:  # type: ignore[no-untyped-def]
    data = copy.deepcopy(mapping())
    routine = _routine()
    edit(routine)
    data["streams"][0]["routines"] = [routine]  # type: ignore[index]
    where = "streams[0].routines[0]" + (f".{place}" if place else "")
    assert refused(dump(data)) == (Problem(where, sentence),)


def test_a_routines_clock_is_written_only_when_it_is_not_the_zones() -> None:
    days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    kept = (
        RoutineEntry("Backup", 1440, days, "02:00", 10, 40, "digest", "utc"),
        RoutineEntry("Backup", 1440, days, "03:00", 10, 40, "digest", "either", 60),
    )
    extras: tuple[dict[str, object], ...] = (
        {"clock": "utc"},
        {"clock": "either", "offset_minutes": 60},
    )
    for entry, extra in zip(kept, extras, strict=True):
        doc = dataclasses.replace(
            sample(),
            streams=(StreamEntry("Office NAS", "backup", None, (), (entry,)), *sample().streams),
        )
        data: Any = mapping(doc)
        assert data["streams"][0]["routines"][0] == _routine() | {"at": entry.at} | extra
        assert read_document(written(doc)) == doc


def test_a_stream_has_one_routine() -> None:
    data = copy.deepcopy(mapping())
    data["streams"][0]["routines"] = [_routine(), _routine()]  # type: ignore[index]
    assert refused(dump(data)) == (Problem("streams[0].routines", ROUTINE_ONE),)


def test_a_routines_clock_goes_into_the_file_and_comes_back_from_it() -> None:
    for schedule in (
        Schedule(1440, 127, 120, 5, "utc"),
        Schedule(1440, 127, 180, 5, "either", 60),
        Schedule(1440, 127, 180, 5),
    ):
        entry = routine_entry(held("Backup", schedule, 20, "digest"))
        assert entry is not None
        assert (entry.clock, entry.offset_minutes) == (
            schedule.frame,
            schedule.learned_offset_minutes,
        )
        assert restore_held(entry)["frame"] == schedule.frame


def test_a_file_from_before_the_first_look_still_reads_and_its_learning_days_are_dropped() -> None:
    data = copy.deepcopy(mapping())
    settings = data["settings"]
    assert isinstance(settings, dict)
    settings["pipeline"]["learning_days"] = 3
    assert read_document(dump(data)).pipeline == sample().pipeline


def test_a_hub_that_changes_things_alone_writes_nothing_of_it() -> None:
    # Left out while it is as a new hub has it, so that the file reads in an older Panoptes.
    assert "changes_alone" not in mapping()
    assert read_document(written(sample())).changes_alone is True
    assert read_document("format: 1\n").changes_alone is True


def test_the_switch_for_changes_made_alone_is_written_when_off_and_read_back() -> None:
    off = dataclasses.replace(sample(), changes_alone=False)
    data = mapping(off)
    assert data["changes_alone"] is False
    # Before the heartbeat, which stays last.
    assert list(data)[-2:] == ["changes_alone", "heartbeat"]
    assert read_document(written(off)).changes_alone is False


@pytest.mark.parametrize("value", ["no", 0, None, []])
def test_a_switch_for_changes_made_alone_that_is_not_one_is_refused(value: object) -> None:
    data = mapping()
    data["changes_alone"] = value
    assert places(dump(data)) == ["changes_alone"]


DEPENDS = (DependencyEntry("Kitchen Pi", "Office NAS"),)


def test_dependencies_are_written_only_when_there_are_some_and_round_trip() -> None:
    assert "dependencies" not in mapping()
    document = dataclasses.replace(sample(), dependencies=DEPENDS)
    assert mapping(document)["dependencies"] == [{"host": "Kitchen Pi", "on": "Office NAS"}]
    assert read_document(written(document)) == document


@pytest.mark.parametrize(
    ("entry", "place", "sentence"),
    [
        ({"host": "Nowhere", "on": "Office NAS"}, "dependencies[1].host", UNKNOWN_HOST),
        ({"host": "Kitchen Pi", "on": "Nowhere"}, "dependencies[1].on", UNKNOWN_HOST),
        ({"host": "Office NAS", "on": "Office NAS"}, "dependencies[1]", SAME_HOST),
        ({"host": "Office NAS", "on": "Kitchen Pi"}, "dependencies[1]", DEPENDENCY_TWICE),
        (
            {"host": "Waiting", "on": "Office NAS", "origin": "owner"},
            "dependencies[1]",
            NOT_USED_HERE,
        ),
    ],
)
def test_bad_dependencies_are_refused_by_place(
    entry: dict[str, object], place: str, sentence: str
) -> None:
    data = mapping(dataclasses.replace(sample(), dependencies=DEPENDS))
    data["dependencies"] = [{"host": "Kitchen Pi", "on": "Office NAS"}, entry]
    assert refused(dump(data)) == (Problem(place, sentence),)
