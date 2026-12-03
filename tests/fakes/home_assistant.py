"""A fake Home Assistant OS for tests: the REST API and the WebSocket API that Panoptes reads, in
memory and served by Uvicorn on a free local port.

It copies what a probe of a real instance found, the traps included: the Supervisor's own
endpoints refuse a user token over REST, logs are plain text whatever the `Accept`, a log range
counts in journal entries with arithmetic that is easy to get wrong, `entries=:-0:` is the whole
journal, and the Supervisor answers a cursor it does not hold with its tail instead of a 400.

Every slug, name, address, version and line here is synthetic.
"""

import asyncio
import contextlib
import itertools
import json
import re
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import uvicorn
from starlette.websockets import WebSocket, WebSocketDisconnect

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

TOKEN = "test-ha-token-not-real"  # noqa: S105  (made up for the tests)

# What the Supervisor reads when a log request has no Range.
DEFAULT_LINES = 100
# Long enough that a read of the whole journal cannot pass for a tail.
JOURNAL_SIZE = 3000
PREVIOUS_BOOT_SIZE = 200

_START = datetime(2026, 11, 16, tzinfo=UTC)
_STEP = timedelta(seconds=1)
# A reboot leaves a gap, as a real one does.
_BOOT_GAP = timedelta(minutes=5)

_RANGE = re.compile(r"entries=(?P<cursor>[^:]*):(?P<skip>-?\d+):(?P<count>\d*)")
_LOGS = re.compile(
    r"/api/hassio/(?P<target>core|supervisor|host|addons/[^/]+)/logs"
    r"(?P<boots>/boots(?:/(?P<boot>[^/]+))?)?(?P<follow>/follow)?"
)


@dataclass(frozen=True)
class Entry:
    cursor: str
    boot: str
    # One line, or several when the entry is a traceback or a message with newlines in it.
    text: str


@dataclass(frozen=True)
class HttpRequest:
    method: str
    path: str
    query: str
    # Lower-case names, as HTTP has them, without `authorization`.
    headers: dict[str, str]

    @property
    def range(self) -> str | None:
        return self.headers.get("range")

    @property
    def accept(self) -> str | None:
        return self.headers.get("accept")


@dataclass
class Version:
    version: str
    version_latest: str

    @property
    def update_available(self) -> bool:
        return self.version != self.version_latest


@dataclass
class Addon:
    slug: str
    name: str
    state: str = "started"
    version: str = "1.0.0"
    version_latest: str = "1.0.0"

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "slug": self.slug,
            "description": f"A synthetic add-on, {self.name}.",
            "advanced": False,
            "stage": "stable",
            "version": self.version,
            "version_latest": self.version_latest,
            "update_available": self.version != self.version_latest,
            "available": True,
            "detached": False,
            "homeassistant": None,
            "state": self.state,
            "repository": "core",
            "build": False,
            "url": "https://example.org/addons",
            "icon": False,
            "logo": False,
            "system_managed": False,
        }


class Journal:
    """One target's journal: its entries for each boot, the current boot last."""

    def __init__(self, fake: FakeHomeAssistant, kind: str, number: int) -> None:
        self._fake = fake
        self._kind = kind
        self._seqnum_id = f"5e{number:030x}"
        self._seq = 0
        self._by_boot: dict[str, list[Entry]] = {}

    @property
    def entries(self) -> list[Entry]:
        """The current boot's entries."""
        return self._by_boot.setdefault(self._fake.boot, [])

    @property
    def every_entry(self) -> list[Entry]:
        """Every boot's entries, oldest first: the one sequence that `…/logs` reads, so that a
        cursor from an earlier boot is still found and a read from it runs on into the next."""
        return [entry for boot in self._fake.boots for entry in self._by_boot.get(boot, [])]

    def boot_entries(self, offset: int) -> list[Entry] | None:
        """The entries of a boot as the Supervisor numbers them: 0 the current one, -1 the one
        before, and 1 the oldest."""
        boots = self._fake.boots
        index = len(boots) - 1 + offset if offset <= 0 else offset - 1
        if not 0 <= index < len(boots):
            return None
        return self._by_boot.setdefault(boots[index], [])

    def append(self, *texts: str) -> list[Entry]:
        added = []
        for text in texts:
            when = self._fake.tick()
            self._seq += 1
            boot = self._fake.boot
            realtime = _micros(when)
            monotonic = realtime - self._fake.boot_timestamp_us
            cursor = (
                f"s={self._seqnum_id};i={self._seq:x};b={boot};"
                f"m={monotonic:x};t={realtime:x};x={self._seq:016x}"
            )
            entry = Entry(cursor=cursor, boot=boot, text=text)
            self.entries.append(entry)
            added.append(entry)
        return added

    def seed(self, count: int) -> None:
        for _ in range(count):
            # The time `append` is about to give the entry.
            self.append(_line(self._kind, self._seq + 1, self._fake.now + _STEP))


