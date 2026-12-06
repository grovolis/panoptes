"""Secrets sealed at rest, under one key the hub holds outside the database.

A sealed value is `v1.` and the base64url of a 12-byte nonce followed by the AES-256-GCM
ciphertext, with the purpose as associated data, so that a value copied from one place to another
does not open there. Migration 0007 keeps its own frozen copy of this format; a test holds the two
together.
"""

import base64
import binascii
import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import Text, cast, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from panoptes.db.schema import settings as settings_table
from panoptes.errors import StartupError

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from panoptes.config import Settings

KEY_BYTES = 32
_VERSION = "v1."
_NONCE_BYTES = 12
KEY_FILE = "secret.key"
CHECK_KEY = "secrets.check"
CHECK_PURPOSE = "check"
_CHECK_TEXT = "panoptes"

KEY_MISMATCH = (
    "The secrets in the database were sealed with another key, so Panoptes will not start: "
    "set PANOPTES_SECRET_KEY (or restore secret.key) to the key they were sealed with, or run "
    "panoptes reset-2fa to start again with this one. That deletes every stored secret, so "
    "type the model keys, the channels' addresses, the Home Assistant token and the "
    "heartbeat's address again, and add each Docker host again."
)


class SecretUnreadable(Exception):
    """A sealed value that will not open: the wrong key, the wrong purpose or a changed value."""

    def __init__(self) -> None:
        super().__init__("A sealed secret could not be opened.")


class SecretBox:
    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise ValueError(f"A secret key is {KEY_BYTES} bytes.")
        self._key = key
        self._aead = AESGCM(key)

    def derive(self, label: str) -> bytes:
        """A key of its own for one purpose, so that a use of the key outside sealing (a keyed
        hash, say) never shares it with the seal, and a new secret key changes it too."""
        return HKDF(
            algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=label.encode()
        ).derive(self._key)

    def seal(self, plaintext: str, *, purpose: str) -> str:
        nonce = os.urandom(_NONCE_BYTES)
        sealed = self._aead.encrypt(nonce, plaintext.encode(), purpose.encode())
        return _VERSION + base64.urlsafe_b64encode(nonce + sealed).decode()

    def open(self, sealed: str, *, purpose: str) -> str:
        # Every failure is the same exception, raised outside the handler, so that no chained
        # error carries the text or the key into a traceback.
        plaintext = self._open(sealed, purpose)
        if plaintext is None:
            raise SecretUnreadable
        return plaintext

    def _open(self, sealed: str, purpose: str) -> str | None:
        if not sealed.startswith(_VERSION):
            return None
        try:
            raw = base64.urlsafe_b64decode(sealed.removeprefix(_VERSION).encode())
            if len(raw) <= _NONCE_BYTES:
                return None
            nonce, ciphertext = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
            return self._aead.decrypt(nonce, ciphertext, purpose.encode()).decode()
        except binascii.Error, ValueError, InvalidTag:
            return None


def derive_key(text: str) -> bytes:
    # A passphrase of any shape becomes a key of the right size; it is long enough not to need a
    # slow hash.
    return HKDF(
        algorithm=hashes.SHA256(), length=KEY_BYTES, salt=b"panoptes", info=b"secrets v1"
    ).derive(text.encode())


def load_secret_key(settings: Settings) -> bytes:
    """PANOPTES_SECRET_KEY when it is set, otherwise the key kept in the data directory, made the
    first time it is needed."""
    if settings.secret_key is not None:
        return derive_key(settings.secret_key.get_secret_value())
    path = settings.data_dir / KEY_FILE
    _create_key_file(path)
    text = path.read_text()
    try:
        key = base64.urlsafe_b64decode(text.strip().encode())
    except binascii.Error, ValueError:
        key = b""
    if len(key) != KEY_BYTES:
        raise StartupError(
            f"The secret key at {path} is not one Panoptes made; restore it from a backup, or "
            "remove it and run panoptes reset-2fa."
        )
    return key


def _create_key_file(path: Path) -> None:
    # Written whole and flushed to disk under another name, then linked into place: the key's own
    # name never shows an empty or partial file to a second process starting at the same moment,
    # a crash leaves either no key or the whole of it, and a key that is already there is never
    # replaced, since a link refuses an existing name.
    if path.exists():
        return
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w") as file:
            file.write(base64.urlsafe_b64encode(os.urandom(KEY_BYTES)).decode() + "\n")
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            return
    finally:
        os.unlink(temporary)
    # The new name is durable only once its directory is, and the database is about to hold
    # secrets sealed under this key.
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


async def key_matches(conn: AsyncConnection, box: SecretBox) -> bool | None:
    """Whether the stored check opens under this key, or None when there is no check yet."""
    row = (
        await conn.execute(
            select(cast(settings_table.c.value, Text)).where(settings_table.c.key == CHECK_KEY)
        )
    ).first()
    if row is None:
        return None
    return _opens(box, row[0]) == _CHECK_TEXT


async def check_key(conn: AsyncConnection, box: SecretBox) -> None:
    """Refuse a key other than the one the database's secrets were sealed with, before anything
    reads them. Run inside a transaction: it writes the check when there is none."""
    matches = await key_matches(conn, box)
    if matches is None:
        await conn.execute(
            sqlite_insert(settings_table)
            .values(key=CHECK_KEY, value=box.seal(_CHECK_TEXT, purpose=CHECK_PURPOSE))
            .on_conflict_do_nothing()
        )
    elif not matches:
        raise StartupError(KEY_MISMATCH)


def _opens(box: SecretBox, raw: str) -> str | None:
    try:
        sealed = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(sealed, str):
        return None
    try:
        return box.open(sealed, purpose=CHECK_PURPOSE)
    except SecretUnreadable:
        return None


async def reset_key_check(conn: AsyncConnection, box: SecretBox) -> None:
    """Make the check this key's, for reset-2fa, which starts the secrets again under it."""
    value = box.seal(_CHECK_TEXT, purpose=CHECK_PURPOSE)
    await conn.execute(
        sqlite_insert(settings_table)
        .values(key=CHECK_KEY, value=value)
        .on_conflict_do_update(index_elements=[settings_table.c.key], set_={"value": value})
    )
