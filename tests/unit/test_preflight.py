import os
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from panoptes.errors import StartupError
from panoptes.preflight import check_port_free, check_web_dir, prepare_data_dir


@pytest.fixture
def unused_tcp_port_bound() -> Iterator[int]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        yield int(s.getsockname()[1])


def test_creates_missing_data_dir(tmp_path: Path) -> None:
    prepare_data_dir(tmp_path / "new")
    assert (tmp_path / "new").is_dir()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_unwritable_data_dir_names_dir_and_uid(tmp_path: Path) -> None:
    d = tmp_path / "ro"
    d.mkdir()
    d.chmod(0o500)
    with pytest.raises(StartupError) as e:
        prepare_data_dir(d)
    assert str(d) in str(e.value) and str(os.getuid()) in str(e.value)
    assert "(Permission denied)" in str(e.value) and "\n" not in str(e.value)


def test_data_dir_that_is_a_file_says_so(tmp_path: Path) -> None:
    file = tmp_path / "file"
    file.write_text("")
    with pytest.raises(StartupError) as e:
        prepare_data_dir(file)
    assert str(e.value) == f"Data directory {file} is not a directory."


def test_port_in_use(unused_tcp_port_bound: int) -> None:
    with pytest.raises(StartupError) as e:
        check_port_free("127.0.0.1", unused_tcp_port_bound)
    assert "PANOPTES_PORT" in str(e.value) and str(unused_tcp_port_bound) in str(e.value)


def test_unusable_address_is_not_reported_as_a_busy_port() -> None:
    # 192.0.2.0/24 is reserved for documentation, so no interface owns an address in it.
    with pytest.raises(StartupError) as e:
        check_port_free("192.0.2.1", 7266)
    assert "PANOPTES_HOST" in str(e.value) and "already in use" not in str(e.value)


def test_web_dir_with_index_is_accepted(web_dir: Path) -> None:
    check_web_dir(web_dir)


@pytest.mark.parametrize("kind", ["missing", "empty directory", "file"])
def test_web_dir_must_be_a_directory_with_index(tmp_path: Path, kind: str) -> None:
    web_dir = tmp_path / "web"
    if kind == "empty directory":
        web_dir.mkdir()
    elif kind == "file":
        web_dir.write_text("")
    with pytest.raises(StartupError) as e:
        check_web_dir(web_dir)
    assert str(e.value) == (
        f"PANOPTES_WEB_DIR is {web_dir}, which is not a directory containing index.html."
    )


def test_a_failure_without_a_reason_is_named_by_its_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*args: object, **kwargs: object) -> None:
        raise OSError("no errno")

    monkeypatch.setattr("tempfile.TemporaryFile", fails)
    with pytest.raises(StartupError) as e:
        prepare_data_dir(tmp_path)
    assert "(OSError)" in str(e.value) and "None" not in str(e.value)


def test_an_existing_database_is_made_private(tmp_path: Path) -> None:
    for name in ("panoptes.db", "panoptes.db-shm", "other.txt"):
        (tmp_path / name).write_bytes(b"")
        (tmp_path / name).chmod(0o644)
    prepare_data_dir(tmp_path)
    modes = {p.name: p.stat().st_mode & 0o777 for p in tmp_path.iterdir()}
    assert modes == {"panoptes.db": 0o600, "panoptes.db-shm": 0o600, "other.txt": 0o644}