class FakeHomeAssistant:
    def __init__(self) -> None:
        self.token = TOKEN
        self.refuse_token = False
        # While this is set every HTTP request answers 500 and every WebSocket command a
        # `result` with `success: false`.
        self.failing = False
        # The next WebSocket command closes its session unanswered.
        self.drop_next_command = False
        # The next WebSocket command of this type closes its session unanswered.
        self.drop_command: str | None = None
        # WebSocket commands, by type, that answer a `result` with `success: false`.
        self.failing_commands: set[str] = set()
        # Given a log request's target and Range, whether to answer it 400, as the Supervisor
        # does when its connection to the journal is reset before the first line.
        self.refuse_logs: Callable[[str, str | None], bool] | None = None
        # Targets whose log requests answer 404 for now, as an endpoint that is missing for a
        # moment.
        self.missing_logs: set[str] = set()
        # Given a log request's Range, how many seconds to wait before answering it, as a
        # Supervisor on small hardware takes to serve a long range.
        self.slow_logs: Callable[[str | None], float] | None = None
        # What `get_config` says of Home Assistant: `NOT_RUNNING`, `STARTING`, `RUNNING` or
        # `STOPPING`.
        self.core_state = "RUNNING"

        self.requests: list[HttpRequest] = []
        # Every WebSocket command after `auth`, as sent.
        self.commands: list[dict[str, Any]] = []

        self.core = Version("2026.11.1", "2026.11.1")
        self.os = Version("17.0", "17.0")
        self.supervisor = Version("2026.11.0", "2026.11.0")
        self.addons: dict[str, Addon] = {}

        self.repairs: list[dict[str, Any]] = [
            repair("example_deprecated_yaml"),
            repair("example_integration_failing", severity="error", is_fixable=True),
        ]
        self.config_entries: list[dict[str, Any]] = [
            config_entry("entry0001", "example_mqtt_bridge", "Example broker"),
            config_entry("entry0002", "example_weather", "Example forecast", state="setup_retry"),
            config_entry(
                "entry0003",
                "example_heating",
                "Example thermostat",
                state="setup_error",
                reason="Synthetic setup failure",
            ),
            config_entry("entry0004", "example_lights", "Example lamps", state="not_loaded"),
        ]
        self.devices: list[dict[str, Any]] = [
            device("device0001", "Example lamp", ["entry0004"], labels=["example_living_room"]),
            device("device0002", "Example thermostat", ["entry0003"]),
        ]
        self.entities: list[dict[str, Any]] = [
            entity("light.example_lamp", "device0001", labels=["example_living_room"]),
            entity("climate.example_thermostat", "device0002"),
            entity("sensor.example_hidden", None, hidden_by="user"),
        ]
        self.labels: list[dict[str, Any]] = [label("example_living_room", "Living room")]
        self.states: list[dict[str, Any]] = [
            state("light.example_lamp", "on"),
            state("climate.example_thermostat", "unavailable"),
        ]
        self.traces: list[dict[str, Any]] = [
            trace("automation", "example_morning", "run0001", "finished"),
            trace("automation", "example_night", "run0002", "error"),
            trace("automation", "example_night", "run0003", "failed_conditions"),
            trace("script", "example_scene", "run0004", "finished"),
        ]

        self.now = _START
        self.boots: list[str] = []
        self._boot_starts: list[datetime] = []
        self._journals: dict[str, Journal] = {}
        # Never reused, so that an add-on added after one was removed has a journal of its own.
        self._numbers = itertools.count(1)
        self._new_boot()
        for target in ("core", "supervisor", "host"):
            self._journals[target] = Journal(self, target, next(self._numbers))
        for addon in (
            Addon("example_mqtt", "Example MQTT broker"),
            Addon("example_editor", "Example editor", "stopped", "2.0.0", "2.1.0"),
        ):
            self.addons[addon.slug] = addon
            self._journals[f"addons/{addon.slug}"] = Journal(self, "addon", next(self._numbers))
        self._seed(PREVIOUS_BOOT_SIZE)
        self._new_boot()
        self._seed(JOURNAL_SIZE)

        self._sockets: set[WebSocket] = set()
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None
        self.base_url = ""
        self.ws_url = ""

    # What a test changes

    @property
    def ha_version(self) -> str:
        return self.core.version

    @property
    def boot(self) -> str:
        return self.boots[-1]

    @property
    def boot_timestamp_us(self) -> int:
        return _micros(self._boot_starts[-1])

    def journal(self, target: str) -> Journal:
        """`core`, `supervisor`, `host` or `addons/<slug>`."""
        return self._journals[target]

    def tick(self) -> datetime:
        self.now += _STEP
        return self.now

    def add_addon(
        self,
        slug: str,
        name: str,
        state: str = "started",
        version: str = "1.0.0",
        version_latest: str = "1.0.0",
    ) -> Journal:
        self.addons[slug] = Addon(slug, name, state, version, version_latest)
        journal = Journal(self, "addon", next(self._numbers))
        self._journals[f"addons/{slug}"] = journal
        journal.seed(JOURNAL_SIZE)
        return journal

    def remove_addon(self, slug: str) -> None:
        del self.addons[slug]
        del self._journals[f"addons/{slug}"]

    async def restart(self, entries: int = JOURNAL_SIZE) -> None:
        """Reboot the host: a new boot id, the current journals become boot -1, and every
        WebSocket session is closed."""
        # The new boot first, so that a client reconnecting the moment its session closes
        # finds the host already rebooted.
        self.now += _BOOT_GAP
        self._new_boot()
        self._seed(entries)
        for socket in list(self._sockets):
            with contextlib.suppress(RuntimeError):
                await socket.close(code=1012)

    def _new_boot(self) -> None:
        self.boots.append(f"b0{len(self.boots) + 1:030x}")
        self._boot_starts.append(self.now)

    def _seed(self, count: int) -> None:
        # Round the journals, so that their times interleave as a real host's do.
        for _ in range(count):
            for journal in self._journals.values():
                journal.seed(1)

    # Serving

    async def start(self) -> None:
        config = uvicorn.Config(
            self._app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            lifespan="off",
            interface="asgi3",
            ws="websockets-sansio",
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        while not self._server.started:
            if self._task.done():
                self._task.result()
            await asyncio.sleep(0.01)
        port = self._server.servers[0].sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self.ws_url = f"ws://127.0.0.1:{port}/api/websocket"

    async def stop(self) -> None:
        if self._server is not None and self._task is not None:
            self._server.should_exit = True
            self._server.force_exit = True
            await self._task

    async def _app(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        self.requests.append(
            HttpRequest(
                # A WebSocket's handshake is a GET too, and is recorded with the rest.
                method=scope.get("method", "GET"),
                path=scope["path"],
                query=scope["query_string"].decode(),
                headers={k: v for k, v in headers.items() if k != "authorization"},
            )
        )
        if scope["type"] == "websocket":
            await self._websocket(WebSocket(scope, receive, send))
            return
        assert scope["type"] == "http"
        while (await receive()).get("more_body"):
            pass
        if self.slow_logs is not None and _LOGS.fullmatch(scope["path"]):
            await asyncio.sleep(self.slow_logs(headers.get("range")))
        status, content_type, body, extra = self._respond(scope["method"], scope["path"], headers)
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", content_type.encode()), *extra],
            }
        )
        await send({"type": "http.response.body", "body": body})

    def _respond(
        self, method: str, path: str, headers: dict[str, str]
    ) -> tuple[int, str, bytes, list[tuple[bytes, bytes]]]:
        if self.failing:
            return _text(500, "500 Internal Server Error")
        if self.refuse_token or headers.get("authorization") != f"Bearer {self.token}":
            return _text(401, "401: Unauthorized")
        if method != "GET":
            return _text(405, "405: Method Not Allowed")
        if path == "/api/":
            return _json({"message": "API running."})
        if path == "/api/config":
            return _json(self._config())
        if logs := _LOGS.fullmatch(path):
            return self._logs(logs, headers.get("range"))
        if path.startswith("/api/hassio/"):
            # The Supervisor's own endpoints are for the frontend's admin session alone.
            return _text(401, "401: Unauthorized")
        return _text(404, "404: Not Found")

    def _logs(
        self, match: re.Match[str], range_: str | None
    ) -> tuple[int, str, bytes, list[tuple[bytes, bytes]]]:
        target = match["target"]
        if match["follow"]:
            # The real one streams for ever; nothing in Panoptes may ask for it.
            return _text(405, "405: Method Not Allowed")
        journal = self._journals.get(target)
        if journal is None or target in self.missing_logs:
            return _text(404, "404: Not Found")
        if self.refuse_logs is not None and self.refuse_logs(target, range_):
            return _text(400, "Connection reset by peer.")
        if match["boots"] and match["boot"] is None:
            # Probed for core and supervisor; the add-ons' answer is a guess.
            if target != "host":
                return _text(401, "401: Unauthorized")
            count = len(self.boots)
            listed = {str(-age): self.boots[count - 1 - age] for age in range(count)}
            return _json({"result": "ok", "data": {"boots": listed}})
        entries: list[Entry] | None = journal.every_entry
        if match["boot"] is not None:
            try:
                entries = journal.boot_entries(int(match["boot"]))
            except ValueError:
                entries = None
            if entries is None:
                # A guess: the probe read only boots/-1.
                return _text(400, "Invalid boot.")
        assert entries is not None
        chosen = _select(entries, range_)
        if chosen is None:
            if target != "supervisor":
                return _text(400, "Failed to seek to cursor.")
            chosen = entries[-DEFAULT_LINES:]
        body = "".join(f"{entry.text}\n" for entry in chosen).encode()
        extra = [(b"x-first-cursor", chosen[0].cursor.encode())] if chosen else []
        return 200, "text/plain", body, extra

    def _config(self) -> dict[str, Any]:
        return {
            "latitude": 0.0,
            "longitude": 0.0,
            "elevation": 0,
            "unit_system": {"length": "km", "temperature": "°C"},
            "location_name": "Example Home",
            "time_zone": "Europe/London",
            "components": ["example_mqtt_bridge", "example_weather", "hassio", "repairs"],
            "config_dir": "/config",
            "allowlist_external_dirs": [],
            "allowlist_external_urls": [],
            "version": self.ha_version,
            "config_source": "storage",
            "recovery_mode": False,
            "state": self.core_state,
            "external_url": None,
            "internal_url": "http://192.0.2.10:8123",
            "currency": "EUR",
            "country": None,
            "language": "en",
            "safe_mode": False,
            "debug": False,
            "radius": 100,
        }

    # WebSocket

    async def _websocket(self, socket: WebSocket) -> None:
        if socket.url.path != "/api/websocket":
            await socket.close(code=1008)
            return
        await socket.accept()
        self._sockets.add(socket)
        try:
            await self._session(socket)
        # KeyError is Starlette's answer to a binary frame where it expects text.
        except WebSocketDisconnect, ValueError, KeyError:
            pass
        finally:
            self._sockets.discard(socket)

    async def _session(self, socket: WebSocket) -> None:
        await socket.send_json({"type": "auth_required", "ha_version": self.ha_version})
        auth = await socket.receive_json()
        if (
            self.refuse_token
            or not isinstance(auth, dict)
            or auth.get("type") != "auth"
            or auth.get("access_token") != self.token
        ):
            await socket.send_json(
                {"type": "auth_invalid", "message": "Invalid access token or password"}
            )
            await socket.close()
            return
        await socket.send_json({"type": "auth_ok", "ha_version": self.ha_version})
        last_id = 0
        while True:
            message = await socket.receive_json()
            self.commands.append(message)
            kind = message.get("type") if isinstance(message, dict) else None
            if self.drop_next_command or (kind is not None and kind == self.drop_command):
                self.drop_next_command = False
                self.drop_command = None
                await socket.close(code=1011)
                return
            id_ = message.get("id") if isinstance(message, dict) else None
            if self.failing or kind in self.failing_commands:
                await socket.send_json(_error(id_, "unknown_error", "Synthetic failure."))
                continue
            if not isinstance(id_, int):
                await socket.send_json(
                    _error(id_, "invalid_format", "Message incorrectly formatted.")
                )
                continue
            if id_ <= last_id:
                await socket.send_json(
                    _error(id_, "id_reuse", "Identifier values have to increase.")
                )
                continue
            last_id = id_
            await socket.send_json(self._command(id_, message))

    def _command(self, id_: int, message: dict[str, Any]) -> dict[str, Any]:
        match message.get("type"):
            case "get_config":
                return _result(id_, self._config())
            case "supervisor/api":
                return self._supervisor_api(id_, message)
            case "repairs/list_issues":
                return _result(id_, {"issues": self.repairs})
            case "config_entries/get":
                domain = message.get("domain")
                return _result(
                    id_, [e for e in self.config_entries if domain in (None, e["domain"])]
                )
            case "config/device_registry/list":
                return _result(id_, self.devices)
            case "config/entity_registry/list":
                return _result(id_, self.entities)
            case "config/label_registry/list":
                return _result(id_, self.labels)
            case "get_states":
                return _result(id_, self.states)
            case "trace/list":
                domain = message.get("domain")
                if domain not in ("automation", "script"):
                    return _error(id_, "invalid_format", "Unknown trace domain.")
                item = message.get("item_id")
                return _result(
                    id_,
                    [
                        t
                        for t in self.traces
                        if t["domain"] == domain and item in (None, t["item_id"])
                    ],
                )
        return _error(id_, "unknown_command", "Unknown command.")

    def _supervisor_api(self, id_: int, message: dict[str, Any]) -> dict[str, Any]:
        # Home Assistant itself takes any method here and passes it on; the fake refuses
        # anything but a read so that a test fails if Panoptes ever sends one.
        if message.get("method", "get") != "get":
            return _error(id_, "not_allowed", "The fake Home Assistant takes only get.")
        match message.get("endpoint"):
            case "/addons":
                return _result(id_, {"addons": [a.summary() for a in self.addons.values()]})
            case "/core/info":
                return _result(id_, self._core_info())
            case "/os/info":
                return _result(
                    id_,
                    {
                        **_versions(self.os),
                        "board": "generic-x86-64",
                        "boot": "A",
                        "data_disk": "/dev/sda8",
                        "boot_slots": {},
                    },
                )
            case "/supervisor/info":
                return _result(
                    id_,
                    {
                        **_versions(self.supervisor),
                        "channel": "stable",
                        "arch": "amd64",
                        "supported": True,
                        "healthy": True,
                        "ip_address": "192.0.2.2",
                        "timezone": "Europe/London",
                        "logging": "info",
                        "debug": False,
                        "diagnostics": False,
                        "auto_update": True,
                        "country": None,
                        "wait_boot": 5,
                    },
                )
            case "/host/info":
                return _result(id_, self._host_info())
        return _error(id_, "unknown_error", "The Supervisor does not know this endpoint.")

    def _core_info(self) -> dict[str, Any]:
        return {
            **_versions(self.core),
            "arch": "amd64",
            "machine": "generic-x86-64",
            "ip_address": "192.0.2.3",
            "image": "example/home-assistant",
            "boot": True,
            "port": 8123,
            "ssl": False,
            "watchdog": True,
            "audio_input": None,
            "audio_output": None,
            "backups_exclude_database": False,
        }

    def _host_info(self) -> dict[str, Any]:
        return {
            "agent_version": "1.7.0",
            "apparmor_version": "3.1.0",
            "chassis": "embedded",
            "virtualization": "",
            "cpe": "cpe:2.3:o:example:os:17.0:*:*:*:*:*:*:*",
            "deployment": "production",
            "disk_free": 20.0,
            "disk_total": 30.0,
            "disk_used": 10.0,
            "disk_life_time": None,
            "features": ["reboot", "shutdown", "services", "hostname", "timedate", "os"],
            "hostname": "ha-example",
            "llmnr_hostname": "ha-example",
            "kernel": "6.12.0",
            "operating_system": f"Example OS {self.os.version}",
            "timezone": "Europe/London",
            "dt_utc": self.now.isoformat(),
            "dt_synchronized": True,
            "use_ntp": True,
            "startup_time": 12.5,
            "boot_timestamp": self.boot_timestamp_us,
            "broadcast_llmnr": True,
            "broadcast_mdns": True,
        }


