"""Milestone 4's "done when", over the fakes and through the HTTP app: the owner adds Home
Assistant in the setup wizard after a test that passes, and the hub, on the test's clock, lists
every stream beside the Docker host's and reads each incrementally (what is new once and nothing
twice, across a restart too), raises each health check as an issue of the source and clears it
once Home Assistant is clean, records a version change and shows it with the issue, and keeps the
token out of every response, log record and file, and Home Assistant to reads."""

import logging
import re
from datetime import datetime, timedelta
from typing import Any

import pyotp
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, csrf_headers
from fakes.docker import FakeContainer, FakeDocker
from fakes.home_assistant import (
    TOKEN,
    FakeHomeAssistant,
    config_entry,
    device,
    entity,
    label,
    repair,
    state,
    trace,
)
from panoptes.config import Settings
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.docker import DockerSource
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.store import pipeline as store
from panoptes.store.settings import PipelineSettings

MIN = 60_000
USERNAME = "owner"
PASSWORD = "a synthetic passphrase for the journey"  # noqa: S105  (made up for the test)
WRONG_TOKEN = "test-ha-token-wrong-not-real"  # noqa: S105  (made up for the test)

# The only commands Panoptes may send to Home Assistant, all of which read.
READS = {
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
# A range always names a positive count, or is the single entry at a cursor.
RANGE = re.compile(r"entries=(?:[^:]+:\d+:[1-9]\d*|:-[1-9]\d*:[1-9]\d*)")
# The entries of a first read, of which the journals hold many times more.
FIRST_READ = PipelineSettings().first_read_entries
STREAMS = {"Home Assistant Core", "Supervisor", "Home Assistant OS", "Example MQTT broker"}

REPAIR = "A repair is open in Home Assistant: example_domain, example_issue"
INTEGRATION = "An integration is not working in Home Assistant: Example heating"
DEVICE = "A device is offline in Home Assistant: Example lamp"
GARDEN = "A device is offline in Home Assistant: Example garden light"
BRIDGE = "Many devices of an integration are offline in Home Assistant: Example bridge"
AUTOMATION = "An automation failed in Home Assistant: example_night"
SCRIPT = "A script failed in Home Assistant: example_scene"
# What is wrong until it is put right, and what a failed run was, told once.
STANDING = {REPAIR, INTEGRATION, DEVICE, BRIDGE}
# A device offline may be rebooting, so it is told once a second pass finds it still offline.
HELD = {DEVICE, BRIDGE}
RUNS = {AUTOMATION, SCRIPT}
CHECKS = STANDING | RUNS


@pytest.fixture
def clock(fake_home_assistant: FakeHomeAssistant) -> Clock:
    # The hub's clock runs with the fake's, a minute ahead of the newest entry, so that every
    # entry is already in the past.
    return Clock(millis(fake_home_assistant.now) + MIN)


def millis(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def unhealthy(fake: FakeHomeAssistant) -> None:
    """One of each of the findings, in the shape Home Assistant gives them."""
    fake.repairs = [repair("example_issue", domain="example_domain")]
    fake.config_entries = [
        config_entry("entry0001", "example_mqtt_bridge", "Example broker"),
        config_entry(
            "entry0002",
            "example_heating",
            "Example heating",
            state="setup_error",
            reason="Synthetic setup failure",
        ),
        config_entry("entry0003", "example_bridge", "Example bridge"),
    ]
    fake.labels = [label("expected_offline", "Expected offline")]
    fake.devices = [
        device("device0001", "Example lamp", ["entry0001"]),
        # Offline as it should be, and said so with the label the setting names.
        device("device0002", "Example garden light", ["entry0001"], labels=["expected_offline"]),
    ]
    fake.entities = [
        entity("light.example_lamp", "device0001"),
        entity("light.example_garden", "device0002"),
    ]
    fake.states = [
        state("light.example_lamp", "unavailable"),
        state("light.example_garden", "unavailable"),
    ]
    # A bridge down takes all its devices with it, which is one finding and not twelve.
    for n in range(12):
        fake.devices.append(device(f"sensor{n:02d}", f"Example sensor {n}", ["entry0003"]))
        fake.entities.append(entity(f"sensor.example_{n}", f"sensor{n:02d}"))
        fake.states.append(state(f"sensor.example_{n}", "unavailable"))
    moment = fake.now.isoformat()
    when = {"start": moment, "finish": moment}
    fake.traces = [
        trace("automation", "example_night", "run0001", "error", timestamp=when),
        trace("script", "example_scene", "run0002", "error", timestamp=when),
    ]


def put_right(fake: FakeHomeAssistant) -> None:
    fake.repairs = []
    fake.config_entries[1]["state"] = "loaded"
    for record in fake.states:
        record["state"] = "on"


class Journey:
    """The owner's browser, and the hub's passes on the test's clock."""

    def __init__(
        self,
        app: FastAPI,
        client: AsyncClient,
        clock: Clock,
        engine: AsyncEngine,
        ha: FakeHomeAssistant,
        docker: FakeDocker,
    ) -> None:
        self.app = app
        self.client = client
        self.clock = clock
        self.engine = engine
        self.ha = ha
        self.docker = docker
        self.container = FakeContainer(id="ab" * 32, name="app")
        self.bodies: list[str] = []
        self._docker_ns = 0

    async def call(self, method: str, path: str, body: Any = None, status: int = 200) -> Any:
        headers = await csrf_headers(self.client)
        r = await self.client.request(method, path, json=body, headers=headers)
        assert r.status_code == status, r.text
        self.bodies.append(r.text)
        return r.json() if r.content else None

    async def read(self, path: str, **params: Any) -> Any:
        r = await self.client.get(path, params=params)
        assert r.status_code == 200, r.text
        self.bodies.append(r.text)
        return r.json()

    async def run(self) -> RunSummary:
        """One pass of the hub's schedule, as the live sources hold them."""
        self.clock.now_ms = millis(self.ha.now) + MIN

        async def once(engine: AsyncEngine, sources: Any, *, requested: bool = False) -> RunSummary:
            return await run_once(
                engine, sources, now_ms=self.clock.now_ms, box=BOX, requested=requested
            )

        live = self.app.state.live_sources
        summary: RunSummary = await live.runs(once)(self.engine, live.opened)
        assert summary.errors == ()
        return summary

    def log(self, target: str, level: str, text: str) -> None:
        """An entry of a journal as its own source writes one: core and the Supervisor with their
        Python logging format, the host with journald's, an add-on with its own."""
        when = self.ha.now + timedelta(seconds=1)
        stamp = when.strftime("%Y-%m-%d %H:%M:%S.") + f"{when.microsecond // 1000:03d}"
        match target:
            case "core":
                line = f"{stamp} {level} (MainThread) [homeassistant.components.example] {text}"
            case "supervisor":
                line = f"{stamp} {level} (MainThread) [supervisor.example] {text}"
            case "host":
                stamp = when.isoformat(timespec="microseconds")
                line = f"{stamp} ha-example systemd[1]: {level}: {text}"
            case _:
                line = f"{when.isoformat(timespec='seconds')} {level} {text}"
        self.ha.journal(target).append(line)

    def fail(self, marker: str, *targets: str, docker: bool = False) -> None:
        for target in targets:
            self.log(target, "ERROR", f"Synthetic failure {marker}")
        if docker:
            self._docker_ns = max(self._docker_ns + 1_000, int(self.ha.now.timestamp() * 1e9))
            text = f"ERROR Synthetic failure {marker}".encode()
            self.container.lines.append((self._docker_ns, False, text))

    async def issues(self, kind: str) -> list[dict[str, Any]]:
        body = await self.read("/api/issues", status="all", kind=kind, limit=200)
        found: list[dict[str, Any]] = body["issues"]
        return found

    async def counts(self, marker: str) -> dict[str, int]:
        """How many times each stream has had the failure, by the stream's name."""
        return {
            i["stream"]["name"]: i["count"]
            for i in await self.issues("log")
            if marker in i["title"]
        }

    async def findings(self) -> dict[str, dict[str, Any]]:
        return {i["title"]: i for i in await self.issues("observation")}

    async def home_assistant(self) -> dict[str, Any]:
        body = await self.read("/api/dashboard")
        [found] = [s for s in body["sources"] if s["kind"] == "home_assistant"]
        assert isinstance(found, dict)
        return found

    async def activity(self) -> list[str]:
        body = await self.read("/api/dashboard")
        return [a["text"] for a in body["activity"]]


@pytest.fixture
async def journey(
    app: FastAPI,
    client: AsyncClient,
    clock: Clock,
    engine: AsyncEngine,
    fake_home_assistant: FakeHomeAssistant,
    docker: tuple[FakeDocker, DockerSource],
    caplog: pytest.LogCaptureFixture,
) -> Journey:
    caplog.set_level(logging.DEBUG)
    fake_docker, _ = docker
    return Journey(app, client, clock, engine, fake_home_assistant, fake_docker)


async def test_watching_home_assistant_beside_docker(
    journey: Journey,
    docker: tuple[FakeDocker, DockerSource],
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    j, ha = journey, journey.ha
    live = j.app.state.live_sources
    await live.start()
    # What the app's lifespan does, which the test client does not run.
    j.app.state.sources = live.opened
    try:
        await watch(j, docker, settings)
    finally:
        # The Docker source belongs to the fixture.
        live.opened.pop(next(i for i, s in live.opened.items() if isinstance(s, DockerSource)))
        await live.close()

    # Home Assistant was only ever read.
    assert {r.method for r in ha.requests} == {"GET"}
    assert not [r for r in ha.requests if r.path.endswith("/follow")]
    logs = [r for r in ha.requests if r.path.startswith("/api/hassio/")]
    assert logs
    assert {r.accept for r in logs} == {"text/plain"}
    assert all(r.range is not None and RANGE.fullmatch(r.range) for r in logs)
    assert {c["type"] for c in ha.commands} <= READS
    assert {c.get("method") for c in ha.commands if c["type"] == "supervisor/api"} == {"get"}

    # The token went nowhere but to Home Assistant, sealed at rest.
    # The log holds the requests, so that its silence about the token means something.
    assert f"GET {ha.base_url}/api/hassio/core/logs" in caplog.text
    for secret in (TOKEN, WRONG_TOKEN):
        assert not [b for b in j.bodies if secret in b]
        assert secret not in caplog.text
    stored = b"".join(p.read_bytes() for p in settings.database_path.parent.glob("panoptes.db*"))
    assert stored
    assert TOKEN.encode() not in stored


async def watch(j: Journey, docker: tuple[FakeDocker, DockerSource], settings: Settings) -> None:
    ha, client = j.ha, j.client
    unhealthy(ha)

    # 1. The wizard: the account, then Home Assistant after a test that passes.
    r = await j.call(
        "POST",
        "/api/setup/account",
        {"setup_code": j.app.state.setup_code, "username": USERNAME, "password": PASSWORD},
    )
    code = pyotp.TOTP(r["secret"]).at(j.clock.now_ms // 1000)
    await j.call("POST", "/api/setup/second-factor", {"code": code})
    test = "/api/sources/home-assistant/test"
    refused = await j.call("POST", test, {"url": ha.base_url, "token": WRONG_TOKEN})
    assert refused["outcome"] == "failed"
    assert await j.call("POST", test, {"url": ha.base_url, "token": TOKEN}) == {
        "outcome": "passed",
        "part": None,
        "sentence": None,
    }
    added = await j.call(
        "POST",
        "/api/setup/home-assistant",
        {"name": "Home", "url": ha.base_url, "token": TOKEN},
        status=201,
    )
    assert (added["kind"], added["name"], added["url"], added["token_set"]) == (
        "home_assistant",
        "Home",
        ha.base_url,
        True,
    )
    await j.call("POST", "/api/setup/finish", status=204)
    assert (await client.get("/api/auth/state")).json()["setup_complete"] is True

    # The wizard opened the source in the hub, on the test's clock; Docker is the fixture's.
    [source] = j.app.state.live_sources.opened.values()
    assert isinstance(source, HomeAssistantSource)
    source._clock = lambda: j.clock.now_ms * 1_000_000
    start_ms = millis(ha.now) - 10 * MIN
    async with j.engine.begin() as conn:
        docker_id = await store.ensure_local_source(conn, None, start_ms, start_ms)
    j.app.state.live_sources.opened[docker_id] = docker[1]
    docker[0].add(j.container)
    j.container.lines.append((start_ms * 1_000_000, False, b"INFO Synthetic start"))

    # 2. The first pass lists every stream that is running and reads the end of each.
    first = await j.run()
    # The Supervisor, the host and the add-on read the newest 501 entries each, one event for
    # each, and Docker its one line. Core's tracebacks and continued lines join the entry before
    # them, so it reads fewer events than entries, and the journals' 3 000 are not read.
    quiet = 3 * (FIRST_READ + 1) + 1
    assert quiet < first.events_read <= quiet + FIRST_READ + 1
    watched = await j.home_assistant()
    assert {s["name"] for s in watched["streams"]} == STREAMS
    assert all(s["last_event_ms"] is not None for s in watched["streams"])
    assert watched["state"] != "unreachable"
    listed = {s["kind"]: s for s in (await j.read("/api/sources"))["sources"]}
    assert (listed["home_assistant"]["token_set"], listed["docker_local"]["token_set"]) == (
        True,
        None,
    )
    core = next(s for s in watched["streams"] if s["name"] == "Home Assistant Core")
    viewed = await j.read(f"/api/streams/{core['id']}/logs")
    assert viewed["events"]
    assert (await j.read("/api/diagnostics"))["runs"]
    found = await j.findings()
    assert set(found) == CHECKS - HELD
    assert {i["stream"] for i in found.values()} == {None}
    assert {i["source"]["name"] for i in found.values()} == {"Home"}
    # The garden light is offline, and labelled as expected to be.
    assert GARDEN not in found

    # 3. What is new is read once: on every stream, and never again.
    j.fail("alpha", "core", "supervisor", "host", "addons/example_mqtt", docker=True)
    second = await j.run()
    assert second.events_read == 5
    found = await j.findings()
    assert set(found) == CHECKS
    names = {*STREAMS, "app"}
    assert await j.counts("alpha") == dict.fromkeys(names, 1)
    third = await j.run()
    assert third.events_read == 0
    assert await j.counts("alpha") == dict.fromkeys(names, 1)

    # 4. An add-on that starts is read from its first read; one that keeps on is read as before.
    ha.addons["example_editor"].state = "started"
    j.fail("charlie", "core", "core", "addons/example_mqtt")
    four = await j.run()
    # The three entries, and the add-on's own first read, which is the newest 501 entries and
    # not its whole journal.
    assert four.events_read == 3 + FIRST_READ + 1
    assert {s["name"] for s in (await j.home_assistant())["streams"]} == STREAMS | {
        "Example editor"
    }
    assert await j.counts("charlie") == {"Home Assistant Core": 2, "Example MQTT broker": 1}
    assert (await j.run()).events_read == 0
    assert await j.counts("charlie") == {"Home Assistant Core": 2, "Example MQTT broker": 1}

    # 5. A version change is recorded as an update and shown with the issue it comes with.
    ha.core.version = "2026.11.2"
    ha.addons["example_mqtt"].version = "1.1.0"
    j.fail("delta", "core")
    await j.run()
    [delta] = [i for i in await j.issues("log") if "delta" in i["title"]]
    detail = await j.read(f"/api/issues/{delta['id']}")
    updates = [c["detail"] for c in detail["changes"] if c["kind"] == "updated"]
    assert updates == [{"from": "2026.11.1", "to": "2026.11.2"}]
    activity = await j.activity()
    assert "Home Assistant Core updated from 2026.11.1 to 2026.11.2" in activity
    assert "Example MQTT broker updated from 1.0.0 to 1.1.0" in activity
    assert (await j.run()).events_read == 0

    # 6. A restart: what was written before it and was not read comes by the cursor, through
    # the end of the boot that ended, then the new boot's, each once.
    earlier = {m: await j.counts(m) for m in ("alpha", "charlie", "delta")}
    j.fail("echo", "core", "supervisor", "host", "addons/example_mqtt")
    await ha.restart(entries=10)
    j.fail("foxtrot", "core", "supervisor", "host", "addons/example_mqtt")
    before = len(ha.requests)
    restart = await j.run()
    # Only what the restart left unread: the entries of echo and foxtrot, and the ten each
    # journal wrote after the restart. A source that lost its cursor would read its tail again,
    # and count what it had counted.
    assert restart.events_read == 52
    for marker, counts in earlier.items():
        assert await j.counts(marker) == counts
    assert not [r for r in ha.requests[before:] if "/boots/" in r.path]
    for marker in ("echo", "foxtrot"):
        assert await j.counts(marker) == dict.fromkeys(
            ("Home Assistant Core", "Supervisor", "Home Assistant OS", "Example MQTT broker"), 1
        )
    again = await j.run()
    assert again.events_read == 0
    assert await j.counts("echo") == await j.counts("foxtrot")

    # 7. A finding that stands is the one issue, however many passes have seen it. A failed run
    # is told once, and is let go once passes have gone by without another.
    after = await j.findings()
    assert {t: after[t]["id"] for t in STANDING} == {t: found[t]["id"] for t in STANDING}
    assert {after[t]["status"] for t in STANDING} <= {"new", "untriaged", "open"}
    assert {after[t]["status"] for t in RUNS} == {"resolved"}

    # 8. The label that excuses a device is a setting: change it and the garden light is news.
    patch = "/api/settings/pipeline"
    await j.call("PATCH", patch, {"ha_expected_offline_label": "away"})
    await j.run()
    assert GARDEN not in await j.findings()
    await j.run()
    assert GARDEN in await j.findings()
    await j.call("PATCH", patch, {"ha_expected_offline_label": "expected_offline"})
    await j.run()
    await j.run()
    assert (await j.findings())[GARDEN]["status"] == "resolved"

    # 9. Home Assistant put right: each finding clears after clean passes, and not before.
    put_right(ha)
    await j.run()
    one_clean = await j.findings()
    assert {t for t, i in one_clean.items() if i["status"] != "resolved"} == STANDING
    await j.run()
    cleared = await j.findings()
    assert set(cleared) == CHECKS | {GARDEN}
    assert {i["status"] for i in cleared.values()} == {"resolved"}
    watched = await j.home_assistant()
    assert watched["error"] is None
    assert (await j.read("/api/issues", status="open", kind="observation"))["issues"] == []
