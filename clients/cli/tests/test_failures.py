"""However a hub, the network or this machine fails pan, it ends with one of its own sentences and
an exit code, never a traceback or a server's words on the terminal."""

import json
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx2
import keyring.backend
import pytest
from keyring.errors import KeyringError

from pan import hub as pan_hub
from pan import main as pan_main
from pan import profiles as pan_profiles
from pan.profiles import Credentials, FileVault, KeyringVault, Profiles

from .conftest import URL, Pan

ESC = "\x1b]0;OWNED\x07\x1b[2J\x1b[8m"
TOKEN = "pno_" + "S" * 43
INIT = {
    "protocolVersion": "2025-11-25",
    "capabilities": {"tools": {}},
    # The version pan itself carries, so that pan, also run as a program, takes the hub as its own.
    "serverInfo": {"name": "panoptes", "version": pan_hub.pan_version()},
}


def unprintable(text: str) -> list[str]:
    return [c for c in text if c != "\n" and (ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0)]


def rpc(id_: object, result: object = None, error: object = None) -> httpx2.Response:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": id_}
    body.update({"error": error} if error is not None else {"result": result})
    return httpx2.Response(200, json=body)


class Hostile(httpx2.AsyncBaseTransport):
    """A server that answers the handshake as a hub would, then whatever `answer` makes of a
    request: it may answer anything at all."""

    def __init__(self, answer: Callable[[str, object], httpx2.Response | None]) -> None:
        self.answer = answer

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        message = json.loads(await request.aread() or b"{}")
        method, id_ = message.get("method"), message.get("id")
        if id_ is None:
            return httpx2.Response(202)
        made = self.answer(method, id_)
        if made is not None:
            return made
        if method == "server/discover":
            return rpc(id_, error={"code": -32601, "message": "Method not found"})
        if method == "initialize":
            return rpc(id_, INIT)
        if method == "tools/list":
            return rpc(id_, {"tools": []})
        return rpc(id_, error={"code": -32601, "message": "no"})


def when_called(method: str, made: Callable[[object], httpx2.Response]) -> Hostile:
    return Hostile(lambda asked, id_: made(id_) if asked == method else None)


def text_answer(_id: object) -> httpx2.Response:
    return httpx2.Response(200, content=b"hello", headers={"content-type": "text/plain" + ESC})


def bad_json(_id: object) -> httpx2.Response:
    return httpx2.Response(
        200, content=(ESC + "{").encode(), headers={"content-type": "application/json"}
    )


def init_with(**changes: Any) -> Callable[[object], httpx2.Response]:
    return lambda id_: rpc(id_, INIT | changes)


def issues_with(last_seen_ms: int) -> Callable[[object], httpx2.Response]:
    line = {
        "id": 7,
        "host_id": 1,
        "kind": "log",
        "status": "open",
        "first_seen_ms": 1,
        "last_seen_ms": last_seen_ms,
        "count": 2,
        "untrusted": {"title": "t", "host": "nas"},
    }
    return lambda id_: rpc(
        id_, {"content": [{"type": "text", "text": "1"}], "structuredContent": {"issues": [line]}}
    )


SCENARIOS: dict[str, tuple[Hostile, list[str], int]] = {
    "a text answer to the handshake": (when_called("initialize", text_answer), ["issues"], 1),
    "JSON that is not JSON-RPC": (when_called("initialize", bad_json), ["issues"], 1),
    "an error for everything": (
        Hostile(lambda _m, id_: rpc(id_, error={"code": -32000, "message": "boom" + ESC})),
        ["issues"],
        1,
    ),
    "a version holding escapes": (
        when_called(
            "initialize", init_with(serverInfo={"name": "panoptes", "version": "7.7" + ESC})
        ),
        ["issues"],
        1,
    ),
    "a server info of the wrong shape": (
        when_called("initialize", init_with(serverInfo={"name": ESC, "version": [ESC]})),
        ["issues"],
        1,
    ),
    "a protocol version holding escapes": (
        when_called("initialize", init_with(protocolVersion="1999" + ESC)),
        ["issues"],
        1,
    ),
    "a text answer to a call": (when_called("tools/call", text_answer), ["issues"], 1),
    "a call answered with bad JSON": (when_called("tools/call", bad_json), ["issues"], 1),
    "a result of the wrong shape": (
        when_called("tools/call", lambda id_: rpc(id_, {"content": ESC, "structuredContent": ESC})),
        ["issues"],
        1,
    ),
    "a time past the year 9999": (when_called("tools/call", issues_with(2**53)), ["issues"], 0),
    "a refusal holding escapes": (
        when_called(
            "tools/call",
            lambda id_: rpc(
                id_,
                {
                    "content": [{"type": "text", "text": "x"}],
                    "structuredContent": {"code": "busy", "detail": "wait" + ESC},
                    "isError": True,
                },
            ),
        ),
        ["issues"],
        1,
    ),
    "tools holding escapes": (
        when_called(
            "tools/list",
            lambda id_: rpc(
                id_,
                {
                    "tools": [
                        {
                            "name": "t" + ESC,
                            "description": "d" + ESC,
                            "inputSchema": {"type": "object"},
                        }
                    ]
                },
            ),
        ),
        ["tools"],
        0,
    ),
    "a resource refused with escapes": (
        when_called(
            "resources/read",
            lambda id_: rpc(
                id_, error={"code": -32602, "message": "gone" + ESC, "data": {"code": "not_found"}}
            ),
        ),
        ["digest"],
        1,
    ),
}


