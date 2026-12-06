import os
import socket
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

import panoptes
from accounts import KEY
from panoptes.cli import main
from panoptes.config import load_settings
from panoptes.db.migrate import upgrade_to_head
from panoptes.errors import StartupError
from panoptes.ports import parse_port


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0 and capsys.readouterr().out.strip() == panoptes.__version__


def test_hub_reports_startup_error_plainly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_PORT", "abc")
    assert main(["hub"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("panoptes: error: ") and "PANOPTES_PORT" in err and "Traceback" not in err


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_hub_reports_unwritable_data_dir_plainly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    data_dir = tmp_path / "ro"
    data_dir.mkdir()
    data_dir.chmod(0o500)
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(data_dir))
    assert main(["hub"]) == 1
    err = capsys.readouterr().err
    assert str(data_dir) in err and str(os.getuid()) in err and "Traceback" not in err
    assert "(Permission denied)" in err


def test_hub_refuses_newer_database_plainly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    upgrade_to_head(tmp_path / "panoptes.db", KEY)
    with closing(sqlite3.connect(tmp_path / "panoptes.db")) as conn, conn:
        conn.execute("UPDATE alembic_version SET version_num = '9999'")
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    assert main(["hub"]) == 1
    err = capsys.readouterr().err
    assert "newer" in err and "9999" in err and "Traceback" not in err


def test_hub_serves_with_the_configured_log_level(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unused_tcp_port: int
) -> None:
    served: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: served.update(options))
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port))
    monkeypatch.setenv("PANOPTES_LOG_LEVEL", "warning")
    assert main(["hub"]) == 0
    assert (tmp_path / "panoptes.db").is_file()
    assert served["port"] == unused_tcp_port and served["log_level"] == "warning"


def test_the_database_and_its_files_are_readable_by_their_owner_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unused_tcp_port: int
) -> None:
    os.umask(0o022)
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port))
    (tmp_path / "panoptes.db-wal").write_bytes(b"")
    (tmp_path / "panoptes.db-wal").chmod(0o644)
    assert main(["hub"]) == 0
    for path in tmp_path.glob("panoptes.db*"):
        assert path.stat().st_mode & 0o777 == 0o600, path.name
    # Whatever the command writes from now on is its owner's alone.
    assert os.umask(0o077) == 0o077


def test_hub_refuses_empty_web_dir_plainly(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    unused_tcp_port: int,
) -> None:
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_HOST", "127.0.0.1")
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port))
    monkeypatch.setenv("PANOPTES_WEB_DIR", "")
    assert main(["hub"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("panoptes: error: PANOPTES_WEB_DIR ") and err.count("\n") == 1
    assert "Traceback" not in err


def test_hub_checks_web_dir_before_touching_the_database(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    unused_tcp_port: int,
) -> None:
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    web_dir = tmp_path / "web"
    web_dir.mkdir()
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_HOST", "127.0.0.1")
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port))
    monkeypatch.setenv("PANOPTES_WEB_DIR", str(web_dir))
    assert main(["hub"]) == 1
    err = capsys.readouterr().err
    assert str(web_dir) in err and "Traceback" not in err
    assert not (tmp_path / "panoptes.db").exists()


def test_hub_reports_busy_port_plainly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = int(taken.getsockname()[1])
        monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("PANOPTES_HOST", "127.0.0.1")
        monkeypatch.setenv("PANOPTES_PORT", str(port))
        assert main(["hub"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("panoptes: error: ") and "PANOPTES_PORT" in err and str(port) in err
    assert "Traceback" not in err


def test_healthcheck_fails_when_nothing_listens(
    monkeypatch: pytest.MonkeyPatch, unused_tcp_port: int
) -> None:
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port))
    assert main(["healthcheck"]) == 1


def test_healthcheck_passes_against_running_hub(running_hub: int) -> None:
    assert main(["healthcheck"]) == 0


