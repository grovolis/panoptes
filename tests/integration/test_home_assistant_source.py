"""The Home Assistant source over the fake Home Assistant: its streams, the incremental read of
their logs by cursor, the logs view, and how it fails."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime

import httpx
import pytest

from fakes.docker import FakeDocker, client_for
from fakes.home_assistant import (
    TOKEN,
    Entry,
    FakeHomeAssistant,
    device,
    entity,
    label,
    state,
    trace,
)
from panoptes.pipeline.normalise import clean_text
from panoptes.sources import ha_client, home_assistant
from panoptes.sources.base import (
    ChecksUnreadable,
    ConnectionLost,
    ContainerGone,
    InvalidCheckpoint,
    LogBatch,
    PositionLost,
    Source,
    SourceUnreachable,
    StreamInfo,
)
from panoptes.sources.docker import DockerSource
from panoptes.sources.ha_client import AUTH, BAD_RESPONSE, TIMEOUT, UNREACHABLE, HaClient
from panoptes.sources.home_assistant import (
    CHECKS_STARTING,
    CHECKS_UNREADABLE,
    POSITION_LOST,
    PREVIOUS_BOOT_ENTRIES,
    VIEW_ENTRIES,
    HomeAssistantSource,
)
from panoptes.store.settings import PipelineSettings

# After everything the fake writes, and within a day of it, so that its lines' times count.
PASS_NS = int(datetime(2026, 11, 17, tzinfo=UTC).timestamp()) * 1_000_000_000
LINE_BYTES = 16_384
BUDGET = 32 * 1024 * 1024
# A first read is the tail: the entry `first_read_entries` back from the newest, and every one
# after it.
TAIL = PipelineSettings().first_read_entries + 1
COMMANDS = {
    "get_config",
    "supervisor/api",
    "repairs/list_issues",
    "config_entries/get",
    "config/device_registry/list",
    "config/entity_registry/list",
    "config/label_registry/list",
    "get_states",
    "trace/list",
}
ALLOWED_RANGE = re.compile(r"entries=(?:[0-9A-Za-z=;]+:\d+:[1-9]\d*|:-[1-9]\d*:[1-9]\d*)")


def make_source(
    fake: FakeHomeAssistant,
    *,
    token: str = TOKEN,
    zone: str = "UTC",
    transport: httpx.AsyncBaseTransport | None = None,
) -> HomeAssistantSource:
    return HomeAssistantSource(
        fake.base_url,
        token,
        time_zone_fallback=zone,
        settings=PipelineSettings(),
        transport=transport,
        clock=lambda: PASS_NS,
    )


@pytest.fixture
async def source(fake_home_assistant: FakeHomeAssistant) -> AsyncIterator[HomeAssistantSource]:
    src = make_source(fake_home_assistant)
    yield src
    await src.aclose()


async def stream_of(src: HomeAssistantSource, key: str) -> StreamInfo:
    return next(info for info in await src.list_streams() if info.key == key)


async def fetch(
    src: HomeAssistantSource,
    info: StreamInfo,
    checkpoint: str | None = None,
    *,
    limit: int = 100_000,
    max_bytes: int = BUDGET,
) -> LogBatch:
    return await src.fetch_logs(
        info,
        checkpoint=checkpoint,
        start_ns=0,
        limit=limit,
        max_line_bytes=LINE_BYTES,
        max_bytes=max_bytes,
    )


def texts(entries: list[Entry]) -> list[str]:
    """The lines the entries make, as the source hands them on."""
    return [clean_text(line, LINE_BYTES) for entry in entries for line in entry.text.split("\n")]


def got(batch: LogBatch) -> list[str]:
    return [line.text for line in batch.lines]


def cursor_of(checkpoint: str) -> str:
    cursor = json.loads(checkpoint)["cursor"]
    assert isinstance(cursor, str)
    return cursor


def bogus(cursor: str) -> str:
    return json.dumps({"cursor": cursor, "read": True})


class Hooked(httpx.AsyncBaseTransport):
    """A real transport that, once armed, runs `after` when the response to the next request
    whose Range matches `pattern` has come back."""

    def __init__(self, pattern: str, after: Callable[[], object]) -> None:
        self._inner = httpx.AsyncHTTPTransport()
        self._pattern = re.compile(pattern)
        self._after = after
        self._armed = False

    def arm(self) -> None:
        self._armed = True

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        if self._armed and self._pattern.fullmatch(request.headers.get("range", "")):
            self._armed = False
            self._after()
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


class Refusing(httpx.AsyncBaseTransport):
    """A real transport that answers the first request whose Range matches `pattern` with a
    400, as a journal does for a cursor it no longer holds."""

    def __init__(self, pattern: str) -> None:
        self._inner = httpx.AsyncHTTPTransport()
        self._pattern = re.compile(pattern)
        self.refused = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not self.refused and self._pattern.fullmatch(request.headers.get("range", "")):
            self.refused = True
            return httpx.Response(400, text="Failed to seek to cursor.")
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


# Streams


async def test_the_streams_are_core_supervisor_host_and_each_running_addon(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    streams = await source.list_streams()
    assert [s.key for s in streams] == ["core", "supervisor", "host", "addon:example_mqtt"]
    by_key = {s.key: s for s in streams}
    assert [(s.container_id, s.kind, s.image) for s in streams] == [
        ("core", "ha_core", "Home Assistant Core"),
        ("supervisor", "ha_supervisor", "Supervisor"),
        ("host", "ha_host", "Home Assistant OS"),
        ("addons/example_mqtt", "ha_addon", "Example MQTT broker"),
    ]
    assert by_key["core"].image_id == fake_home_assistant.core.version
    assert by_key["supervisor"].image_id == fake_home_assistant.supervisor.version
    assert by_key["host"].image_id == fake_home_assistant.os.version
    assert by_key["addon:example_mqtt"].image_id == "1.0.0"
    for info in streams:
        assert info.log_driver == "journal"
        assert info.logs_available and not info.ignored and not info.tty
        assert info.state.status in ("running", "started")
    # One connection for the listing, closed when it is done.
    assert [r.path for r in fake_home_assistant.requests] == ["/api/websocket"]


async def test_an_addon_that_starts_is_listed_and_one_removed_is_not(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.add_addon("example_backup", "Example backup")
    fake_home_assistant.remove_addon("example_mqtt")
    keys = [s.key for s in await source.list_streams()]
    assert keys == ["core", "supervisor", "host", "addon:example_backup"]


SLUGS = ["5c53de3b_example-dev", "local_Example.app", "Example-Beta"]


async def test_an_addon_is_listed_and_read_by_any_slug_the_supervisor_allows(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    for slug in SLUGS:
        fake_home_assistant.add_addon(slug, f"Example {slug}")
    streams = {s.key: s for s in await source.list_streams()}
    for slug in SLUGS:
        info = streams[f"addon:{slug}"]
        assert info.container_id == f"addons/{slug}"
        journal = fake_home_assistant.journal(info.container_id)
        first = await fetch(source, info)
        assert got(first) == texts(journal.entries[-TAIL:])
        added = journal.append(f"new in {slug}")
        assert got(await fetch(source, info, first.checkpoint)) == texts(added)
        read = await source.read_logs(
            info.container_id, since_ns=0, until_ns=None, tail=3, max_line_bytes=LINE_BYTES
        )
        assert [line.text for line in read.lines] == texts(journal.entries[-3:])
    assert {r.path for r in fake_home_assistant.requests if r.path.startswith("/api/hassio/")} >= {
        f"/api/hassio/addons/{slug}/logs" for slug in SLUGS
    }


@pytest.mark.parametrize("slug", [".", "..", "example/core", "example mqtt", "x" * 65, ""])
async def test_an_addon_whose_slug_could_change_the_path_is_not_listed(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant, slug: str
) -> None:
    fake_home_assistant.add_addon(slug, "Example odd")
    keys = [s.key for s in await source.list_streams()]
    assert keys == ["core", "supervisor", "host", "addon:example_mqtt"]


async def test_a_docker_and_a_home_assistant_source_are_both_sources(
    source: HomeAssistantSource,
) -> None:
    docker = DockerSource(client_for(FakeDocker()))
    sources: list[Source] = [docker, source]
    try:
        await source.list_streams()
        docker_found, ha_found = [await s.health() for s in sources]
    finally:
        await docker.aclose()
    assert docker_found == []
    assert ha_found


# Health checks

HEALTH_COMMANDS = [
    {"type": "repairs/list_issues"},
    {"type": "config_entries/get"},
    {"type": "config/device_registry/list"},
    {"type": "config/entity_registry/list"},
    {"type": "config/label_registry/list"},
    {"type": "get_states"},
    {"type": "trace/list", "domain": "automation"},
    {"type": "trace/list", "domain": "script"},
]
PASS_MS = PASS_NS // 1_000_000
INTERVAL_MS = PipelineSettings().interval_seconds * 1000


def started_at(at_ms: int) -> dict[str, str]:
    moment = datetime.fromtimestamp(at_ms / 1000, UTC).isoformat()
    return {"start": moment, "finish": moment}


async def checks(src: HomeAssistantSource) -> list[str]:
    await src.list_streams()
    return sorted(o.key for o in await src.health())


def handshakes(fake: FakeHomeAssistant) -> int:
    return sum(r.path == "/api/websocket" for r in fake.requests)


async def test_the_checks_are_read_on_a_connection_of_their_own_with_reads_only(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake = fake_home_assistant
    await source.list_streams()
    before, sent = handshakes(fake), len(fake.commands)
    found = await source.health()
    assert handshakes(fake) == before + 1
    assert [{k: v for k, v in c.items() if k != "id"} for c in fake.commands[sent:]] == (
        HEALTH_COMMANDS
    )
    # The fake's own records: two open repairs and two integrations that failed, one of them
    # the thermostat's, which is left to it. Its error run is older than the interval before the
    # pass.
    assert sorted(o.key for o in found) == [
        "integration:entry0002",
        "integration:entry0003",
        "repair:example_integration:example_deprecated_yaml",
        "repair:example_integration:example_integration_failing",
    ]
    assert not any(o.hard_rule for o in found)
    # Closed again: the next pass's listing opens a new one.
    await source.list_streams()
    assert handshakes(fake) == before + 2


async def test_an_error_run_is_reported_once_and_a_later_one_again(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake = fake_home_assistant
    fake.traces = [
        trace("automation", "example_night", "run0010", "error", timestamp=started_at(PASS_MS - 1)),
        trace("script", "example_scene", "run0011", "error", timestamp=started_at(PASS_MS - 2)),
    ]
    first = await checks(source)
    assert {"automation_error:example_night", "script_error:example_scene"} <= set(first)
    second = await checks(source)
    assert not any(key.endswith("_error:example_night") for key in second)
    assert "script_error:example_scene" not in second
    fake.traces.append(
        trace("automation", "example_night", "run0012", "error", timestamp=started_at(PASS_MS))
    )
    third = await checks(source)
    assert "automation_error:example_night" in third
    assert "script_error:example_scene" not in third


async def test_after_a_restart_only_errors_of_the_interval_before_the_pass_are_news(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.traces = [
        trace(
            "automation",
            "example_recent",
            "run0020",
            "error",
            timestamp=started_at(PASS_MS - INTERVAL_MS + 1),
        ),
        trace(
            "automation",
            "example_old",
            "run0021",
            "error",
            timestamp=started_at(PASS_MS - INTERVAL_MS),
        ),
    ]
    found = await checks(source)
    assert "automation_error:example_recent" in found
    assert "automation_error:example_old" not in found


async def test_a_run_still_going_can_still_end_in_an_error_that_is_reported(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    running = trace("automation", "example_slow", "run0030", None, timestamp=started_at(PASS_MS))
    fake_home_assistant.traces = [running]
    assert "automation_error:example_slow" not in await checks(source)
    running["script_execution"] = "error"
    assert "automation_error:example_slow" in await checks(source)


async def test_an_error_ending_a_long_run_is_reported_after_a_later_run_has_ended(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake = fake_home_assistant
    long = trace("automation", "example_long", "run0050", None, timestamp=started_at(PASS_MS - 2))
    quick = trace(
        "automation", "example_quick", "run0051", "finished", timestamp=started_at(PASS_MS - 1)
    )
    fake.traces = [long, quick]
    assert not [key for key in await checks(source) if key.startswith("automation_error")]
    long["script_execution"] = "error"
    assert "automation_error:example_long" in await checks(source)
    assert "automation_error:example_long" not in await checks(source)


async def test_a_run_is_reported_once_however_many_are_remembered(
    source: HomeAssistantSource,
    fake_home_assistant: FakeHomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(home_assistant, "REPORTED_RUNS", 2)
    fake = fake_home_assistant
    fake.traces = [
        trace("automation", f"example_{n}", f"run{n:04d}", "error", timestamp=started_at(at_ms))
        for n, at_ms in enumerate((PASS_MS - 3, PASS_MS - 2, PASS_MS - 1))
    ]
    assert len([k for k in await checks(source) if k.startswith("automation_error")]) == 3
    # The oldest is forgotten, and nothing as old is news any more.
    assert not [k for k in await checks(source) if k.startswith("automation_error")]


async def test_an_automation_is_named_by_its_friendly_name(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake = fake_home_assistant
    fake.states.append(
        state(
            "automation.example_night",
            "on",
            attributes={"id": "1700000000001", "friendly_name": "Example night lights"},
        )
    )
    fake.traces = [
        trace("automation", "1700000000001", "run0060", "error", timestamp=started_at(PASS_MS))
    ]
    await source.list_streams()
    [found] = [o for o in await source.health() if o.key == "automation_error:1700000000001"]
    assert found.title == "An automation failed in Home Assistant: Example night lights"


async def test_the_expected_offline_label_is_read_from_the_settings_of_the_pass(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake = fake_home_assistant
    fake.devices = [device("device0002", "Example thermostat", [], labels=["example_away"])]
    fake.entities = [entity("climate.example_thermostat", "device0002")]
    fake.labels = [label("example_away", "Away for winter")]
    fake.states = [state("climate.example_thermostat", "unavailable")]
    await checks(source)
    assert "device_offline:device0002" in await checks(source)
    source.use_settings(PipelineSettings(ha_expected_offline_label="away for WINTER"))
    assert "device_offline:device0002" not in await checks(source)


def offline_thermostat(fake: FakeHomeAssistant) -> None:
    fake.devices = [device("device0002", "Example thermostat", [])]
    fake.entities = [entity("climate.example_thermostat", "device0002")]
    fake.states = [state("climate.example_thermostat", "unavailable")]


def offline_keys(found: list[str]) -> list[str]:
    return [key for key in found if key.startswith(("device_offline:", "devices_offline:"))]


async def test_a_device_is_reported_offline_only_once_two_passes_running_find_it(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake = fake_home_assistant
    offline_thermostat(fake)
    # One pass: it may be rebooting.
    assert offline_keys(await checks(source)) == []
    assert offline_keys(await checks(source)) == ["device_offline:device0002"]
    assert offline_keys(await checks(source)) == ["device_offline:device0002"]
    # Back for one pass, then offline again: it must be seen twice again.
    fake.states = [state("climate.example_thermostat", "heat")]
    assert offline_keys(await checks(source)) == []
    fake.states = [state("climate.example_thermostat", "unavailable")]
    assert offline_keys(await checks(source)) == []
    assert offline_keys(await checks(source)) == ["device_offline:device0002"]


async def test_checks_that_cannot_be_read_neither_count_nor_forget_a_pass(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake = fake_home_assistant
    offline_thermostat(fake)
    assert offline_keys(await checks(source)) == []
    fake.failing_commands = {"get_states"}
    with pytest.raises(ChecksUnreadable):
        await checks(source)
    fake.failing_commands = set()
    assert offline_keys(await checks(source)) == ["device_offline:device0002"]


@pytest.mark.parametrize("core_state", ["NOT_RUNNING", "STARTING", "STOPPING"])
async def test_the_checks_are_unreadable_while_home_assistant_is_not_running(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant, core_state: str
) -> None:
    fake = fake_home_assistant
    offline_thermostat(fake)
    assert offline_keys(await checks(source)) == []
    fake.core_state = core_state
    sent = len(fake.commands)
    await source.list_streams()
    with pytest.raises(ChecksUnreadable) as failed:
        await source.health()
    assert str(failed.value) == CHECKS_STARTING
    # Nothing is asked while it starts, and the pass before it still counts towards two.
    assert [c["type"] for c in fake.commands[sent:]] == ["get_config", *["supervisor/api"] * 3]
    fake.core_state = "RUNNING"
    assert offline_keys(await checks(source)) == ["device_offline:device0002"]


async def test_a_check_refused_while_the_source_answers_is_unreadable_and_loses_no_error(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake = fake_home_assistant
    fake.traces = [
        trace("automation", "example_night", "run0040", "error", timestamp=started_at(PASS_MS))
    ]
    await source.list_streams()
    fake.failing_commands = {"trace/list"}
    with pytest.raises(ChecksUnreadable) as failed:
        await source.health()
    assert str(failed.value) == CHECKS_UNREADABLE
    assert not isinstance(failed.value, SourceUnreachable)
    fake.failing_commands = set()
    assert "automation_error:example_night" in await checks(source)


async def test_an_answer_of_the_wrong_shape_makes_the_checks_unreadable(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.states = {"not": "a list"}  # type: ignore[assignment]
    await source.list_streams()
    with pytest.raises(ChecksUnreadable):
        await source.health()


async def test_a_connection_lost_during_the_checks_ends_the_pass(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    await source.list_streams()
    fake_home_assistant.drop_command = "get_states"
    with pytest.raises(ConnectionLost) as failed:
        await source.health()
    assert str(failed.value) == UNREACHABLE
    assert await checks(source)


# Incremental reads


@pytest.mark.parametrize("target", ["core", "supervisor", "host", "addon:example_mqtt"])
async def test_a_first_read_takes_the_tail(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant, target: str
) -> None:
    info = await stream_of(source, target)
    journal = fake_home_assistant.journal(info.container_id)
    batch = await fetch(source, info)
    assert got(batch) == texts(journal.entries[-TAIL:])
    assert not batch.truncated
    assert cursor_of(batch.checkpoint) == journal.entries[-1].cursor


async def test_a_first_read_takes_as_many_entries_as_the_settings_of_the_pass_say(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    source.use_settings(PipelineSettings(first_read_entries=50))
    info = await stream_of(source, "core")
    batch = await fetch(source, info)
    assert got(batch) == texts(fake_home_assistant.journal("core").entries[-51:])


async def test_a_later_pass_reads_only_what_is_new(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "core")
    journal = fake_home_assistant.journal("core")
    first = await fetch(source, info)
    added = journal.append(
        "2026-11-16 09:00:00.000 ERROR (MainThread) [example] new",
        "a message\n  over two lines",
        "a third",
    )
    second = await fetch(source, info, first.checkpoint)
    assert got(second) == texts(added)
    assert cursor_of(second.checkpoint) == added[-1].cursor
    # Nothing new: the journal is asked about the cursor and the newest entry, and no more.
    before = len(fake_home_assistant.requests)
    third = await fetch(source, info, second.checkpoint)
    assert third.lines == [] and third.checkpoint == second.checkpoint
    assert len(fake_home_assistant.requests) - before == 3


def slow_over(entries: int, seconds: float) -> Callable[[str | None], float]:
    """A Supervisor that cannot serve more than `entries` entries from a cursor in time."""
    pattern = re.compile(r"entries=[^:]+:0:(\d+)")

    def delay(range_: str | None) -> float:
        match = pattern.fullmatch(range_ or "")
        return seconds if match is not None and int(match[1]) > entries else 0.0

    return delay


async def test_a_backlog_too_slow_to_read_at_once_is_read_across_passes_once(
    fake_home_assistant: FakeHomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_client, "REQUEST_TIMEOUT", 0.2)
    src = make_source(fake_home_assistant)
    try:
        info = await stream_of(src, "host")
        journal = fake_home_assistant.journal("host")
        checkpoint = (await fetch(src, info)).checkpoint
        added = journal.append(*(f"backlog entry {n}" for n in range(1500)))
        fake_home_assistant.slow_logs = slow_over(400, 0.5)
        read: list[str] = []
        for _ in range(10):
            batch = await fetch(src, info, checkpoint, limit=5000)
            read += got(batch)
            checkpoint = batch.checkpoint
            if not batch.truncated:
                break
        assert read == texts(added)
        assert cursor_of(checkpoint) == added[-1].cursor
        # The count that worked is kept, so later passes do not wait out a time-out each.
        slow = [
            r.range
            for r in fake_home_assistant.requests
            if r.range is not None and slow_over(400, 1)(r.range)
        ]
        assert len(slow) < 10
    finally:
        await src.aclose()


async def test_a_read_of_one_entry_that_times_out_ends_the_pass(
    fake_home_assistant: FakeHomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_client, "REQUEST_TIMEOUT", 0.2)
    src = make_source(fake_home_assistant)
    try:
        info = await stream_of(src, "host")
        first = await fetch(src, info)
        added = fake_home_assistant.journal("host").append("one", "two")
        # Past the cursor's own entry, a read of one entry asks for two.
        fake_home_assistant.slow_logs = slow_over(1, 0.5)
        with pytest.raises(ConnectionLost) as failed:
            await fetch(src, info, first.checkpoint, limit=8)
        assert str(failed.value) == TIMEOUT
        fake_home_assistant.slow_logs = None
        assert got(await fetch(src, info, first.checkpoint)) == texts(added)
    finally:
        await src.aclose()


async def test_a_line_repeated_in_the_new_entries_does_not_cut_the_read_short(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "addon:example_mqtt")
    journal = fake_home_assistant.journal("addons/example_mqtt")
    first = await fetch(source, info)
    same = "s6-rc: info: service example successfully started"
    added = journal.append(same, "between", same, "after", same)
    second = await fetch(source, info, first.checkpoint)
    assert got(second) == texts(added)


async def test_an_entry_that_arrives_after_the_newest_is_fixed_is_read_next_pass_once(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    journal = fake_home_assistant.journal("host")
    late: list[Entry] = []
    hook = Hooked(r"entries=[^:]+:1:1", lambda: late.extend(journal.append("late but the same")))
    src = make_source(fake_home_assistant, transport=hook)
    try:
        info = await stream_of(src, "host")
        first = await fetch(src, info)
        # The newest entry's text also ends the late one, which is not where an entry starts.
        added = journal.append("new one", "same")
        # The second request for the newest entry is `entries=<the one before>:1:1`.
        hook.arm()
        second = await fetch(src, info, first.checkpoint)
        assert late, "the hook ran"
        assert got(second) == texts(added)
        assert cursor_of(second.checkpoint) == added[-1].cursor
        third = await fetch(src, info, second.checkpoint)
        assert got(third) == ["late but the same"]
    finally:
        await src.aclose()


async def test_a_batch_over_the_limit_is_truncated_and_the_next_pass_goes_on_from_there(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "core")
    journal = fake_home_assistant.journal("core")
    expected = texts(journal.entries[-TAIL:])
    read: list[str] = []
    checkpoint = None
    for _ in range(10):
        batch = await fetch(source, info, checkpoint, limit=100)
        read += got(batch)
        checkpoint = batch.checkpoint
        if not batch.truncated:
            break
        # Five batches of a hundred entries, then the last one.
    assert read == expected
    assert cursor_of(checkpoint or "") == journal.entries[-1].cursor


@pytest.mark.parametrize("multi_line", [False, True])
async def test_entries_over_the_byte_cap_are_all_read_across_passes_once(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant, multi_line: bool
) -> None:
    info = await stream_of(source, "host")
    journal = fake_home_assistant.journal("host")
    checkpoint = (await fetch(source, info)).checkpoint
    added = journal.append(
        *(
            f"entry {n} " + ("x" * 440 + "\n  " + "y" * 440 if multi_line else "x" * 890)
            for n in range(40)
        )
    )
    read: list[str] = []
    for _ in range(40):
        batch = await fetch(source, info, checkpoint, max_bytes=8192)
        assert sum(len(line.text.encode()) for line in batch.lines) <= 8192
        read += got(batch)
        checkpoint = batch.checkpoint
        if not batch.truncated:
            break
    assert read == texts(added)
    assert cursor_of(checkpoint) == added[-1].cursor


async def test_an_entry_larger_than_the_byte_cap_is_cut_and_passed(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "core")
    journal = fake_home_assistant.journal("core")
    checkpoint = (await fetch(source, info)).checkpoint
    added = journal.append("\n".join(f"line {n} " + "z" * 100 for n in range(30)), "after it")
    first = await fetch(source, info, checkpoint, max_bytes=1024)
    assert first.truncated and got(first) == texts(added[:1])[: len(first.lines)]
    second = await fetch(source, info, first.checkpoint, max_bytes=1024)
    assert got(second) == ["after it"]


@pytest.mark.parametrize("target", ["supervisor", "core", "host"])
async def test_a_cursor_the_journal_does_not_hold_is_a_position_lost(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant, target: str
) -> None:
    info = await stream_of(source, target)
    # A cursor of another journal: the Supervisor answers it with its own tail and a 200, the
    # other journals with a 400. The runner then reads on from the last event it counted.
    other = fake_home_assistant.journal("addons/example_mqtt").entries[5].cursor
    with pytest.raises(PositionLost) as lost:
        await fetch(source, info, bogus(other))
    assert str(lost.value) == POSITION_LOST
    assert lost.value.__context__ is None and lost.value.__cause__ is None


async def test_a_400_on_the_cursor_s_own_entry_is_a_position_lost_however_short_it_lasts(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    good = make_source(fake_home_assistant)
    info = await stream_of(good, "core")
    first = await fetch(good, info)
    await good.aclose()
    refusing = Refusing(r"entries=[^:]+:0:1")
    src = make_source(fake_home_assistant, transport=refusing)
    try:
        with pytest.raises(PositionLost):
            await fetch(src, info, first.checkpoint)
        assert refusing.refused
        # Cleared: the same checkpoint reads on.
        added = fake_home_assistant.journal("core").append("after the reset")
        assert got(await fetch(src, info, first.checkpoint)) == texts(added)
    finally:
        await src.aclose()


@pytest.mark.parametrize(
    "pattern",
    [
        # The newest entry is found by the one before it, then the one after that.
        r"entries=:-1:1",
        r"entries=[^:]+:1:1",
    ],
)
async def test_a_400_fixing_the_newest_entry_is_an_error_of_the_read(
    fake_home_assistant: FakeHomeAssistant, pattern: str
) -> None:
    good = make_source(fake_home_assistant)
    info = await stream_of(good, "core")
    first = await fetch(good, info)
    await good.aclose()
    for checkpoint in (first.checkpoint, None):
        refusing = Refusing(pattern)
        src = make_source(fake_home_assistant, transport=refusing)
        try:
            with pytest.raises(SourceUnreachable) as failed:
                await fetch(src, info, checkpoint)
        finally:
            await src.aclose()
        assert refusing.refused
        assert str(failed.value) == BAD_RESPONSE
        assert not isinstance(failed.value, ConnectionLost)


async def test_text_without_a_cursor_is_an_error_of_the_read_and_an_empty_answer_is_not(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    good = make_source(fake_home_assistant)
    info = await stream_of(good, "core")
    await good.aclose()
    for body, fails in (("Connection reset by peer.\n", True), ("", False)):

        def answer(_: httpx.Request, body: str = body) -> httpx.Response:
            return httpx.Response(200, text=body)

        src = make_source(fake_home_assistant, transport=httpx.MockTransport(answer))
        try:
            if fails:
                with pytest.raises(SourceUnreachable) as failed:
                    await fetch(src, info)
                assert str(failed.value) == BAD_RESPONSE
            else:
                assert (await fetch(src, info)).lines == []
        finally:
            await src.aclose()


async def test_a_checkpoint_the_source_did_not_write_is_refused(
    source: HomeAssistantSource,
) -> None:
    info = await stream_of(source, "core")
    for checkpoint in [
        "",
        "[]",
        '{"out": 1, "err": 2}',
        bogus("a:b"),
        '{"cursor": 1, "read": true}',
    ]:
        with pytest.raises(InvalidCheckpoint):
            await fetch(source, info, checkpoint)


async def test_a_restart_goes_on_from_the_old_boots_cursor_into_the_new_boot(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "supervisor")
    journal = fake_home_assistant.journal("supervisor")
    first = await fetch(source, info)
    end_of_old = journal.append("the last words of the old boot")
    await fake_home_assistant.restart(entries=40)
    info = await stream_of(source, "supervisor")
    second = await fetch(source, info, first.checkpoint)
    assert got(second) == texts(end_of_old + journal.entries)
    assert cursor_of(second.checkpoint) == journal.entries[-1].cursor
    assert not any("/boots/" in r.path for r in fake_home_assistant.requests)


async def test_a_stream_first_read_just_after_a_restart_reads_the_end_of_the_last_boot(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    await fetch(source, await stream_of(source, "core"))
    await fake_home_assistant.restart(entries=TAIL + 100)
    host = await stream_of(source, "host")
    journal = fake_home_assistant.journal("host")
    previous = journal.boot_entries(-1)
    assert previous is not None
    batch = await fetch(source, host)
    assert got(batch) == texts(previous[-PREVIOUS_BOOT_ENTRIES - 1 :] + journal.entries[-TAIL:])


async def test_a_tail_that_reaches_into_the_last_boot_needs_no_read_of_it(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    await fetch(source, await stream_of(source, "core"))
    await fake_home_assistant.restart(entries=20)
    host = await stream_of(source, "host")
    batch = await fetch(source, host)
    assert got(batch) == texts(fake_home_assistant.journal("host").every_entry[-TAIL:])
    assert not any("/boots/" in r.path for r in fake_home_assistant.requests)


async def test_a_new_stream_on_a_fresh_source_reads_only_its_tail(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    await fake_home_assistant.restart(entries=TAIL + 100)
    batch = await fetch(source, await stream_of(source, "host"))
    assert len(batch.lines) == TAIL


async def test_an_empty_journal_has_nothing_to_read_until_it_has(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    journal = fake_home_assistant.add_addon("example_quiet", "Example quiet")
    journal.entries.clear()
    info = await stream_of(source, "addon:example_quiet")
    first = await fetch(source, info)
    assert first.lines == [] and not first.truncated
    added = journal.append("only entry")
    second = await fetch(source, info, first.checkpoint)
    assert got(second) == ["only entry"]
    assert cursor_of(second.checkpoint) == added[0].cursor
    third = await fetch(source, info, second.checkpoint)
    assert third.lines == [] and third.checkpoint == second.checkpoint


async def test_an_addon_removed_after_the_listing_reads_nothing_and_keeps_its_checkpoint(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "addon:example_mqtt")
    first = await fetch(source, info)
    fake_home_assistant.remove_addon("example_mqtt")
    second = await fetch(source, info, first.checkpoint)
    assert second.lines == [] and second.checkpoint == first.checkpoint
    # Nothing was read, so nothing says the add-on was quiet.
    assert second.unavailable and not first.unavailable
    afresh = await fetch(source, info)
    assert afresh.lines == [] and afresh.unavailable


# Times


async def test_lines_take_their_own_time_or_the_one_before_in_the_sources_zone(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    # The fallback is far from the instance's own zone, which the listing replaces it with.
    src = make_source(fake_home_assistant, zone="Asia/Tokyo")
    try:
        info = await stream_of(src, "core")
        journal = fake_home_assistant.journal("core")
        first = await fetch(src, info)
        journal.append(
            "untimed, so it takes the pass's start",
            "\x1b[31m2026-11-16 12:00:00.250 ERROR (MainThread) [example] failed\x1b[0m",
            "Traceback (most recent call last):",
            "2026-11-16T12:00:05+01:00 with its own zone",
        )
        batch = await fetch(src, info, first.checkpoint)
    finally:
        await src.aclose()
    noon = int(datetime(2026, 11, 16, 12, tzinfo=UTC).timestamp()) * 1_000_000_000
    assert [line.ts_ns for line in batch.lines] == [
        PASS_NS,
        noon + 250_000_000,
        noon + 250_000_000,
        noon - 3600 * 1_000_000_000 + 5_000_000_000,
    ]


@pytest.mark.parametrize(
    "hostile",
    [
        "2026-01-01 00:00:00+99:99 an offset no clock has",
        "2026-01-01T00:00:00-25 another",
        "2026-02-30 00:00:00 a day February lacks",
        "9999-12-31T23:59:59+14:00 the far future",
        "0001-01-01T00:00:00-14:00 before any epoch",
        "1999-12-31 23:59:59 before 2000",
    ],
)
async def test_a_line_whose_time_cannot_be_believed_is_dated_by_the_line_before(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant, hostile: str
) -> None:
    info = await stream_of(source, "core")
    journal = fake_home_assistant.journal("core")
    first = await fetch(source, info)
    added = journal.append(
        "2026-11-16 12:00:00.000 ERROR (MainThread) [example] before",
        f"Traceback (most recent call last):\n{hostile}",
        "after",
    )
    second = await fetch(source, info, first.checkpoint)
    assert got(second) == texts(added)
    noon = int(datetime(2026, 11, 16, 12, tzinfo=UTC).timestamp()) * 1_000_000_000
    assert {line.ts_ns for line in second.lines} == {noon}
    later = journal.append("and the stream reads on")
    third = await fetch(source, info, second.checkpoint)
    assert got(third) == texts(later)


async def test_a_first_read_starts_after_the_time_it_is_given(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "host")
    journal = fake_home_assistant.journal("host")
    whole = await fetch(source, info)
    cut_at = whole.lines[-11].ts_ns
    batch = await source.fetch_logs(
        info,
        checkpoint=None,
        start_ns=cut_at,
        limit=100_000,
        max_line_bytes=LINE_BYTES,
        max_bytes=BUDGET,
    )
    assert got(batch) == texts(journal.entries[-10:])
    assert batch.checkpoint == whole.checkpoint


# The logs view


async def test_the_logs_view_reads_the_newest_entries_of_a_target(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    journal = fake_home_assistant.journal("host")
    read = await source.read_logs(
        "host", since_ns=0, until_ns=None, tail=10, max_line_bytes=LINE_BYTES
    )
    assert [line.text for line in read.lines] == texts(journal.entries[-10:])
    assert read.cut
    [one] = (
        await source.read_logs("host", since_ns=0, until_ns=None, tail=1, max_line_bytes=LINE_BYTES)
    ).lines
    assert one.text == texts(journal.entries[-1:])[0]


async def test_the_logs_view_dates_lines_without_a_time_by_the_dated_line_before_or_after(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    await source.list_streams()
    journal = fake_home_assistant.journal("core")
    journal.append(
        "  the end of an old traceback",
        "RuntimeError: an old failure",
        "2026-11-16 08:00:00.000 ERROR (MainThread) [example] dated",
        "  undated after it",
    )
    read = await source.read_logs(
        "core", since_ns=0, until_ns=None, tail=4, max_line_bytes=LINE_BYTES
    )
    eight = int(datetime(2026, 11, 16, 8, tzinfo=UTC).timestamp()) * 1_000_000_000
    # Old lines stay old however often they are read, rather than taking the time of the read.
    assert [line.ts_ns for line in read.lines] == [eight] * 4
    addon = fake_home_assistant.add_addon("example_plain", "Example plain")
    addon.entries.clear()
    addon.append("no time here", "nor here")
    read = await source.read_logs(
        "addons/example_plain", since_ns=0, until_ns=None, tail=4, max_line_bytes=LINE_BYTES
    )
    assert [line.ts_ns for line in read.lines] == [PASS_NS, PASS_NS]


async def test_the_logs_view_asks_the_supervisor_for_at_most_its_entries(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    journal = fake_home_assistant.journal("host")
    read = await source.read_logs(
        "host", since_ns=0, until_ns=None, tail=2000, max_line_bytes=LINE_BYTES
    )
    assert [line.text for line in read.lines] == texts(journal.entries[-VIEW_ENTRIES:])
    assert read.cut
    ranges = [r.range for r in fake_home_assistant.requests if r.path == "/api/hassio/host/logs"]
    assert ranges[0] == f"entries=:-{VIEW_ENTRIES - 1}:{VIEW_ENTRIES}"


async def test_the_logs_view_keeps_the_lines_inside_the_window(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    await source.list_streams()
    journal = fake_home_assistant.journal("host")
    full = await source.read_logs(
        "host", since_ns=0, until_ns=None, tail=10, max_line_bytes=LINE_BYTES
    )
    times = [line.ts_ns for line in full.lines]
    read = await source.read_logs(
        "host", since_ns=times[2], until_ns=times[6], tail=10, max_line_bytes=LINE_BYTES
    )
    assert [line.text for line in read.lines] == texts(journal.entries[-7:-3])
    assert not read.cut


async def test_the_logs_view_of_a_short_journal_is_not_cut(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    journal = fake_home_assistant.add_addon("example_short", "Example short")
    journal.entries.clear()
    journal.append("one", "two", "three")
    read = await source.read_logs(
        "addons/example_short", since_ns=0, until_ns=None, tail=10, max_line_bytes=LINE_BYTES
    )
    assert [line.text for line in read.lines] == ["one", "two", "three"]
    assert not read.cut


@pytest.mark.parametrize(
    "target", ["addons/example_gone", "addons/../core", "addons/..", "addons/.", "nothing", ""]
)
@pytest.mark.parametrize("tail", [1, 10])
async def test_the_logs_view_of_a_target_that_does_not_exist_is_gone(
    source: HomeAssistantSource, target: str, tail: int
) -> None:
    with pytest.raises(ContainerGone):
        await source.read_logs(target, since_ns=0, until_ns=None, tail=tail, max_line_bytes=99)


# Failures


async def test_a_refused_token_makes_the_source_unreachable_without_trying_again(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    src = make_source(fake_home_assistant, token="wrong-ha-token-not-real")  # noqa: S106
    try:
        with pytest.raises(ConnectionLost) as listing:
            await src.list_streams()
        assert str(listing.value) == AUTH
        assert listing.value.__context__ is None and listing.value.__cause__ is None
        assert len(fake_home_assistant.requests) == 1
        assert fake_home_assistant.commands == []
        good = make_source(fake_home_assistant)
        info = await stream_of(good, "core")
        await good.aclose()
        fake_home_assistant.requests.clear()
        with pytest.raises(ConnectionLost) as reading:
            await fetch(src, info)
        assert str(reading.value) == AUTH
        assert len(fake_home_assistant.requests) == 1
    finally:
        await src.aclose()


async def test_a_revoked_token_makes_the_source_unreachable(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "core")
    fake_home_assistant.refuse_token = True
    for attempt in (source.list_streams(), fetch(source, info)):
        with pytest.raises(ConnectionLost) as failed:
            await attempt
        assert str(failed.value) == AUTH


async def test_a_home_assistant_that_has_stopped_ends_the_pass(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "core")
    first = await fetch(source, info)
    await fake_home_assistant.stop()
    with pytest.raises(ConnectionLost) as reading:
        await fetch(source, info, first.checkpoint)
    assert str(reading.value) == UNREACHABLE
    with pytest.raises(ConnectionLost) as listing:
        await source.list_streams()
    assert str(listing.value) == UNREACHABLE


async def test_a_websocket_closed_mid_listing_ends_the_pass_and_the_next_opens_a_new_one(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.drop_next_command = True
    with pytest.raises(ConnectionLost) as failed:
        await source.list_streams()
    assert str(failed.value) == UNREACHABLE
    assert len(await source.list_streams()) == 4


async def test_a_failing_home_assistant_ends_the_pass_with_a_plain_sentence(
    source: HomeAssistantSource, fake_home_assistant: FakeHomeAssistant
) -> None:
    info = await stream_of(source, "core")
    first = await fetch(source, info)
    fake_home_assistant.failing = True
    # A 500 on a log read ends the source's pass, since every other stream would fail alike.
    with pytest.raises(ConnectionLost) as reading:
        await fetch(source, info, first.checkpoint)
    assert str(reading.value) == BAD_RESPONSE
    # A command answered with an error is a plain failure, which ends the listing all the same.
    with pytest.raises(SourceUnreachable) as listing:
        await source.list_streams()
    assert str(listing.value) == BAD_RESPONSE
    fake_home_assistant.failing = False
    added = fake_home_assistant.journal("core").append("after the failure")
    again = await fetch(source, info, first.checkpoint)
    assert got(again) == texts(added)


@pytest.mark.parametrize(
    "pattern",
    [
        # The look past the limit, and the read itself: both after the cursor was checked.
        r"entries=[^:]+:(?:[2-9]|\d{2,}):1",
        r"entries=[^:]+:0:(?:[2-9]|\d{2,})",
    ],
)
async def test_a_cursor_refused_after_it_was_checked_reads_nothing_and_keeps_the_checkpoint(
    fake_home_assistant: FakeHomeAssistant, pattern: str
) -> None:
    good = make_source(fake_home_assistant)
    info = await stream_of(good, "core")
    first = await fetch(good, info)
    await good.aclose()
    fake_home_assistant.journal("core").append("new")
    refusing = Refusing(pattern)
    src = make_source(fake_home_assistant, transport=refusing)
    try:
        with pytest.raises(SourceUnreachable) as failed:
            await fetch(src, info, first.checkpoint)
        assert refusing.refused
        assert str(failed.value) == BAD_RESPONSE
        assert not isinstance(failed.value, ConnectionLost)
        assert got(await fetch(src, info, first.checkpoint)) == ["new"]
    finally:
        await src.aclose()


async def test_a_command_that_writes_is_refused_before_it_is_sent(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    client = HaClient(fake_home_assistant.base_url, TOKEN)
    try:
        for command in (
            {"type": "call_service", "domain": "light", "service": "turn_off"},
            {"type": "supervisor/api", "endpoint": "/addons/example_mqtt/stop", "method": "post"},
            {"type": "supervisor/api", "endpoint": "/addons"},
        ):
            with pytest.raises(ValueError, match="read-only"):
                await client.ws(command)
    finally:
        await client.aclose()
    assert fake_home_assistant.requests == []


async def test_a_redirect_is_not_followed(fake_home_assistant: FakeHomeAssistant) -> None:
    def redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://example.org/elsewhere"})

    src = make_source(fake_home_assistant, transport=httpx.MockTransport(redirect))
    try:
        good = make_source(fake_home_assistant)
        info = await stream_of(good, "core")
        await good.aclose()
        with pytest.raises(SourceUnreachable) as failed:
            await fetch(src, info)
    finally:
        await src.aclose()
    assert str(failed.value) == BAD_RESPONSE


async def test_a_redirect_of_the_websocket_handshake_is_not_followed(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    # The second address is a Home Assistant that would ask for the token at once.
    elsewhere: list[bytes] = []

    async def other(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        elsewhere.append(await reader.read(65536))
        writer.close()

    second = await asyncio.start_server(other, "127.0.0.1", 0)
    second_port = second.sockets[0].getsockname()[1]
    received: list[bytes] = []

    async def redirect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.readuntil(b"\r\n\r\n"))
        location = f"ws://127.0.0.1:{second_port}/api/websocket"
        writer.write(
            f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n\r\n".encode()
        )
        await writer.drain()
        writer.close()

    first = await asyncio.start_server(redirect, "127.0.0.1", 0)
    first_port = first.sockets[0].getsockname()[1]
    client = HaClient(f"http://127.0.0.1:{first_port}", TOKEN)
    try:
        with pytest.raises(ConnectionLost):
            await client.ws({"type": "get_config"})
        # Long enough for a connection that was made to have been accepted.
        await asyncio.sleep(0.1)
    finally:
        await client.aclose()
        for server in (first, second):
            server.close()
            await server.wait_closed()
    assert len(received) == 1
    assert elsewhere == []
    assert not any(TOKEN.encode() in sent for sent in received)


async def test_a_home_assistant_that_never_answers_times_out(
    fake_home_assistant: FakeHomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_client, "REQUEST_TIMEOUT", 0.2)
    monkeypatch.setattr(ha_client, "COMMAND_TIMEOUT", 0.2)
    good = make_source(fake_home_assistant)
    info = await stream_of(good, "core")
    await good.aclose()
    held: list[asyncio.StreamWriter] = []

    async def accept(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    src = HomeAssistantSource(
        f"http://127.0.0.1:{port}", TOKEN, time_zone_fallback="UTC", settings=PipelineSettings()
    )
    try:
        for attempt in (src.list_streams(), fetch(src, info)):
            with pytest.raises(ConnectionLost) as failed:
                await attempt
            assert str(failed.value) == TIMEOUT
    finally:
        await src.aclose()
        for writer in held:
            writer.close()
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, headers={"x-first-cursor": "s=1:0:1"}, text="a cursor with colons"),
        httpx.Response(429, text="slow down"),
    ],
)
async def test_an_answer_out_of_shape_is_a_plain_sentence(
    fake_home_assistant: FakeHomeAssistant, answer: httpx.Response
) -> None:
    good = make_source(fake_home_assistant)
    info = await stream_of(good, "core")
    await good.aclose()
    src = make_source(fake_home_assistant, transport=httpx.MockTransport(lambda _: answer))
    try:
        with pytest.raises(SourceUnreachable) as failed:
            await fetch(src, info)
    finally:
        await src.aclose()
    assert str(failed.value) == BAD_RESPONSE
    assert not isinstance(failed.value, ConnectionLost)


async def test_a_zone_that_does_not_exist_falls_back_to_utc(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    fake_home_assistant.journal("host").append("2026-11-16 12:00:00 without a zone")
    src = make_source(fake_home_assistant, zone="Example/Nowhere")
    try:
        read = await src.read_logs("host", since_ns=0, until_ns=None, tail=1, max_line_bytes=99)
    finally:
        await src.aclose()
    noon = int(datetime(2026, 11, 16, 12, tzinfo=UTC).timestamp()) * 1_000_000_000
    assert [line.ts_ns for line in read.lines] == [noon]


# What is sent


async def test_only_reads_are_sent_and_the_token_is_never_logged(
    fake_home_assistant: FakeHomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    src = make_source(fake_home_assistant)
    try:
        streams = await src.list_streams()
        checkpoints = {}
        for info in streams:
            checkpoints[info.key] = (await fetch(src, info, limit=200)).checkpoint
        for info in streams:
            fake_home_assistant.journal(info.container_id).append("one more")
            await fetch(src, info, checkpoints[info.key], limit=200)
        with pytest.raises(PositionLost):
            await fetch(
                src, streams[1], bogus(fake_home_assistant.journal("host").entries[0].cursor)
            )
        await fake_home_assistant.restart(entries=TAIL + 10)
        await src.list_streams()
        await fetch(src, streams[2])
        await src.read_logs("core", since_ns=0, until_ns=None, tail=5, max_line_bytes=99)
        await src.read_logs("core", since_ns=0, until_ns=None, tail=1, max_line_bytes=99)
        await src.health()
        fake_home_assistant.refuse_token = True
        with pytest.raises(ConnectionLost):
            await src.list_streams()
        with pytest.raises(ConnectionLost):
            await fetch(src, streams[0])
    finally:
        await src.aclose()
    requests = fake_home_assistant.requests
    assert {r.method for r in requests} == {"GET"}
    assert not any(r.path.endswith("/follow") for r in requests)
    ranges = [r.range for r in requests if r.path != "/api/websocket"]
    assert ranges and all(r is not None and ALLOWED_RANGE.fullmatch(r) for r in ranges)
    assert any("/boots/-1" in r.path for r in requests)
    assert {c["type"] for c in fake_home_assistant.commands} == COMMANDS
    assert all(
        c.get("method") == "get"
        for c in fake_home_assistant.commands
        if c["type"] == "supervisor/api"
    )
    assert caplog.records
    for record in caplog.records:
        assert TOKEN not in record.getMessage()
        assert TOKEN not in repr(record.args)
    assert TOKEN not in caplog.text
