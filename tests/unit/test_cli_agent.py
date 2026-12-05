import logging
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from panoptes.agent.keys import fingerprint
from panoptes.cli import main

# The length of a real token, so that the agent starts; plain words, so that it reads as a fixture.
TOKEN = "test-agent-token-not-real".ljust(43, "x")
HUB_MODULES = (
    "panoptes.api",
    "panoptes.db",
    "panoptes.store",
    "panoptes.model",
    "panoptes.notify",
    "panoptes.pipeline",
    "panoptes.sources",
    "panoptes.triage",
    "panoptes.digest",
    "panoptes.commands",
    "panoptes.mcp",
    "panoptes.config",
    "fastapi",
    "starlette",
    "sqlalchemy",
    "alembic",
    "apprise",
    "anthropic",
    "openai",
    "pydantic",
    "pydantic_settings",
    "mcp",
    "mcp_types",
)


@pytest.fixture
def agent_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unused_tcp_port: int
) -> Path:
    monkeypatch.setenv("PANOPTES_AGENT_TOKEN", TOKEN)
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", f"unix://{tmp_path}/docker.sock")
    monkeypatch.setenv("PANOPTES_AGENT_PORT", str(unused_tcp_port))
    return tmp_path


@pytest.mark.parametrize(
    "value", [None, "", "short", TOKEN + "x", TOKEN[:-1] + "=", TOKEN[:-1] + " "]
)
def test_agent_needs_a_token_of_the_right_shape(
    value: str | None,
    agent_environment: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if value is None:
        monkeypatch.delenv("PANOPTES_AGENT_TOKEN")
    else:
        monkeypatch.setenv("PANOPTES_AGENT_TOKEN", value)
    assert main(["agent"]) == 2
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("panoptes: error: PANOPTES_AGENT_TOKEN ")
    assert err.count("\n") == 1
    if value:
        assert value.strip() not in err
    assert list(agent_environment.iterdir()) == []


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("PANOPTES_AGENT_PORT", "0"),
        ("PANOPTES_AGENT_PORT", "seven"),
        ("PANOPTES_AGENT_PORT", ""),
        ("PANOPTES_DOCKER_HOST", "none"),
        ("PANOPTES_DOCKER_HOST", "ssh://user:secret@192.0.2.5"),
        ("PANOPTES_DOCKER_HOST", "unix://"),
        ("PANOPTES_DATA_DIR", ""),
    ],
)
def test_agent_refuses_other_settings_it_cannot_use(
    variable: str,
    value: str,
    agent_environment: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(variable, value)
    assert main(["agent"]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"panoptes: error: {variable} ") and "secret" not in err
    assert TOKEN not in err


def test_agent_says_plainly_when_it_cannot_keep_its_key(
    agent_environment: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    blocked = agent_environment / "file"
    blocked.write_text("")
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(blocked))
    assert main(["agent"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("panoptes: error: ") and "Traceback" not in err and TOKEN not in err


@pytest.fixture
def served(agent_environment: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The real agent command, served by Uvicorn in a thread until the test ends."""
    found: dict[str, Any] = {}
    serve = uvicorn.Server.run

    def run(server: uvicorn.Server, sockets: Any = None) -> None:
        found["server"] = server
        serve(server)

    monkeypatch.setattr(uvicorn.Server, "run", run)
    thread = threading.Thread(target=lambda: found.setdefault("code", main(["agent"])))
    thread.start()
    deadline = time.monotonic() + 10
    while not getattr(found.get("server"), "started", False):
        assert time.monotonic() < deadline and thread.is_alive()
        time.sleep(0.02)
    found["port"] = int(os.environ["PANOPTES_AGENT_PORT"])
    found["cert"] = (agent_environment / "agent.crt").read_text()
    yield found
    found["server"].should_exit = True
    thread.join(10)
    # The handler the command gave the agent's logger would outlive this test's captured stderr.
    logging.getLogger("panoptes.agent").handlers.clear()
    assert found["code"] == 0


def _pinned(cert: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=cert)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    return context


def test_agent_serves_the_relay_over_tls_with_its_own_certificate(
    served: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    url = f"https://127.0.0.1:{served['port']}"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with httpx.Client(base_url=url, verify=_pinned(served["cert"]), trust_env=False) as client:
        hello = client.get("/panoptes/hello", headers=headers)
        assert hello.status_code == 200
        assert hello.json()["protocol"] == 1 and hello.json()["docker_api"] is None
        # Nothing listens on the socket the test names.
        unreachable = client.get("/info", headers=headers)
        assert unreachable.status_code == 502
        assert client.get("/info").status_code == 401
        assert "server" not in unreachable.headers
    records = caplog.get_records("setup") + caplog.records
    ready = [r.getMessage() for r in records if "ready" in r.getMessage()]
    assert ready == [
        f"Panoptes agent ready on port {served['port']}. Fingerprint: {fingerprint(served['cert'])}"
    ]
    assert all(TOKEN not in r.getMessage() for r in records)
    assert not [r for r in records if r.name.startswith("uvicorn.access")]


def test_healthcheck_agent_passes_against_a_running_agent(served: dict[str, Any]) -> None:
    assert main(["healthcheck", "agent"]) == 0


def test_healthcheck_agent_fails_when_nothing_listens(
    agent_environment: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["healthcheck", "agent"]) == 1
    assert capsys.readouterr().err.startswith("panoptes: unhealthy: no connection to port ")


def test_healthcheck_agent_fails_against_a_listener_without_tls(
    agent_environment: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.create_server(("127.0.0.1", int(os.environ["PANOPTES_AGENT_PORT"]))) as server:

        def answer() -> None:
            connection, _ = server.accept()
            with connection:
                connection.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")

        thread = threading.Thread(target=answer)
        thread.start()
        assert main(["healthcheck", "agent"]) == 1
        thread.join(5)
    assert capsys.readouterr().err.startswith("panoptes: unhealthy: no TLS handshake")


def test_healthcheck_agent_defaults_to_the_agent_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PANOPTES_AGENT_PORT", raising=False)
    addresses: list[tuple[str, int]] = []

    def refused(address: tuple[str, int], timeout: float) -> socket.socket:
        addresses.append(address)
        raise ConnectionRefusedError

    monkeypatch.setattr("socket.create_connection", refused)
    assert main(["healthcheck", "agent"]) == 1 and addresses == [("127.0.0.1", 7267)]


def test_healthcheck_agent_with_a_bad_port_exits_1_plainly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PANOPTES_AGENT_PORT", "abc")
    assert main(["healthcheck", "agent"]) == 1
    assert capsys.readouterr().err == (
        "panoptes: error: PANOPTES_AGENT_PORT must be a whole number from 1 to 65535 (got 'abc').\n"
    )


def test_the_agent_imports_none_of_the_hub(tmp_path: Path, unused_tcp_port: int) -> None:
    script = (
        "import sys\n"
        "import uvicorn\n"
        # Everything up to serving, Uvicorn's own protocol modules included.
        "uvicorn.Server.run = lambda self, sockets=None: self.config.load()\n"
        "from panoptes.cli import main\n"
        "assert main(['agent']) == 0\n"
        "assert main(['healthcheck', 'agent']) == 1\n"
        f"heavy = {HUB_MODULES!r}\n"
        "print(*[m for m in sys.modules if m.split('.')[0] in heavy or m.startswith(heavy)])\n"
    )
    result = subprocess.run(  # noqa: S603  (runs this interpreter on a fixed script)
        [sys.executable, "-c", script],
        env={
            **os.environ,
            "PANOPTES_AGENT_TOKEN": TOKEN,
            "PANOPTES_DATA_DIR": str(tmp_path),
            "PANOPTES_DOCKER_HOST": "tcp://192.0.2.5:2375",
            "PANOPTES_AGENT_PORT": str(unused_tcp_port),
        },
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert result.stdout.splitlines()[-1] == ""
    assert TOKEN not in result.stdout + result.stderr


def test_agent_and_healthcheck_agent_are_in_the_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    assert "agent" in out


def test_healthcheck_takes_only_agent(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["healthcheck", "hub"])
    assert "invalid choice" in capsys.readouterr().err
