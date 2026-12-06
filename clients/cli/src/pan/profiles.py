"""The hubs pan knows, each under a profile's name, and the credentials it holds for each.

A profile's address is kept in `config.json`; its credentials in the system's keychain when there
is one, or else in a file of their own that only the user can read. Every file is replaced whole,
through a file beside it renamed over it, so that a pan stopped half-way leaves the old one, never
half of the new. Anything that rewrites a profile's credentials holds that profile's lock, so that
two pans refreshing at once refresh once: the second waits, then finds the first one's result.
"""

import asyncio
import contextlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from pan.errors import AUTHENTICATION, REFUSED, UNEXPECTED, USAGE, PanError
from pan.hub import origin_of

# `pan.main` refuses to run on Windows, saying so, before anything here is used.
if sys.platform != "win32":
    import fcntl

# Lower case only, so that two names never share a file where case is not told apart, and a
# letter or digit first, so that a name cannot be `.`, `..` or hidden.
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
DEFAULT_PROFILE = "default"
# The keychain's service, under which each profile's credentials are kept by its name.
SERVICE = "panoptes-cli"
# Another pan refreshing holds the lock for one request to the hub, which `oauth.RENEWAL_TIMEOUT`
# bounds at 40 s in all, so this outlasts that and is short enough to say so rather than hang.
LOCK_WAIT_S = 60.0
_LOCK_POLL_S = 0.05


