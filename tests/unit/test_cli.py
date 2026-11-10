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
from panoptes.cli import main
from panoptes.db.migrate import upgrade_to_head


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


def test_hub_refuses_newer_database_plainly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    upgrade_to_head(tmp_path / "panoptes.db")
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


# Docker runs the health check every 30 seconds with a 5 second timeout, so it must not pay for
# importing the web framework, the database layer or the migrations.
@pytest.mark.parametrize("command", ["healthcheck", "version"])
def test_command_does_not_import_the_hub(command: str, unused_tcp_port: int) -> None:
    script = (
        "import sys\n"
        "from panoptes.cli import main\n"
        f"main([{command!r}])\n"
        "heavy = ('fastapi', 'sqlalchemy', 'uvicorn', 'alembic')\n"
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
