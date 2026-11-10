import os
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from panoptes.errors import StartupError
from panoptes.preflight import check_port_free, prepare_data_dir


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


def test_port_in_use(unused_tcp_port_bound: int) -> None:
    with pytest.raises(StartupError) as e:
        check_port_free("127.0.0.1", unused_tcp_port_bound)
    assert "PANOPTES_PORT" in str(e.value) and str(unused_tcp_port_bound) in str(e.value)


def test_unusable_address_is_not_reported_as_a_busy_port() -> None:
    # 192.0.2.0/24 is reserved for documentation, so no interface owns an address in it.
    with pytest.raises(StartupError) as e:
        check_port_free("192.0.2.1", 7266)
    assert "PANOPTES_HOST" in str(e.value) and "already in use" not in str(e.value)