# Builders for a test's own records, each in the shape Home Assistant gives it


def repair(issue_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "breaks_in_ha_version": None,
        "created": "2026-11-15T08:00:00+00:00",
        "dismissed_version": None,
        "domain": "example_integration",
        "ignored": False,
        "is_fixable": False,
        "issue_domain": None,
        "issue_id": issue_id,
        "learn_more_url": None,
        "severity": "warning",
        "translation_key": issue_id,
        "translation_placeholders": None,
        **fields,
    }


def config_entry(
    entry_id: str, domain: str, title: str, state: str = "loaded", **fields: Any
) -> dict[str, Any]:
    return {
        "entry_id": entry_id,
        "domain": domain,
        "title": title,
        "source": "user",
        "state": state,
        "supports_options": False,
        "supports_remove_device": False,
        "supports_unload": True,
        "supports_reconfigure": False,
        "pref_disable_new_entities": False,
        "pref_disable_polling": False,
        "disabled_by": None,
        "reason": None,
        "error_reason_translation_key": None,
        "error_reason_translation_placeholders": None,
        "num_subentries": 0,
        **fields,
    }


def device(device_id: str, name: str, config_entries: list[str], **fields: Any) -> dict[str, Any]:
    return {
        "id": device_id,
        "name": name,
        "name_by_user": None,
        "area_id": None,
        "labels": [],
        "disabled_by": None,
        "config_entries": config_entries,
        "manufacturer": "Example",
        "model": "Synthetic",
        "sw_version": None,
        "entry_type": None,
        "via_device_id": None,
        **fields,
    }