@dataclass(frozen=True)
class Credentials:
    """What pan presents to a hub: an owner-made token, or an access token with the refresh token
    that renews it and when it expires; and the origin they were issued by, the only one pan ever
    sends them to."""

    # Never in a representation, so that no traceback or log record can show them.
    token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_ms: int | None = None
    origin: str | None = None

    def dumps(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def loads(cls, text: str) -> Credentials | None:
        try:
            kept = json.loads(text)
        except ValueError:
            return None
        if not isinstance(kept, dict):
            return None
        token, refresh = kept.get("token"), kept.get("refresh_token")
        expires, origin = kept.get("expires_ms"), kept.get("origin")
        if (
            not isinstance(token, str)
            or not (refresh is None or isinstance(refresh, str))
            or not (expires is None or (isinstance(expires, int) and not isinstance(expires, bool)))
            or not (origin is None or isinstance(origin, str))
        ):
            return None
        return cls(token, refresh, expires, None if origin is None else origin_of(origin))


def checked_name(name: str) -> str:
    if not _NAME.fullmatch(name) or not name.isascii():
        raise PanError(
            "A profile's name is 1 to 64 lower-case letters, digits, dots, dashes and "
            "underscores, starting with a letter or a digit.",
            USAGE,
        )
    return name


def chosen_profile(flag: str | None, env: Mapping[str, str], default: str | None) -> str:
    """The profile a command is for: `--profile`, then `PAN_PROFILE`, then the first one made."""
    for name in (flag, env.get("PAN_PROFILE")):
        if name is not None:
            return checked_name(name)
    return checked_name(default or DEFAULT_PROFILE)


@contextlib.contextmanager
def _local(path: Path) -> Iterator[None]:
    """A failure of this machine's files as pan's sentence, naming where it was."""
    try:
        yield
    except OSError as error:
        reason = error.strerror or error.__class__.__name__
        raise PanError(f"pan could not use {path}: {reason}.", UNEXPECTED) from error


def _write_whole(path: Path, text: str) -> None:
    """`text` in `path`, readable by the user alone, replacing what was there in one rename. It
    is called under the lock for that file, so a file staged beside it can only be left over from
    a pan that stopped half-way, and is swept."""
    with _local(path):
        _write(path, text)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for left in path.parent.glob(f".{path.name}.*"):
        with contextlib.suppress(FileNotFoundError):
            left.unlink()
    descriptor, staged = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        # mkstemp makes it 0600 already, so nothing else can open it while it is written.
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(staged, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
        raise


class Vault(Protocol):
    """Where a profile's credentials are kept, by the profile's name."""

    @property
    def kind(self) -> str: ...

    def read(self, profile: str) -> str | None: ...

    def write(self, profile: str, secret: str) -> None: ...

    def delete(self, profile: str) -> bool: ...


class FileVault:
    """A file for each profile, in a directory only the user can enter."""

    kind = "file"

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, profile: str) -> Path:
        return self.directory / f"{checked_name(profile)}.json"

    def read(self, profile: str) -> str | None:
        path = self._path(profile)
        with _local(path):
            try:
                return path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return None

    def write(self, profile: str, secret: str) -> None:
        with _local(self.directory):
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # mkdir leaves a directory made earlier, under another umask, as it was.
            self.directory.chmod(0o700)
        _write_whole(self._path(profile), secret)

    def delete(self, profile: str) -> bool:
        path = self._path(profile)
        with _local(path):
            try:
                path.unlink()
            except FileNotFoundError:
                return False
        return True


class KeyringVault:
    """The system's keychain, through `keyring`."""

    kind = "keyring"

    def __init__(self, backend: Any) -> None:
        self.backend = backend

    def read(self, profile: str) -> str | None:
        with _keychain():
            found: str | None = self.backend.get_password(SERVICE, profile)
        return found

    def write(self, profile: str, secret: str) -> None:
        with _keychain():
            self.backend.set_password(SERVICE, profile, secret)

    def delete(self, profile: str) -> bool:
        from keyring.errors import PasswordDeleteError

        with _keychain():
            try:
                self.backend.delete_password(SERVICE, profile)
            except PasswordDeleteError:
                return False
        return True


@contextlib.contextmanager
def _keychain() -> Iterator[None]:
    from keyring.errors import KeyringError, PasswordDeleteError

    try:
        yield
    except PasswordDeleteError:
        raise
    except (KeyringError, OSError) as error:
        # The backend's own message may hold anything; its kind is enough to look it up.
        raise PanError(
            f"pan could not use the system's keychain ({error.__class__.__name__}). Unlock it, "
            "or uninstall keyring to keep credentials in a file only you can read.",
            UNEXPECTED,
        ) from error


def default_vault(config_dir: Path, backend: Any = None) -> Vault:
    """The keychain when `keyring` is installed and finds a working one, else a file."""
    files = FileVault(config_dir / "credentials")
    try:
        import keyring
        from keyring.backends import fail, null
    except ImportError:
        return files
    found = keyring.get_keyring() if backend is None else backend
    # Both stand in for a keychain that is not there: one refuses everything, the other keeps
    # nothing, which would sign pan out at once.
    if isinstance(found, fail.Keyring | null.Keyring):
        return files
    return KeyringVault(found)


class Profiles:
    def __init__(self, config_dir: Path, vault: Vault | Callable[[], Vault]) -> None:
        """`vault` is where new credentials go, or what finds it when it is first needed, so that
        a command that needs no stored credentials never opens the keychain."""
        self.config_dir = config_dir
        self._vault = vault
        self.files = (
            vault if isinstance(vault, FileVault) else FileVault(config_dir / "credentials")
        )

    @property
    def vault(self) -> Vault:
        if callable(self._vault):
            self._vault = self._vault()
        return self._vault

    # --- the addresses, in config.json ---

    def _config(self) -> dict[str, Any]:
        path = self.config_dir / "config.json"
        try:
            with _local(path):
                try:
                    kept = json.loads(path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    return {"profiles": {}}
        except ValueError as error:
            raise PanError(
                f"{self.config_dir / 'config.json'} is not valid JSON.", USAGE
            ) from error
        if not isinstance(kept, dict) or not isinstance(kept.get("profiles"), dict):
            return {"profiles": {}}
        return kept

    def _update(self, change: Callable[[dict[str, Any]], None]) -> None:
        """Change config.json under its own lock, so that two pans changing different profiles
        keep both changes, and leave it untouched when nothing changed."""
        with self._config_locked():
            config = self._config()
            before = json.dumps(config, sort_keys=True)
            change(config)
            if json.dumps(config, sort_keys=True) != before:
                _write_whole(self.config_dir / "config.json", json.dumps(config, indent=2) + "\n")

    @contextlib.contextmanager
    def _config_locked(self) -> Iterator[None]:
        locks = self.config_dir / "locks"
        with _local(locks):
            locks.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(locks / "config.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            # Held only while a small file is read and written, so waiting is brief.
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def default(self) -> str | None:
        name = self._config().get("default")
        return name if isinstance(name, str) else None

    def _entry(self, profile: str) -> dict[str, Any]:
        entry = self._config()["profiles"].get(profile)
        return entry if isinstance(entry, dict) else {}

    def url(self, profile: str) -> str | None:
        url = self._entry(profile).get("url")
        return url if isinstance(url, str) else None

    def set_url(self, profile: str, url: str) -> None:
        def change(config: dict[str, Any]) -> None:
            config["profiles"].setdefault(profile, {})["url"] = url
            config.setdefault("default", profile)

        self._update(change)

    def _set_vault(self, profile: str, kind: str | None) -> None:
        def change(config: dict[str, Any]) -> None:
            entry = config["profiles"].setdefault(profile, {})
            if kind is None:
                entry.pop("vault", None)
            else:
                entry["vault"] = kind

        self._update(change)

    # --- the credentials ---

    def _vault_of(self, profile: str) -> Vault:
        # Where they were put, which may not be where new ones would go.
        kind = self._entry(profile).get("vault")
        if kind == FileVault.kind or (kind is None and isinstance(self._vault, FileVault)):
            return self.files
        if kind is None:
            # Nothing was ever kept for it: there is nothing to read, so no keychain to open.
            return self.files
        return self.vault

    def credentials(self, profile: str) -> Credentials | None:
        """The profile's credentials, bound to their origin. Those an earlier pan kept without one
        are bound to the profile's address, which they were checked against when kept, and are
        written with it at their next renewal; without an address they are bound to nothing,
        and pan never sends them."""
        text = self._vault_of(profile).read(profile)
        kept = None if text is None else Credentials.loads(text)
        if kept is None or kept.origin is not None:
            return kept
        address = self.url(profile)
        return kept if address is None else replace(kept, origin=origin_of(address))

    def _put(self, profile: str, credentials: Credentials) -> None:
        old = self._vault_of(profile)
        self.vault.write(profile, credentials.dumps())
        if old.kind != self.vault.kind:
            old.delete(profile)
        self._set_vault(profile, self.vault.kind)

    async def store(self, profile: str, credentials: Credentials) -> None:
        async with self.locked(profile):
            self._put(profile, credentials)

    async def forget(self, profile: str) -> bool:
        """Delete the profile's credentials, saying whether there were any."""
        async with self.locked(profile):
            gone = self._vault_of(profile).delete(profile)
            self._set_vault(profile, None)
        return gone

    async def refreshed(
        self,
        profile: str,
        due: Callable[[Credentials], bool],
        refresh: Callable[[Credentials], Awaitable[Credentials]],
    ) -> Credentials:
        """The profile's credentials, renewed by `refresh` first when `due` says so. They are
        read again once the lock is held, so that a pan that waited on another's refresh uses
        its result rather than spending the refresh token a second time."""
        async with self.locked(profile):
            kept = self.credentials(profile)
            if kept is None:
                raise PanError(
                    f"pan holds no credentials for the profile {profile}.", AUTHENTICATION
                )
            if not due(kept):
                return kept
            fresh = await refresh(kept)
            self._put(profile, fresh)
            return fresh

    @contextlib.asynccontextmanager
    async def locked(self, profile: str) -> AsyncIterator[None]:
        """The profile's lock, held across processes, while its credentials are rewritten."""
        locks = self.config_dir / "locks"
        with _local(locks):
            locks.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(
                locks / f"{checked_name(profile)}.lock", os.O_RDWR | os.O_CREAT, 0o600
            )
        try:
            deadline = time.monotonic() + LOCK_WAIT_S
            while not _try_lock(descriptor):
                if time.monotonic() > deadline:
                    raise PanError(
                        f"Another pan has held the profile {profile} for {LOCK_WAIT_S:.0f} "
                        "seconds; try again once it ends.",
                        REFUSED,
                    )
                await asyncio.sleep(_LOCK_POLL_S)
            try:
                yield
            finally:
                _unlock(descriptor)
        finally:
            os.close(descriptor)


def _try_lock(descriptor: int) -> bool:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unlock(descriptor: int) -> None:
    fcntl.flock(descriptor, fcntl.LOCK_UN)
