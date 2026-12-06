"""Where pan keeps a hub's address and its credentials, and how two pans share them."""

import json
import os
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import keyring.backend
import pytest
from keyring.backends import fail, null
from keyring.errors import PasswordDeleteError

from pan.errors import USAGE, PanError
from pan.profiles import (
    Credentials,
    FileVault,
    KeyringVault,
    Profiles,
    chosen_profile,
    default_vault,
)

TOKEN = "pno_" + "a" * 43
OTHER = "pno_" + "b" * 43


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.kept: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self.kept[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self.kept.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        if self.kept.pop((service, username), None) is None:
            raise PasswordDeleteError("none")


def test_the_profile_is_the_flag_then_the_environment_then_the_default() -> None:
    assert chosen_profile(None, {}, None) == "default"
    assert chosen_profile(None, {}, "home") == "home"
    assert chosen_profile(None, {"PAN_PROFILE": "work"}, "home") == "work"
    assert chosen_profile("lab", {"PAN_PROFILE": "work"}, "home") == "lab"


@pytest.mark.parametrize("name", ["", ".hidden", "a/b", "../up", "x" * 65, "sp ace", "\u00e9"])
def test_a_profile_name_cannot_reach_outside_its_directory(name: str) -> None:
    with pytest.raises(PanError) as refused:
        chosen_profile(name, {}, None)
    assert refused.value.exit_code == USAGE


async def test_a_file_holds_the_credentials_for_its_owner_alone(tmp_path: Path) -> None:
    profiles = Profiles(tmp_path, FileVault(tmp_path / "credentials"))
    await profiles.store("home", Credentials(TOKEN))
    kept = tmp_path / "credentials" / "home.json"
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert stat.S_IMODE(kept.parent.stat().st_mode) == 0o700
    assert profiles.credentials("home") == Credentials(TOKEN)


async def test_rewriting_the_file_replaces_it_whole_or_not_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = Profiles(tmp_path, FileVault(tmp_path / "credentials"))
    await profiles.store("home", Credentials(TOKEN))

    def interrupted(_src: object, _dst: object) -> None:
        raise OSError("the disk went away")

    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(PanError) as failed:
        await profiles.store("home", Credentials(OTHER))
    assert failed.value.exit_code == 5
    monkeypatch.undo()
    assert profiles.credentials("home") == Credentials(TOKEN)
    # Nothing half-written is left beside it.
    assert sorted(p.name for p in (tmp_path / "credentials").iterdir()) == ["home.json"]


async def test_the_keychain_holds_the_credentials_when_there_is_one(tmp_path: Path) -> None:
    backend = MemoryKeyring()
    profiles = Profiles(tmp_path, KeyringVault(backend))
    await profiles.store("home", Credentials(TOKEN))
    assert profiles.credentials("home") == Credentials(TOKEN)
    assert not (tmp_path / "credentials").exists()
    assert TOKEN not in (tmp_path / "config.json").read_text()
    assert await profiles.forget("home")
    assert backend.kept == {}
    assert profiles.credentials("home") is None


async def test_credentials_are_read_back_from_where_they_were_put(tmp_path: Path) -> None:
    # Stored in a file before a keychain was installed, they are still found after.
    await Profiles(tmp_path, FileVault(tmp_path / "credentials")).store("home", Credentials(TOKEN))
    later = Profiles(tmp_path, KeyringVault(MemoryKeyring()))
    assert later.credentials("home") == Credentials(TOKEN)
    assert await later.forget("home")
    assert not (tmp_path / "credentials" / "home.json").exists()


@pytest.mark.parametrize("backend", [fail.Keyring(), null.Keyring()])  # type: ignore[no-untyped-call]
def test_without_a_working_keychain_credentials_go_in_a_file(
    tmp_path: Path, backend: keyring.backend.KeyringBackend
) -> None:
    assert isinstance(default_vault(tmp_path, backend), FileVault)


def test_a_working_keychain_is_preferred(tmp_path: Path) -> None:
    assert isinstance(default_vault(tmp_path, MemoryKeyring()), KeyringVault)


async def test_the_address_is_kept_apart_from_the_credentials(tmp_path: Path) -> None:
    profiles = Profiles(tmp_path, FileVault(tmp_path / "credentials"))
    profiles.set_url("home", "http://hub.example.test:7266")
    assert Profiles(tmp_path, FileVault(tmp_path / "credentials")).url("home") == (
        "http://hub.example.test:7266"
    )
    assert profiles.default() == "home"
    profiles.set_url("work", "http://192.0.2.10:7266")
    # The first profile made stays the default.
    assert profiles.default() == "home"
    assert stat.S_IMODE((tmp_path / "config.json").stat().st_mode) == 0o600


# --- two processes refreshing at once -----------------------------------------------------------


class _Refresh(BaseHTTPRequestHandler):
    """A stand-in for a hub's token endpoint: it rotates the refresh token it is given once, and
    treats a second use of the same one as reuse, as the hub will."""

    spent: ClassVar[set[str]] = set()
    calls: ClassVar[int] = 0
    lock: ClassVar[threading.Lock] = threading.Lock()

    def do_POST(self) -> None:
        given = self.rfile.read(int(self.headers["Content-Length"])).decode()
        with _Refresh.lock:
            _Refresh.calls += 1
            reused = given in _Refresh.spent
            _Refresh.spent.add(given)
        # Long enough for a second process to arrive while the first waits on this answer.
        time.sleep(0.4)
        if reused:
            self.send_response(400)
            self.end_headers()
            return
        body = json.dumps({"token": f"pna_{_Refresh.calls}", "refresh": f"pnr_{_Refresh.calls}"})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def refresh_endpoint() -> Iterator[str]:
    _Refresh.spent, _Refresh.calls = set(), 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Refresh)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/token"
    server.shutdown()
    server.server_close()