def entity(entity_id: str, device_id: str | None, **fields: Any) -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "device_id": device_id,
        "config_entry_id": None,
        "platform": "example",
        "name": None,
        "original_name": None,
        "area_id": None,
        "labels": [],
        "disabled_by": None,
        "hidden_by": None,
        "entity_category": None,
        "icon": None,
        "id": f"id-{entity_id}",
        "unique_id": f"unique-{entity_id}",
        **fields,
    }


def label(label_id: str, name: str, **fields: Any) -> dict[str, Any]:
    return {
        "label_id": label_id,
        "name": name,
        "color": None,
        "icon": None,
        "description": None,
        "created_at": 0.0,
        "modified_at": 0.0,
        **fields,
    }


def state(entity_id: str, value: str, **fields: Any) -> dict[str, Any]:
    when = "2026-11-16T00:00:00+00:00"
    return {
        "entity_id": entity_id,
        "state": value,
        "attributes": {},
        "last_changed": when,
        "last_updated": when,
        "last_reported": when,
        "context": {"id": f"context-{entity_id}", "parent_id": None, "user_id": None},
        **fields,
    }


def trace(
    domain: str, item_id: str, run_id: str, script_execution: str | None, **fields: Any
) -> dict[str, Any]:
    record = {
        "domain": domain,
        "item_id": item_id,
        "run_id": run_id,
        "state": "stopped",
        "script_execution": script_execution,
        "timestamp": {
            "start": "2026-11-16T06:00:00+00:00",
            "finish": "2026-11-16T06:00:01+00:00",
        },
        "last_step": "action/0",
        "error": "Synthetic error" if script_execution == "error" else None,
        "context": {"id": f"context-{run_id}", "parent_id": None, "user_id": None},
    }
    if domain == "automation":
        record["trigger"] = "time pattern"
    return {**record, **fields}