def test_healthcheck_fails_against_degraded_hub(
    running_hub: int, break_database: Callable[[], None]
) -> None:
    break_database()
    assert main(["healthcheck"]) == 1


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ("abc", "must be a whole number from 1 to 65535"),
        ("0", "must be a whole number from 1 to 65535"),
        ("70000", "must be a whole number from 1 to 65535"),
        ("", "must be left unset or given a value"),
        (" ", "must be left unset or given a value"),
    ],
)
def test_healthcheck_with_bad_port_exits_1_plainly(
    value: str, problem: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PANOPTES_PORT", value)
    assert main(["healthcheck"]) == 1
    assert capsys.readouterr().err == f"panoptes: error: PANOPTES_PORT {problem} (got {value!r}).\n"


def test_healthcheck_defaults_to_the_documented_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PANOPTES_PORT", raising=False)
    addresses: list[tuple[str, int]] = []

    def refused(address: tuple[str, int], timeout: float) -> socket.socket:
        addresses.append(address)
        raise ConnectionRefusedError

    monkeypatch.setattr("socket.create_connection", refused)
    assert main(["healthcheck"]) == 1 and addresses == [("127.0.0.1", 7266)]


class Hub:
    """A listener on the hub's port that answers with whatever it is given, a chunk a time."""

    def __init__(self, *chunks: bytes, clock: list[float] | None = None) -> None:
        self.chunks = [*chunks, b""]
        self.clock = clock
        self.timeouts: list[float] = []

    def __enter__(self) -> Hub:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def sendall(self, data: bytes) -> None:
        assert data.startswith(b"GET /api/health HTTP/1.0\r\n")

    def settimeout(self, seconds: float) -> None:
        self.timeouts.append(seconds)

    def recv(self, size: int) -> bytes:
        if self.clock is not None:
            # A byte every two seconds: each read is inside a per-read time-out.
            self.clock[0] += 2.0
        return self.chunks.pop(0) if len(self.chunks) > 1 else (b"x" if self.clock else b"")


@pytest.mark.parametrize(
    "reply",
    [
        b"",
        b"HTTP/1.1 200 OK\r\n\r\n" + b"[" * 60_000,
        b"HTTP/1.1 200 OK\r\n\r\n" + b'{"a":' * 30_000,
        b"HTTP/1.1 200 OK\r\n\r\nnot json",
        b"HTTP/1.1 200 OK\r\n\r\n[]",
        b'HTTP/1.1 200 OK\r\n\r\n{"status": "degraded"}',
        b'HTTP/1.1 503 Service Unavailable\r\n\r\n{"status": "ok"}',
        b"garbage",
        b"HTTP/1.1 200 OK\r\n\r\n\xff\xfe",
    ],
)
def test_healthcheck_fails_on_any_reply_but_a_healthy_one(
    reply: bytes, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("socket.create_connection", lambda address, timeout: Hub(reply))
    assert main(["healthcheck"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("panoptes: unhealthy: ") and err.count("\n") == 1


def test_healthcheck_says_what_it_found_in_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for reply, reason in [
        (b'HTTP/1.1 503 Service Unavailable\r\n\r\n{"status": "ok"}', "HTTP status 503"),
        (b'HTTP/1.1 200 OK\r\n\r\n{"status": "degraded"}', "the hub reports a problem"),
        (b"HTTP/1.1 \xff\xfe OK\r\n\r\n", "HTTP status none"),
    ]:
        monkeypatch.setattr(
            "socket.create_connection", lambda address, timeout, reply=reply: Hub(reply)
        )
        assert main(["healthcheck"]) == 1
        assert capsys.readouterr().err == f"panoptes: unhealthy: {reason}\n"


def test_healthcheck_has_one_deadline_for_the_whole_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = [1000.0]
    hub = Hub(b"HTTP/1.1 200 OK\r\n", clock=clock)
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr("socket.create_connection", lambda address, timeout: hub)
    assert main(["healthcheck"]) == 1
    assert capsys.readouterr().err == "panoptes: unhealthy: no reply within 3 seconds\n"
    # Each read may wait only for what is left of the three seconds.
    assert hub.timeouts == [3.0, 1.0]


def test_healthcheck_and_settings_agree_on_the_port_rule(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for value in ["1", " 65535 ", "7266"]:
        assert parse_port(value) == load_settings({"PANOPTES_PORT": value}).port
    # A bad value is refused by both, in the same sentence.
    for value in ["0", "65536", "abc", "-1", "١٢٣", "7266.0", "", " "]:
        monkeypatch.setenv("PANOPTES_PORT", value)
        assert main(["healthcheck"]) == 1
        from_healthcheck = capsys.readouterr().err.removeprefix("panoptes: error: ").strip()
        with pytest.raises(StartupError) as refused:
            load_settings({"PANOPTES_PORT": value})
        assert str(refused.value) == from_healthcheck, value


# Docker runs the health check every 30 seconds with a 5 second timeout, and under emulation every
# import costs a hundred times more, so it must not pay for importing the web framework, the
# database layer, the migrations, the settings library, argparse, an HTTP client or the package
# metadata.
HUB = ("fastapi", "sqlalchemy", "uvicorn", "alembic", "pydantic", "pydantic_settings", "mcp")
LIGHT = ("argparse", "http.client", "importlib.metadata", "panoptes.commands", "panoptes.recovery")


@pytest.mark.parametrize(("command", "heavy"), [("healthcheck", HUB + LIGHT), ("version", HUB)])
def test_command_does_not_import_the_hub(
    command: str, heavy: tuple[str, ...], unused_tcp_port: int
) -> None:
    script = (
        "import sys\n"
        "from panoptes.cli import main\n"
        f"main([{command!r}])\n"
        f"heavy = {heavy!r}\n"
        "print('imported:', *[name for name in heavy if name in sys.modules])\n"
    )
    result = subprocess.run(  # noqa: S603  (runs this interpreter on a fixed script)
        [sys.executable, "-c", script],
        env={**os.environ, "PANOPTES_PORT": str(unused_tcp_port)},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert result.stdout.splitlines()[-1] == "imported:"


def test_no_command_prints_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "usage: panoptes" in capsys.readouterr().err


def test_doctor_says_what_it_does(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "say what is wrong with the hub and how to fix it, reading only" in help_text


def test_the_recovery_commands_import_what_they_need_only_when_they_run() -> None:
    script = (
        "import sys\n"
        "import panoptes.commands\n"
        "heavy = ('panoptes.recovery', 'sqlalchemy', 'argon2', 'segno', 'pyotp')\n"
        "print('imported:', *[name for name in heavy if name in sys.modules])\n"
    )
    result = subprocess.run(  # noqa: S603  (runs this interpreter on a fixed script)
        [sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=60
    )
    assert result.stdout.splitlines()[-1] == "imported:"


@pytest.mark.parametrize(("flags", "dry_run"), [([], False), (["--dry-run"], True)])
def test_run_once_takes_a_dry_run_flag(
    monkeypatch: pytest.MonkeyPatch, flags: list[str], dry_run: bool
) -> None:
    from panoptes import commands

    seen: list[Any] = []

    def record(arguments: Any) -> int:
        seen.append(arguments)
        return 0

    monkeypatch.setattr(commands, "run_once_command", record)
    assert main(["run-once", *flags, "--json"]) == 0
    [arguments] = seen
    assert arguments.dry_run is dry_run and arguments.json is True


def test_only_run_once_takes_a_dry_run_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["status", "--dry-run"])
    assert stopped.value.code == 2
    assert "--dry-run" in capsys.readouterr().err


def test_doctor_json_prints_one_object_and_returns_the_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    import json

    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    monkeypatch.delenv("PANOPTES_SECRET_KEY", raising=False)
    assert main(["doctor", "--json"]) == 1
    out = capsys.readouterr().out
    found = json.loads(out)
    assert out.count("\n") == 1 and found["ok"] is False
    checks = {check["name"]: check for check in found["checks"]}
    assert checks["database"]["fix"] == "Start the hub once to make it."
    # Nothing made: no database, no key.
    assert sorted(path.name for path in tmp_path.iterdir()) == []


def test_doctor_prints_its_checks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    upgrade_to_head(tmp_path / "panoptes.db", KEY)
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    monkeypatch.delenv("PANOPTES_SECRET_KEY", raising=False)
    assert main(["doctor"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("ok    data directory")
    assert any(line.startswith("fail  secret key") for line in lines)
