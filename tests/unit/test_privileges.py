from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from panoptes import privileges
from panoptes.errors import StartupError
from panoptes.privileges import drop_privileges


class FakeOS:
    """The process's identity, with each successful change recorded and root's rules applied."""

    def __init__(self, uid: int = 0, *, socket_gid: int | None = None, regain: bool = False):
        self.uid = self.euid = uid
        self.gid = 0
        self.groups: list[int] = []
        self.socket_gid = socket_gid
        self.regain = regain
        self.calls: list[tuple[str, Any]] = []

    def geteuid(self) -> int:
        return self.euid

    def getuid(self) -> int:
        return self.uid

    def getgid(self) -> int:
        return self.gid

    def getegid(self) -> int:
        return self.gid

    def getgroups(self) -> list[int]:
        return list(self.groups)

    def stat(self, path: Path) -> SimpleNamespace:
        if self.socket_gid is None:
            raise FileNotFoundError(2, "No such file or directory", str(path))
        return SimpleNamespace(st_gid=self.socket_gid)

    def _need_root(self) -> None:
        if self.euid != 0:
            raise PermissionError(1, "Operation not permitted")

    def setgroups(self, groups: list[int]) -> None:
        self._need_root()
        self.groups = list(groups)
        self.calls.append(("setgroups", list(groups)))

    def setgid(self, gid: int) -> None:
        self._need_root()
        self.gid = gid
        self.calls.append(("setgid", gid))

    def setuid(self, uid: int) -> None:
        if uid == 0 and self.uid != 0 and self.regain:
            self.uid = self.euid = 0
            return
        self._need_root()
        self.uid = self.euid = uid
        self.calls.append(("setuid", uid))


@pytest.fixture
def fake_os(monkeypatch: pytest.MonkeyPatch) -> FakeOS:
    fake = FakeOS()
    monkeypatch.setattr(privileges, "os", fake)
    return fake


def test_drop_privileges_is_a_no_op_when_not_root(fake_os: FakeOS) -> None:
    fake_os.uid = fake_os.euid = 1000
    drop_privileges(socket_path=Path("/var/run/docker.sock"))
    assert fake_os.calls == []


def test_drop_privileges_order_and_groups(fake_os: FakeOS) -> None:
    fake_os.socket_gid = 998
    drop_privileges(socket_path=Path("/var/run/docker.sock"))
    assert fake_os.calls == [("setgroups", [998]), ("setgid", 10001), ("setuid", 10001)]


def test_drop_privileges_without_a_socket_clears_groups(fake_os: FakeOS) -> None:
    drop_privileges(socket_path=None)
    assert fake_os.calls[0] == ("setgroups", [])
    assert (fake_os.uid, fake_os.gid) == (10001, 10001)


def test_drop_privileges_with_a_missing_socket_clears_groups(fake_os: FakeOS) -> None:
    drop_privileges(socket_path=Path("/var/run/docker.sock"))
    assert fake_os.calls[0] == ("setgroups", [])


def test_drop_privileges_takes_the_ids_it_is_given(fake_os: FakeOS) -> None:
    drop_privileges(uid=20002, gid=30003, socket_path=None)
    assert fake_os.calls == [("setgroups", []), ("setgid", 30003), ("setuid", 20002)]


def test_drop_privileges_fails_closed_if_root_can_be_regained(fake_os: FakeOS) -> None:
    fake_os.regain = True
    with pytest.raises(StartupError) as e:
        drop_privileges(socket_path=None)
    assert "root" in str(e.value) and "\n" not in str(e.value)


def test_drop_privileges_without_the_capabilities_is_one_plain_sentence(
    fake_os: FakeOS, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(groups: list[int]) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(fake_os, "setgroups", refused)
    with pytest.raises(StartupError) as e:
        drop_privileges(socket_path=None)
    message = str(e.value)
    assert "SETUID" in message and "SETGID" in message and "Operation not permitted" in message
    assert "\n" not in message


def test_drop_privileges_checks_where_it_ended_up(
    fake_os: FakeOS, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A setgid that reports success without changing anything.
    monkeypatch.setattr(fake_os, "setgid", lambda gid: None)
    with pytest.raises(StartupError):
        drop_privileges(socket_path=None)


def test_drop_privileges_checks_the_groups_it_ended_up_with(
    fake_os: FakeOS, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_os.socket_gid = 998
    # A setgroups that reports success and leaves the root group in place.
    monkeypatch.setattr(fake_os, "setgroups", lambda groups: setattr(fake_os, "groups", [0]))
    with pytest.raises(StartupError):
        drop_privileges(socket_path=Path("/var/run/docker.sock"))
