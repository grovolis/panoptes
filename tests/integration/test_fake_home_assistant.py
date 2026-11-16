"""The fake Home Assistant's own contract: what later tests rely on it to copy from a real
Home Assistant OS, the traps included."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from fakes.home_assistant import (
    DEFAULT_LINES,
    JOURNAL_SIZE,
    TOKEN,
    FakeHomeAssistant,
    repair,
)

AUTH = {"Authorization": f"Bearer {TOKEN}"}
LOG_TARGETS = ["core", "supervisor", "host", "addons/example_mqtt"]


@pytest.fixture
async def http(fake_home_assistant: FakeHomeAssistant) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=fake_home_assistant.base_url, headers=AUTH) as client:
        yield client


async def logs(
    http: httpx.AsyncClient, target: str, range_: str | None = None, suffix: str = ""
) -> httpx.Response:
    headers = {} if range_ is None else {"Range": range_}
    return await http.get(f"/api/hassio/{target}/logs{suffix}", headers=headers)


def lines_of(response: httpx.Response) -> list[str]:
    return response.text.splitlines()


def texts(fake: FakeHomeAssistant, target: str) -> list[str]:
    return [entry.text for entry in fake.journal(target).entries]


def body_of(entries: list[str]) -> str:
    return "".join(f"{text}\n" for text in entries)


# REST


async def test_api_and_config_answer_json(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    root = await http.get("/api/")
    assert root.status_code == 200
    assert root.json() == {"message": "API running."}
    config = (await http.get("/api/config")).json()
    for key in ("version", "time_zone", "state", "safe_mode", "recovery_mode", "components"):
        assert key in config
    assert config["version"] == fake_home_assistant.ha_version
    assert config["state"] == "RUNNING"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer another-token-not-real"}])
async def test_a_request_without_the_token_is_refused(
    fake_home_assistant: FakeHomeAssistant, headers: dict[str, str]
) -> None:
    async with httpx.AsyncClient(base_url=fake_home_assistant.base_url) as client:
        assert (await client.get("/api/config", headers=headers)).status_code == 401
        assert (await client.get("/api/hassio/core/logs", headers=headers)).status_code == 401


@pytest.mark.parametrize(
    "path",
    [
        "/api/hassio/supervisor/info",
        "/api/hassio/core/info",
        "/api/hassio/os/info",
        "/api/hassio/host/info",
        "/api/hassio/addons",
        "/api/hassio/info",
        "/api/hassio/core/logs/boots",
        "/api/hassio/supervisor/logs/boots",
    ],
)
async def test_what_a_user_token_cannot_reach_over_rest_answers_401(
    http: httpx.AsyncClient, path: str
) -> None:
    assert (await http.get(path)).status_code == 401


async def test_an_unknown_path_answers_404(http: httpx.AsyncClient) -> None:
    assert (await http.get("/api/states/example")).status_code == 404


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
async def test_anything_but_get_is_refused_and_recorded(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant, method: str
) -> None:
    response = await http.request(method, "/api/hassio/core/logs")
    assert response.status_code == 405
    assert fake_home_assistant.requests[-1].method == method


# Logs: what an answer looks like


@pytest.mark.parametrize("accept", [None, "text/plain", "text/x-log", "application/json"])
async def test_logs_are_plain_text_whatever_the_accept(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant, accept: str | None
) -> None:
    headers = {"Range": "entries=:-2:"}
    if accept is not None:
        headers["Accept"] = accept
    response = await http.get("/api/hassio/core/logs", headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain"
    assert response.text == body_of(texts(fake_home_assistant, "core")[-3:])
    assert response.headers["x-first-cursor"] == (
        fake_home_assistant.journal("core").entries[-3].cursor
    )
    assert not any(name.startswith("x-last") for name in response.headers)


@pytest.mark.parametrize("target", LOG_TARGETS)
async def test_every_target_serves_its_own_journal(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant, target: str
) -> None:
    response = await logs(http, target, "entries=:-9:")
    assert response.status_code == 200
    assert response.text == body_of(texts(fake_home_assistant, target)[-10:])


def test_a_cursor_has_the_journald_shape(fake_home_assistant: FakeHomeAssistant) -> None:
    entry = fake_home_assistant.journal("core").entries[0]
    fields = dict(part.split("=", 1) for part in entry.cursor.split(";"))
    assert list(fields) == ["s", "i", "b", "m", "t", "x"]
    assert fields["b"] == entry.boot == fake_home_assistant.boot
    assert all(int(value, 16) >= 0 for value in fields.values())
    host = fake_home_assistant.journal("host").entries[0]
    realtime = int(dict(part.split("=", 1) for part in host.cursor.split(";"))["t"], 16)
    stamp = datetime.fromtimestamp(realtime / 1_000_000, UTC).isoformat(timespec="microseconds")
    assert host.text.startswith(stamp)


def test_journals_are_long_and_hold_the_shapes_of_the_real_lines(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    for target in LOG_TARGETS:
        assert len(fake_home_assistant.journal(target).entries) == JOURNAL_SIZE
    host = texts(fake_home_assistant, "host")
    assert all(line[:4].isdigit() and line[10] == "T" for line in host)
    core = texts(fake_home_assistant, "core")
    assert any(text.startswith("Traceback") for text in core)
    assert any("\n" in text for text in core)
    assert sum(not text[:1].isdigit() and not text.startswith("\x1b") for text in core) > (
        len(core) / 2
    )
    addon = texts(fake_home_assistant, "addons/example_mqtt")
    assert any(text.startswith("\x1b[32m2026-") for text in addon)
    assert any(text.startswith("[") and text[3] == ":" for text in addon)
    assert any(text.startswith("s6-rc") for text in addon)


async def test_an_entry_of_several_lines_is_served_whole(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.journal("core").append("Synthetic failure\n  continued here", "After")
    response = await logs(http, "core", "entries=:-1:")
    assert lines_of(response) == ["Synthetic failure", "  continued here", "After"]


async def test_no_range_reads_the_supervisors_default_tail(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    response = await logs(http, "core")
    assert response.text == body_of(texts(fake_home_assistant, "core")[-DEFAULT_LINES:])


# Logs: the range arithmetic


@pytest.mark.parametrize("n", [1, 4, 99])
async def test_minus_n_open_returns_the_last_n_plus_one_entries(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant, n: int
) -> None:
    response = await logs(http, "core", f"entries=:-{n}:")
    assert response.text == body_of(texts(fake_home_assistant, "core")[-(n + 1) :])


@pytest.mark.parametrize(("n", "k"), [(1, 1), (3, 2), (5, 5), (10, 3)])
async def test_minus_n_k_returns_k_entries_from_n_before_the_newest(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant, n: int, k: int
) -> None:
    every = fake_home_assistant.journal("core").entries
    start = len(every) - 1 - n
    response = await logs(http, "core", f"entries=:-{n}:{k}")
    assert response.text == body_of([entry.text for entry in every[start : start + k]])
    assert response.headers["x-first-cursor"] == every[start].cursor


async def test_minus_one_one_is_the_second_newest(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    response = await logs(http, "core", "entries=:-1:1")
    assert response.text == body_of([texts(fake_home_assistant, "core")[-2]])


@pytest.mark.parametrize("range_", ["entries=:0:1", "entries=:-0:1"])
async def test_zero_one_returns_the_oldest_entry(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant, range_: str
) -> None:
    # The journal runs on across boots, so its oldest entry is the previous boot's first.
    oldest = fake_home_assistant.journal("core").every_entry[0]
    assert oldest.boot == fake_home_assistant.boots[0]
    response = await logs(http, "core", range_)
    assert response.text == body_of([oldest.text])
    assert response.headers["x-first-cursor"] == oldest.cursor


async def test_minus_zero_open_returns_the_whole_journal(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    every = fake_home_assistant.journal("core").every_entry
    response = await logs(http, "core", "entries=:-0:")
    assert response.text == body_of([entry.text for entry in every])
    assert len(every) > DEFAULT_LINES * 10


async def test_a_cursor_counts_entries_from_itself(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    every = fake_home_assistant.journal("core").entries
    cursor = every[1000].cursor

    itself = await logs(http, "core", f"entries={cursor}:0:1")
    assert itself.text == body_of([every[1000].text])
    assert itself.headers["x-first-cursor"] == cursor

    after = await logs(http, "core", f"entries={cursor}:1:1")
    assert after.text == body_of([every[1001].text])
    assert after.headers["x-first-cursor"] == every[1001].cursor

    some = await logs(http, "core", f"entries={cursor}:2:3")
    assert some.text == body_of([entry.text for entry in every[1002:1005]])

    rest = await logs(http, "core", f"entries={cursor}:1:")
    assert rest.text == body_of([entry.text for entry in every[1001:]])


async def test_reading_past_the_newest_is_empty_without_a_first_cursor(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    newest = fake_home_assistant.journal("core").entries[-1].cursor
    response = await logs(http, "core", f"entries={newest}:1:")
    assert response.status_code == 200
    assert response.text == ""
    assert "x-first-cursor" not in response.headers


async def test_appended_entries_follow_the_newest(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    journal = fake_home_assistant.journal("host")
    newest = journal.entries[-1].cursor
    added = journal.append("first new", "second new")
    response = await logs(http, "host", f"entries={newest}:1:")
    assert response.text == "first new\nsecond new\n"
    assert response.headers["x-first-cursor"] == added[0].cursor
    assert added[0].cursor != added[1].cursor


# Logs: a cursor the journal does not hold


@pytest.mark.parametrize("target", ["core", "host", "addons/example_mqtt"])
@pytest.mark.parametrize("cursor", ["not-a-cursor", "s=5e;i=1;b=b0;m=1;t=1;x=1"])
async def test_a_bogus_cursor_answers_400(
    http: httpx.AsyncClient, target: str, cursor: str
) -> None:
    response = await logs(http, target, f"entries={cursor}:1:")
    assert response.status_code == 400
    assert len(response.text) < 100
    assert "x-first-cursor" not in response.headers


async def test_a_cursor_of_another_journal_is_bogus(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    cursor = fake_home_assistant.journal("host").entries[-1].cursor
    assert (await logs(http, "core", f"entries={cursor}:0:1")).status_code == 400


async def test_the_supervisor_answers_a_bogus_cursor_with_its_tail(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    response = await logs(http, "supervisor", "entries=not-a-cursor:1:1")
    assert response.status_code == 200
    every = fake_home_assistant.journal("supervisor").entries
    assert response.text == body_of([entry.text for entry in every[-DEFAULT_LINES:]])
    assert response.headers["x-first-cursor"] == every[-DEFAULT_LINES].cursor


async def test_the_supervisor_answers_a_range_it_cannot_read_with_its_tail(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    # A guess that follows the bogus cursor: the probe sent the supervisor no malformed range.
    response = await logs(http, "supervisor", "entries=:x:1")
    assert response.status_code == 200
    every = fake_home_assistant.journal("supervisor").entries
    assert response.text == body_of([entry.text for entry in every[-DEFAULT_LINES:]])


async def test_the_supervisor_answers_past_its_newest_with_nothing(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    newest = fake_home_assistant.journal("supervisor").entries[-1].cursor
    response = await logs(http, "supervisor", f"entries={newest}:1:")
    assert response.status_code == 200
    assert response.text == ""
    assert "x-first-cursor" not in response.headers


# A guess: the probe sent no malformed range.
@pytest.mark.parametrize("range_", ["lines=10", "entries=", "entries=:x:1", "entries=::"])
async def test_a_range_the_journal_cannot_read_answers_400(
    http: httpx.AsyncClient, range_: str
) -> None:
    assert (await logs(http, "core", range_)).status_code == 400


@pytest.mark.parametrize("target", LOG_TARGETS)
@pytest.mark.parametrize("suffix", ["/follow", "/boots/-1/follow"])
async def test_following_answers_405(http: httpx.AsyncClient, target: str, suffix: str) -> None:
    assert (await logs(http, target, suffix=suffix)).status_code == 405


async def test_an_unknown_add_on_has_no_logs(http: httpx.AsyncClient) -> None:
    assert (await logs(http, "addons/example_missing")).status_code == 404


# Boots


@pytest.mark.parametrize("target", LOG_TARGETS)
async def test_the_previous_boot_serves_its_own_journal(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant, target: str
) -> None:
    previous = fake_home_assistant.journal(target).boot_entries(-1)
    assert previous
    assert all(entry.boot == fake_home_assistant.boots[-2] for entry in previous)
    response = await logs(http, target, "entries=:-0:", suffix="/boots/-1")
    assert response.status_code == 200
    assert response.text == body_of([entry.text for entry in previous])
    assert response.headers["x-first-cursor"] == previous[0].cursor
    current = await logs(http, target, "entries=:-0:1", suffix="/boots/0")
    assert current.headers["x-first-cursor"] == (
        fake_home_assistant.journal(target).entries[0].cursor
    )
    first = await logs(http, target, "entries=:0:1", suffix="/boots/1")
    assert first.headers["x-first-cursor"] == previous[0].cursor


# A guess: the probe read only boots/-1.
@pytest.mark.parametrize("boot", ["-5", "7", "not-a-boot"])
async def test_a_boot_the_journal_does_not_hold_answers_400(
    http: httpx.AsyncClient, boot: str
) -> None:
    assert (await logs(http, "core", "entries=:-1:", suffix=f"/boots/{boot}")).status_code == 400


@pytest.mark.parametrize("target", LOG_TARGETS)
async def test_a_cursor_from_the_previous_boot_reads_on_into_the_current_one(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant, target: str
) -> None:
    previous = fake_home_assistant.journal(target).boot_entries(-1)
    assert previous
    current = fake_home_assistant.journal(target).entries
    cursor = previous[-3].cursor

    itself = await logs(http, target, f"entries={cursor}:0:1")
    assert itself.status_code == 200
    assert itself.text == body_of([previous[-3].text])
    assert itself.headers["x-first-cursor"] == cursor

    across = await logs(http, target, f"entries={cursor}:1:5")
    assert across.text == body_of([entry.text for entry in [*previous[-2:], *current[:3]]])
    assert across.headers["x-first-cursor"] == previous[-2].cursor

    tail = await logs(http, target, "entries=:-4:")
    assert tail.text == body_of([entry.text for entry in current[-5:]])


async def test_the_hosts_boots_are_listed(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    response = await http.get("/api/hassio/host/logs/boots")
    assert response.status_code == 200
    assert response.json() == {
        "result": "ok",
        "data": {
            "boots": {"0": fake_home_assistant.boots[-1], "-1": fake_home_assistant.boots[-2]}
        },
    }


async def test_a_restart_starts_a_new_boot(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    before = fake_home_assistant.boot
    old = fake_home_assistant.journal("core").entries
    async with session(fake_home_assistant) as socket:
        await fake_home_assistant.restart(entries=5)
        with pytest.raises(ConnectionClosed):
            await socket.recv()
    assert fake_home_assistant.boot != before
    assert fake_home_assistant.boots[-2] == before
    current = fake_home_assistant.journal("core").entries
    assert len(current) == 5
    assert all(entry.boot == fake_home_assistant.boot for entry in current)
    onwards = await logs(http, "core", f"entries={old[-1].cursor}:1:")
    assert onwards.text == body_of([entry.text for entry in current])
    assert onwards.headers["x-first-cursor"] == current[0].cursor
    previous = await logs(http, "core", f"entries={old[-1].cursor}:0:1", suffix="/boots/-1")
    assert previous.headers["x-first-cursor"] == old[-1].cursor
    boots = (await http.get("/api/hassio/host/logs/boots")).json()["data"]["boots"]
    assert list(boots) == ["0", "-1", "-2"]
    # The new boot's entries carry on the old one's sequence numbers.
    assert int(current[0].cursor.split(";")[1][2:], 16) > int(old[-1].cursor.split(";")[1][2:], 16)


# Records and switches


async def test_every_request_is_recorded_without_its_authorization(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    await http.get(
        "/api/hassio/core/logs?lines=5", headers={"Range": "entries=:-1:", "Accept": "text/x-log"}
    )
    recorded = fake_home_assistant.requests[-1]
    assert recorded.method == "GET"
    assert recorded.path == "/api/hassio/core/logs"
    assert recorded.query == "lines=5"
    assert recorded.range == "entries=:-1:"
    assert recorded.accept == "text/x-log"
    assert "authorization" not in recorded.headers
    assert TOKEN not in repr(fake_home_assistant.requests)


async def test_refusing_the_token(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.refuse_token = True
    assert (await http.get("/api/config")).status_code == 401
    assert (await logs(http, "core", "entries=:-1:")).status_code == 401


async def test_failing_answers_500(
    http: httpx.AsyncClient, fake_home_assistant: FakeHomeAssistant
) -> None:
    fake_home_assistant.failing = True
    assert (await http.get("/api/config")).status_code == 500
    assert (await logs(http, "core", "entries=:-1:")).status_code == 500
    fake_home_assistant.failing = False
    assert (await http.get("/api/config")).status_code == 200


async def test_failing_makes_websocket_commands_fail(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    async with session(fake_home_assistant) as socket:
        fake_home_assistant.failing = True
        answer = await ask(socket, 1, "get_config")
        assert answer["success"] is False
        assert answer["error"]["code"] == "unknown_error"
        fake_home_assistant.failing = False
        await result(socket, 2, "get_config")


async def test_the_websocket_handshake_is_recorded_without_its_authorization(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    async with connect(fake_home_assistant.ws_url, additional_headers=AUTH):
        pass
    handshake = fake_home_assistant.requests[-1]
    assert handshake.method == "GET"
    assert handshake.path == "/api/websocket"
    assert handshake.headers["upgrade"] == "websocket"
    assert "authorization" not in handshake.headers


# WebSocket


class session:
    """A signed-in WebSocket session."""

    def __init__(self, fake: FakeHomeAssistant, token: str = TOKEN) -> None:
        self._fake = fake
        self._token = token
        self._connection: Any = None

    async def __aenter__(self) -> ClientConnection:
        self._connection = connect(self._fake.ws_url)
        socket: ClientConnection = await self._connection.__aenter__()
        assert json.loads(await socket.recv()) == {
            "type": "auth_required",
            "ha_version": self._fake.ha_version,
        }
        await socket.send(json.dumps({"type": "auth", "access_token": self._token}))
        answer = json.loads(await socket.recv())
        assert answer == {"type": "auth_ok", "ha_version": self._fake.ha_version}
        return socket

    async def __aexit__(self, *exc: object) -> None:
        await self._connection.__aexit__(*exc)


async def ask(socket: ClientConnection, id_: int, type_: str, **fields: Any) -> dict[str, Any]:
    await socket.send(json.dumps({"id": id_, "type": type_, **fields}))
    answer: dict[str, Any] = json.loads(await socket.recv())
    assert answer["id"] == id_
    assert answer["type"] == "result"
    return answer


async def result(socket: ClientConnection, id_: int, type_: str, **fields: Any) -> Any:
    answer = await ask(socket, id_, type_, **fields)
    assert answer["success"] is True
    return answer["result"]


@pytest.mark.parametrize("token", ["another-token-not-real", None])
async def test_a_websocket_with_the_wrong_token_is_refused_and_closed(
    fake_home_assistant: FakeHomeAssistant, token: str | None
) -> None:
    if token is None:
        fake_home_assistant.refuse_token = True
        token = TOKEN
    async with connect(fake_home_assistant.ws_url) as socket:
        json.loads(await socket.recv())
        await socket.send(json.dumps({"type": "auth", "access_token": token}))
        answer = json.loads(await socket.recv())
        assert answer["type"] == "auth_invalid"
        assert token not in answer["message"]
        with pytest.raises(ConnectionClosed):
            await socket.recv()


async def test_get_config(fake_home_assistant: FakeHomeAssistant) -> None:
    async with session(fake_home_assistant) as socket:
        config = await result(socket, 1, "get_config")
    assert config["version"] == fake_home_assistant.ha_version
    assert config["time_zone"] == "Europe/London"


async def test_supervisor_api_serves_the_add_ons_and_versions(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    async with session(fake_home_assistant) as socket:
        addons = await result(socket, 1, "supervisor/api", endpoint="/addons", method="get")
        core = await result(socket, 2, "supervisor/api", endpoint="/core/info", method="get")
        os_ = await result(socket, 3, "supervisor/api", endpoint="/os/info", method="get")
        sup = await result(socket, 4, "supervisor/api", endpoint="/supervisor/info", method="get")
        host = await result(socket, 5, "supervisor/api", endpoint="/host/info")
    by_slug = {addon["slug"]: addon for addon in addons["addons"]}
    assert set(by_slug) == {"example_mqtt", "example_editor"}
    for key in ("name", "state", "version", "version_latest", "update_available"):
        assert key in by_slug["example_mqtt"]
    assert by_slug["example_editor"]["update_available"] is True
    for info in (core, os_, sup):
        assert info["version"]
        assert "version_latest" in info
        assert "update_available" in info
    assert host["boot_timestamp"] == fake_home_assistant.boot_timestamp_us


async def test_supervisor_api_takes_only_get_and_known_endpoints(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    async with session(fake_home_assistant) as socket:
        posted = await ask(socket, 1, "supervisor/api", endpoint="/addons", method="post")
        unknown = await ask(socket, 2, "supervisor/api", endpoint="/backups", method="get")
    assert posted["success"] is False
    assert posted["error"]["code"] == "not_allowed"
    assert unknown["success"] is False
    assert unknown["error"]["code"] == "unknown_error"


async def test_editing_add_ons_and_versions(
    fake_home_assistant: FakeHomeAssistant, http: httpx.AsyncClient
) -> None:
    fake_home_assistant.add_addon("example_backup", "Example backup", state="error")
    fake_home_assistant.remove_addon("example_editor")
    fake_home_assistant.core.version_latest = "2026.12.0"
    async with session(fake_home_assistant) as socket:
        addons = await result(socket, 1, "supervisor/api", endpoint="/addons")
        core = await result(socket, 2, "supervisor/api", endpoint="/core/info")
    assert [addon["slug"] for addon in addons["addons"]] == ["example_mqtt", "example_backup"]
    assert addons["addons"][1]["state"] == "error"
    assert core["version_latest"] == "2026.12.0"
    assert core["update_available"] is True
    assert (await logs(http, "addons/example_backup", "entries=:-1:")).status_code == 200
    assert (await logs(http, "addons/example_editor", "entries=:-1:")).status_code == 404


async def test_repairs_entries_registries_states_and_traces(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    fake_home_assistant.repairs.append(repair("example_new_issue", severity="error"))
    async with session(fake_home_assistant) as socket:
        issues = await result(socket, 1, "repairs/list_issues")
        entries = await result(socket, 2, "config_entries/get")
        devices = await result(socket, 3, "config/device_registry/list")
        entities = await result(socket, 4, "config/entity_registry/list")
        labels = await result(socket, 5, "config/label_registry/list")
        states = await result(socket, 6, "get_states")
        automations = await result(socket, 7, "trace/list", domain="automation")
        scripts = await result(socket, 8, "trace/list", domain="script")
        bad = await ask(socket, 9, "trace/list", domain="light")
    assert issues["issues"][-1]["issue_id"] == "example_new_issue"
    for key in ("domain", "severity", "ignored", "created", "translation_key", "is_fixable"):
        assert key in issues["issues"][0]
    assert {entry["state"] for entry in entries} >= {"loaded", "setup_retry", "setup_error"}
    assert {"entry_id", "domain", "title", "reason", "disabled_by"} <= set(entries[0])
    assert {"id", "name", "name_by_user", "labels", "config_entries"} <= set(devices[0])
    assert {"entity_id", "device_id", "labels", "disabled_by", "hidden_by"} <= set(entities[0])
    assert {"label_id", "name", "color", "icon", "description"} <= set(labels[0])
    assert {"entity_id", "state", "attributes", "last_changed", "context"} <= set(states[0])
    assert {trace["domain"] for trace in automations} == {"automation"}
    assert "error" in {trace["script_execution"] for trace in automations}
    assert {"item_id", "run_id", "state", "timestamp", "last_step"} <= set(automations[0])
    assert {trace["domain"] for trace in scripts} == {"script"}
    assert bad["success"] is False


async def test_an_unknown_command_answers_unknown_command_and_is_recorded(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    async with session(fake_home_assistant) as socket:
        answer = await ask(socket, 1, "call_service", domain="light", service="turn_on")
    assert answer["success"] is False
    assert answer["error"]["code"] == "unknown_command"
    assert fake_home_assistant.commands == [
        {"id": 1, "type": "call_service", "domain": "light", "service": "turn_on"}
    ]


async def test_an_identifier_must_increase(fake_home_assistant: FakeHomeAssistant) -> None:
    async with session(fake_home_assistant) as socket:
        await result(socket, 5, "get_config")
        again = await ask(socket, 5, "get_config")
    assert again["success"] is False
    assert again["error"]["code"] == "id_reuse"


async def test_the_websocket_can_be_dropped_mid_session(
    fake_home_assistant: FakeHomeAssistant,
) -> None:
    async with session(fake_home_assistant) as socket:
        await result(socket, 1, "get_config")
        fake_home_assistant.drop_next_command = True
        await socket.send(json.dumps({"id": 2, "type": "get_states"}))
        with pytest.raises(ConnectionClosed):
            await socket.recv()
    assert fake_home_assistant.drop_next_command is False
    assert [command["id"] for command in fake_home_assistant.commands] == [1, 2]
    async with session(fake_home_assistant) as socket:
        await result(socket, 1, "get_states")