def _versions(version: Version) -> dict[str, Any]:
    return {
        "version": version.version,
        "version_latest": version.version_latest,
        "update_available": version.update_available,
    }


def _select(entries: list[Entry], range_: str | None) -> list[Entry] | None:
    """The entries a range names, or None for one the journal refuses."""
    if range_ is None:
        return entries[-DEFAULT_LINES:]
    match = _RANGE.fullmatch(range_)
    if match is None:
        # A guess: the probe sent no malformed range, an empty `entries=` among them.
        return None
    skip = int(match["skip"])
    if cursor := match["cursor"]:
        at = next((i for i, e in enumerate(entries) if e.cursor == cursor), None)
        if at is None:
            return None
        start = at + skip
    elif skip < 0:
        # Only a negative skip counts back from the newest: `-0` is zero, so `:-0:` is read
        # from the oldest and returns the whole journal.
        start = len(entries) - 1 + skip
    else:
        start = skip
    start = max(start, 0)
    # A count of 0 reading to the end is a guess; the probe sent none.
    count = int(match["count"] or 0)
    return entries[start : start + count] if count else entries[start:]


def _line(kind: str, n: int, when: datetime) -> str:
    stamp = when.strftime("%Y-%m-%d %H:%M:%S.") + f"{when.microsecond // 1000:03d}"
    iso = when.isoformat(timespec="seconds")
    match kind:
        case "host":
            precise = when.isoformat(timespec="microseconds")
            return f"{precise} ha-example systemd[1]: Synthetic unit {n} started."
        case "supervisor":
            return (
                f"\x1b[32m{stamp} INFO (MainThread) [supervisor.example]"
                f" Synthetic message {n}\x1b[0m"
            )
        case "core":
            # Most of what core writes to the journal carries no time: tracebacks and the
            # lines that continue a message.
            match n % 6:
                case 0:
                    return (
                        f"\x1b[31m{stamp} ERROR (MainThread) [homeassistant.components.example]"
                        f" Synthetic error {n}\x1b[0m"
                    )
                case 1:
                    return "Traceback (most recent call last):"
                case 2:
                    return f'  File "/usr/src/example/component.py", line {n % 90 + 10}, in update'
                case 3:
                    return f"RuntimeError: Synthetic failure {n}"
                case 4:
                    return f"Synthetic warning {n}\n  continued on a second line"
                case _:
                    return f"  synthetic detail {n}"
        case _:
            match n % 4:
                case 0:
                    return f"\x1b[32m{iso} INFO Synthetic add-on message {n}\x1b[0m"
                case 1:
                    return f"[{when:%H:%M:%S}] INFO: Synthetic add-on message {n}"
                case 2:
                    return f"{iso} Synthetic add-on line {n}"
                case _:
                    return "s6-rc: info: service example successfully started"


def _micros(when: datetime) -> int:
    return int(when.timestamp()) * 1_000_000 + when.microsecond


def _text(status: int, body: str) -> tuple[int, str, bytes, list[tuple[bytes, bytes]]]:
    return status, "text/plain", body.encode(), []


def _json(body: Any) -> tuple[int, str, bytes, list[tuple[bytes, bytes]]]:
    return 200, "application/json", json.dumps(body).encode(), []


def _result(id_: int, result: Any) -> dict[str, Any]:
    return {"id": id_, "type": "result", "success": True, "result": result}


def _error(id_: Any, code: str, message: str) -> dict[str, Any]:
    return {
        "id": id_,
        "type": "result",
        "success": False,
        "error": {"code": code, "message": message},
    }