_REFRESHING = """
import asyncio, json, sys, urllib.request
from pathlib import Path
from pan.profiles import Credentials, FileVault, Profiles

config, url = Path(sys.argv[1]), sys.argv[2]

async def refresh(old):
    request = urllib.request.Request(url, data=old.refresh_token.encode(), method="POST")
    answer = json.loads(urllib.request.urlopen(request).read())
    return Credentials(answer["token"], answer["refresh"], expires_ms=10**15)

async def main():
    profiles = Profiles(config, FileVault(config / "credentials"))
    due = lambda kept: kept.expires_ms is not None and kept.expires_ms < 10**14
    fresh = await profiles.refreshed("home", due, refresh)
    print(fresh.token)

asyncio.run(main())
"""


async def test_two_processes_refreshing_at_once_refresh_once(
    tmp_path: Path, refresh_endpoint: str
) -> None:
    profiles = Profiles(tmp_path, FileVault(tmp_path / "credentials"))
    await profiles.store("home", Credentials("pna_0", "pnr_0", expires_ms=1))
    started = [
        subprocess.Popen(  # noqa: ASYNC220, S603  (the test's own interpreter and script)
            [sys.executable, "-c", _REFRESHING, str(tmp_path), refresh_endpoint],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    results = [process.communicate(timeout=30) for process in started]
    assert [process.returncode for process in started] == [0, 0], results
    assert _Refresh.calls == 1
    assert [out.strip() for out, _ in results] == ["pna_1", "pna_1"]
    assert profiles.credentials("home") == Credentials("pna_1", "pnr_1", expires_ms=10**15)


async def test_moving_to_the_keychain_takes_the_file_away(tmp_path: Path) -> None:
    await Profiles(tmp_path, FileVault(tmp_path / "credentials")).store("home", Credentials(TOKEN))
    backend = MemoryKeyring()
    await Profiles(tmp_path, KeyringVault(backend)).store("home", Credentials(OTHER))
    assert not (tmp_path / "credentials" / "home.json").exists()
    assert Profiles(tmp_path, KeyringVault(backend)).credentials("home") == Credentials(OTHER)


async def test_forgetting_what_was_never_kept_says_so(tmp_path: Path) -> None:
    assert not await Profiles(tmp_path, KeyringVault(MemoryKeyring())).forget("home")
    assert not await Profiles(tmp_path, FileVault(tmp_path / "credentials")).forget("home")


def test_unreadable_credentials_count_as_none(tmp_path: Path) -> None:
    vault = FileVault(tmp_path / "credentials")
    vault.write("home", "not json")
    assert Profiles(tmp_path, vault).credentials("home") is None


def test_an_unreadable_configuration_is_said_to_be(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text("{broken")
    with pytest.raises(PanError) as refused:
        Profiles(tmp_path, FileVault(tmp_path / "credentials")).url("home")
    assert refused.value.exit_code == USAGE
    (tmp_path / "config.json").write_text("[]")
    assert Profiles(tmp_path, FileVault(tmp_path / "credentials")).url("home") is None


async def test_refreshing_renews_only_what_is_due(tmp_path: Path) -> None:
    profiles = Profiles(tmp_path, FileVault(tmp_path / "credentials"))
    renewed: list[Credentials] = []

    async def refresh(old: Credentials) -> Credentials:
        renewed.append(old)
        return Credentials("pna_new", "pnr_new", expires_ms=2)

    with pytest.raises(PanError):
        await profiles.refreshed("home", lambda _kept: True, refresh)
    await profiles.store("home", Credentials("pna_old", "pnr_old", expires_ms=1))
    kept = await profiles.refreshed("home", lambda _kept: False, refresh)
    assert kept == Credentials("pna_old", "pnr_old", expires_ms=1)
    renewed_now = await profiles.refreshed("home", lambda _kept: True, refresh)
    assert renewed_now == Credentials("pna_new", "pnr_new", expires_ms=2)
    assert [old.refresh_token for old in renewed] == ["pnr_old"]
    assert profiles.credentials("home") == Credentials("pna_new", "pnr_new", expires_ms=2)


async def test_a_lock_held_too_long_is_said_to_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pan import profiles as module

    monkeypatch.setattr(module, "LOCK_WAIT_S", 0.1)
    profiles = Profiles(tmp_path, FileVault(tmp_path / "credentials"))
    async with profiles.locked("home"):
        with pytest.raises(PanError) as refused:
            await profiles.store("home", Credentials(TOKEN))
    assert "Another pan" in refused.value.message
    await profiles.store("home", Credentials(TOKEN))
