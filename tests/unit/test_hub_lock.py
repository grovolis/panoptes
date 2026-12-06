"""The lock a hub holds on `hub.lock` in its data directory for as long as it runs, so that a
second hub, or `panoptes restore`, on the same volume can tell that it is running, from any
container that shares the volume."""

import errno
import os
import signal
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from panoptes.cli import main
from panoptes.preflight import HUB_LOCK, LockHeld, take_hub_lock

HOLD = (
    "import sys, time\n"
    "from pathlib import Path\n"
    "from panoptes.preflight import take_hub_lock\n"
    "take_hub_lock(Path(sys.argv[1]))\n"
    "print('held', flush=True)\n"
    "time.sleep(60)\n"
)


def held_elsewhere(data_dir: Path) -> subprocess.Popen[str]:
    """A process of its own that holds the lock until it is killed."""
    holder = subprocess.Popen(  # noqa: S603  (runs this interpreter on a fixed script)
        [sys.executable, "-c", HOLD, str(data_dir)], stdout=subprocess.PIPE, text=True
    )
    assert holder.stdout is not None and holder.stdout.readline() == "held\n"
    return holder


def is_held(data_dir: Path) -> bool:
    try:
        lock = take_hub_lock(data_dir)
    except LockHeld:
        return True
    os.close(lock)
    return False


def test_the_lock_is_taken_once_and_is_the_owners_alone(tmp_path: Path) -> None:
    os.umask(0o022)
    lock = take_hub_lock(tmp_path)
    try:
        assert stat.S_IMODE((tmp_path / HUB_LOCK).stat().st_mode) == 0o600
        with pytest.raises(LockHeld):
            take_hub_lock(tmp_path)
    finally:
        os.close(lock)
    # Closing it lets it go, and the file stays, so that no one ever locks a file just replaced.
    assert (tmp_path / HUB_LOCK).exists()
    assert not is_held(tmp_path)


def test_a_holder_killed_outright_leaves_the_lock_free(tmp_path: Path) -> None:
    holder = held_elsewhere(tmp_path)
    assert is_held(tmp_path)
    holder.send_signal(signal.SIGKILL)
    holder.wait()
    assert not is_held(tmp_path)


@pytest.fixture
def hub_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unused_tcp_port: int) -> Path:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_HOST", "127.0.0.1")
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port))
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    return tmp_path


def test_the_hub_holds_the_lock_before_it_migrates_and_while_it_serves(
    hub_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, bool] = {}
    from panoptes.db import migrate

    real_upgrade = migrate.upgrade_to_head

    def upgrade(*args: Any, **kwargs: Any) -> None:
        seen["migrating"] = is_held(hub_env)
        real_upgrade(*args, **kwargs)

    monkeypatch.setattr("panoptes.db.migrate.upgrade_to_head", upgrade)
    monkeypatch.setattr("uvicorn.run", lambda app, **options: seen.update(serving=is_held(hub_env)))
    assert main(["hub"]) == 0
    assert seen == {"migrating": True, "serving": True}
    assert not is_held(hub_env)


def test_the_hub_lets_the_lock_go_when_it_fails(
    hub_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(app: object, **options: object) -> None:
        raise RuntimeError("the server broke")

    monkeypatch.setattr("uvicorn.run", broken)
    with pytest.raises(RuntimeError):
        main(["hub"])
    assert not is_held(hub_env)


def test_a_second_hub_on_the_same_data_refuses_before_it_touches_the_database(
    hub_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    holder = held_elsewhere(hub_env)
    try:
        assert main(["hub"]) == 1
    finally:
        holder.kill()
        holder.wait()
    err = capsys.readouterr().err
    assert err == (
        f"panoptes: error: Another hub is already running on {hub_env}. Stop it first, or give "
        "this one a data directory of its own.\n"
    )
    assert not (hub_env / "panoptes.db").exists()


def test_a_hub_on_a_file_system_without_locks_starts_with_a_warning(
    hub_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_locks(fd: int, operation: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr("panoptes.preflight.fcntl.flock", no_locks)
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    assert main(["hub"]) == 0
    err = capsys.readouterr().err
    assert err.count("panoptes: warning:") == 1
    assert "no locks available" in err and "panoptes restore cannot tell" in err


def test_a_restore_cut_short_keeps_the_hub_from_starting(
    hub_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    (hub_env / "panoptes.db.restoring").write_bytes(b"half a copy")
    assert main(["hub"]) == 1
    err = capsys.readouterr().err
    assert "A restore was cut short" in err and "panoptes restore" in err
    assert not (hub_env / "panoptes.db").exists()
    assert not is_held(hub_env)