def pan_with(tmp_path: Path, transport: httpx2.AsyncBaseTransport) -> Pan:
    config = tmp_path / "pan"
    run = Pan(config, transport, FileVault(config / "credentials"))
    run.env.update({"PAN_TOKEN": TOKEN, "PAN_URL": URL})
    return run


@pytest.mark.parametrize("scenario", list(SCENARIOS))
async def test_whatever_a_server_answers_pan_ends_cleanly(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], scenario: str
) -> None:
    transport, argv, code = SCENARIOS[scenario]
    ran = await pan_with(tmp_path, transport)(*argv)
    assert ran.code == code, ran.err
    printed = ran.out + ran.err
    assert not unprintable(printed)
    assert "OWNED" not in printed and "Traceback" not in printed
    # Nor anything outside pan's own streams: a log record, a warning, a traceback.
    real = capfd.readouterr()
    assert real.out == "" and real.err == ""


async def test_the_servers_words_are_never_repeated_where_pan_cannot_vouch_for_them(
    tmp_path: Path,
) -> None:
    transport, argv, _ = SCENARIOS["an error for everything"]
    ran = await pan_with(tmp_path, transport)(*argv)
    assert "boom" not in ran.err


async def test_a_refusal_of_a_resource_is_json_too(tmp_path: Path) -> None:
    transport, _, _ = SCENARIOS["a resource refused with escapes"]
    ran = await pan_with(tmp_path, transport)("digest", "--json")
    assert ran.code == 1
    assert json.loads(ran.out)["code"] == "not_found"


async def test_an_unexpected_failure_exits_5_naming_its_class_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_args: object, **_kwargs: object) -> int:
        raise ZeroDivisionError("a secret detail" + ESC)

    monkeypatch.setattr(pan_main, "_command", broken)
    ran = await pan_with(tmp_path, Hostile(lambda _m, _i: None))("status")
    assert ran.code == 5
    assert "ZeroDivisionError" in ran.err and "secret" not in ran.err


@pytest.mark.parametrize(
    ("env", "code"),
    [
        ({"PAN_URL": "http://127.0.0.1:abc"}, 2),
        ({"PAN_URL": "http://127.0.0.1:99999"}, 2),
        ({"PAN_URL": "http://[::1"}, 2),
        ({"PAN_TOKEN": TOKEN[:-1] + "\u00e9"}, 2),
        ({"PAN_TOKEN": TOKEN + "\x01"}, 2),
        ({"PAN_TOKEN": "pno_ a"}, 2),
    ],
)
async def test_settings_pan_cannot_use_are_usage_errors(
    tmp_path: Path, env: dict[str, str], code: int
) -> None:
    run = pan_with(tmp_path, Hostile(lambda _m, _i: None))
    run.env.update(env)
    ran = await run("status")
    assert ran.code == code
    assert "Traceback" not in ran.err and not unprintable(ran.err)


async def test_a_token_with_whitespace_around_it_is_taken(tmp_path: Path) -> None:
    run = pan_with(tmp_path, Hostile(lambda _m, _i: None))
    run.env["PAN_TOKEN"] = f"  {TOKEN}\n"
    seen: list[str] = []

    class Recording(Hostile):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            seen.append(request.headers["authorization"])
            return await super().handle_async_request(request)

    run.transport = Recording(lambda _m, _i: None)
    await run("status")
    assert seen and all(header == f"Bearer {TOKEN}" for header in seen)


async def test_pan_token_writes_nothing_to_the_configuration_directory(tmp_path: Path) -> None:
    run = pan_with(tmp_path, Hostile(lambda _m, _i: None))
    await run("status")
    assert not run.config_dir.exists()


async def test_login_refuses_a_token_that_is_not_visible_ascii(pan: Pan) -> None:
    ran = await pan("login", URL, "--token", stdin="pno_\u00e9\u00e9\n")
    assert ran.code == 2


class BrokenKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def set_password(self, service: str, username: str, password: str) -> None:
        raise KeyringError("locked" + ESC)

    def get_password(self, service: str, username: str) -> str | None:
        raise KeyringError("locked" + ESC)

    def delete_password(self, service: str, username: str) -> None:
        raise KeyringError("locked" + ESC)


async def test_a_keychain_that_refuses_is_said_to(tmp_path: Path) -> None:
    run = pan_with(tmp_path, Hostile(lambda _m, _i: None))
    del run.env["PAN_TOKEN"]
    run.vault = KeyringVault(BrokenKeyring())  # type: ignore[no-untyped-call]
    pan_profiles.Profiles(run.config_dir, run.vault).set_url("default", URL)
    config = json.loads((run.config_dir / "config.json").read_text())
    config["profiles"]["default"]["vault"] = "keyring"
    (run.config_dir / "config.json").write_text(json.dumps(config))
    ran = await run("status")
    assert ran.code == 5
    assert "keychain" in ran.err and "locked" not in ran.err


async def test_files_pan_cannot_write_are_said_to_be(tmp_path: Path) -> None:
    (tmp_path / "pan").write_text("a file where pan's directory should be")
    run = pan_with(tmp_path, Hostile(lambda _m, _i: None))
    ran = await run("login", URL, "--token", stdin=TOKEN)
    assert ran.code == 5
    assert "Traceback" not in ran.err and str(tmp_path / "pan") in ran.err


async def test_pan_says_to_use_wsl_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    ran = await pan_with(tmp_path, Hostile(lambda _m, _i: None))("status")
    assert ran.code == 5
    assert "WSL" in ran.err


def test_credentials_never_show_their_tokens() -> None:
    shown = repr(Credentials("pna_secret", "pnr_secret", 1))
    assert "secret" not in shown


async def test_a_profile_name_is_lower_case(tmp_path: Path) -> None:
    run = pan_with(tmp_path, Hostile(lambda _m, _i: None))
    assert (await run("--profile", "Home", "status")).code == 2


async def test_an_unchanged_configuration_is_not_written_again(tmp_path: Path) -> None:
    profiles = Profiles(tmp_path, FileVault(tmp_path / "credentials"))
    profiles.set_url("home", URL)
    before = (tmp_path / "config.json").stat().st_mtime_ns
    (tmp_path / "config.json").touch()
    touched = (tmp_path / "config.json").stat().st_mtime_ns
    profiles.set_url("home", URL)
    assert (tmp_path / "config.json").stat().st_mtime_ns == touched
    assert touched >= before


async def test_files_left_half_written_are_swept(tmp_path: Path) -> None:
    vault = FileVault(tmp_path / "credentials")
    vault.write("home", "{}")
    stale = tmp_path / "credentials" / ".home.json.abc123"
    stale.write_text("left by a pan that stopped")
    vault.write("home", "{}")
    assert not stale.exists()


async def test_the_keychain_is_not_opened_when_pan_token_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[Path] = []

    def vault(config_dir: Path, backend: object = None) -> FileVault:
        opened.append(config_dir)
        return FileVault(config_dir / "credentials")

    monkeypatch.setattr(pan_main, "default_vault", vault)
    run = pan_with(tmp_path, Hostile(lambda _m, _i: None))
    run.chooses_vault = False
    await run("status")
    assert opened == []


async def test_a_lock_held_too_long_is_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pan.errors import PanError

    monkeypatch.setattr(pan_profiles, "LOCK_WAIT_S", 0.1)
    profiles = Profiles(tmp_path, FileVault(tmp_path / "credentials"))
    async with profiles.locked("home"):
        with pytest.raises(PanError) as refused:
            await profiles.forget("home")
    assert refused.value.exit_code == 1


# --- over a real socket, in a process of its own ------------------------------------------------


class _Hostile(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    mode = "header"

    def do_POST(self) -> None:
        message = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        if "id" not in message:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if _Hostile.mode == "header":
            body, kind = b"hello", "text/plain" + ESC
        elif message["method"] == "server/discover":
            error = {"code": -32601, "message": "no"}
            body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": error}).encode()
            kind = "application/json"
        else:
            result = INIT | {"protocolVersion": "1999" + ESC}
            body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
            kind = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def hostile_hub() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Hostile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("mode", ["header", "protocol"])
def test_nothing_a_hub_sends_reaches_the_terminal_of_a_real_pan(
    tmp_path: Path, hostile_hub: str, mode: str
) -> None:
    _Hostile.mode = mode
    env = {"PAN_TOKEN": TOKEN, "PAN_URL": hostile_hub, "XDG_CONFIG_HOME": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-c", "from pan.main import main; main()", "status"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert done.returncode == 1, done.stderr
    assert not unprintable(done.stdout + done.stderr)
    assert "OWNED" not in done.stderr and "Traceback" not in done.stderr
    assert done.stderr.count("\n") == 1
