import base64
import os
import stat
from pathlib import Path

import pytest

from panoptes.config import load_settings
from panoptes.crypto import (
    KEY_MISMATCH,
    SecretBox,
    SecretUnreadable,
    derive_key,
    load_secret_key,
)
from panoptes.errors import StartupError

K = bytes(range(32))
OTHER = bytes(range(1, 33))
PLAINTEXT = "a synthetic value to seal"


def test_seal_round_trip_and_nonce_differs() -> None:
    box = SecretBox(K)
    first, second = box.seal("x", purpose="p"), box.seal("x", purpose="p")
    assert first != second
    assert box.open(first, purpose="p") == box.open(second, purpose="p") == "x"
    assert first.startswith("v1.")


def test_seal_keeps_any_text() -> None:
    box = SecretBox(K)
    for text in ("", "é ü 漢字 🙂", "x" * 10_000):
        assert box.open(box.seal(text, purpose="p"), purpose="p") == text


def _tampered(sealed: str) -> str:
    raw = bytearray(base64.urlsafe_b64decode(sealed.removeprefix("v1.")))
    raw[-1] ^= 1
    return "v1." + base64.urlsafe_b64encode(bytes(raw)).decode()


def test_open_refuses_wrong_purpose_wrong_key_and_tampering() -> None:
    box = SecretBox(K)
    sealed = box.seal(PLAINTEXT, purpose="account.totp_secret")
    purpose = "account.totp_secret"
    attempts = [
        (box, sealed, "check"),
        (SecretBox(OTHER), sealed, purpose),
        (box, _tampered(sealed), purpose),
        (box, sealed.replace("v1.", "v2.", 1), purpose),
        (box, "v1.not base64!", purpose),
        (box, "v1.", purpose),
        (box, PLAINTEXT, purpose),
    ]
    for opener, value, used in attempts:
        with pytest.raises(SecretUnreadable) as error:
            opener.open(value, purpose=used)
        message = str(error.value)
        assert PLAINTEXT not in message
        assert K.hex() not in message and base64.b64encode(K).decode() not in message
        # Nothing chained that could carry either.
        assert error.value.__cause__ is None and error.value.__context__ is None


def test_a_key_must_be_32_bytes() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        SecretBox(bytes(16))


def test_env_key_is_stretched(tmp_path: Path) -> None:
    value = "k" * 40
    settings = load_settings({"PANOPTES_DATA_DIR": str(tmp_path), "PANOPTES_SECRET_KEY": value})
    key = load_secret_key(settings)
    assert key == derive_key(value) and len(key) == 32 and key != value.encode()[:32]
    assert derive_key("l" * 40) != key


def test_generated_key_file_is_private_and_reused(tmp_path: Path) -> None:
    settings = load_settings({"PANOPTES_DATA_DIR": str(tmp_path)})
    first = load_secret_key(settings)
    path = tmp_path / "secret.key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(first) == 32
    assert base64.urlsafe_b64decode(path.read_text().strip()) == first
    assert load_secret_key(settings) == first


def test_env_key_wins_over_the_file(tmp_path: Path) -> None:
    from_file = load_secret_key(load_settings({"PANOPTES_DATA_DIR": str(tmp_path)}))
    value = "e" * 32
    settings = load_settings({"PANOPTES_DATA_DIR": str(tmp_path), "PANOPTES_SECRET_KEY": value})
    assert load_secret_key(settings) == derive_key(value) != from_file


@pytest.mark.parametrize("content", ["", "short", base64.urlsafe_b64encode(bytes(16)).decode()])
def test_a_damaged_key_file_is_one_plain_sentence(tmp_path: Path, content: str) -> None:
    (tmp_path / "secret.key").write_text(content)
    with pytest.raises(StartupError) as error:
        load_secret_key(load_settings({"PANOPTES_DATA_DIR": str(tmp_path)}))
    message = str(error.value)
    assert str(tmp_path / "secret.key") in message and "\n" not in message
    assert "reset-2fa" in message
    if content:
        assert content not in message


def test_a_second_load_during_creation_reads_the_same_whole_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = load_settings({"PANOPTES_DATA_DIR": str(tmp_path)})
    path = tmp_path / "secret.key"
    real_link = os.link
    seen: list[bytes] = []

    def link(source: str, target: str) -> None:
        # Another process starting in the moment before the first key is in place: the key's
        # name does not exist yet, rather than existing empty.
        if not seen:
            assert not path.exists()
            seen.append(b"")
            seen.append(load_secret_key(settings))
        real_link(source, target)

    monkeypatch.setattr(os, "link", link)
    first = load_secret_key(settings)
    assert first == seen[1] and len(first) == 32
    assert base64.urlsafe_b64decode(path.read_text().strip()) == first
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [entry.name for entry in tmp_path.iterdir()] == ["secret.key"]


def test_an_existing_key_is_never_replaced(tmp_path: Path) -> None:
    settings = load_settings({"PANOPTES_DATA_DIR": str(tmp_path)})
    original = base64.urlsafe_b64encode(bytes(range(32))).decode() + "\n"
    (tmp_path / "secret.key").write_text(original)
    assert load_secret_key(settings) == bytes(range(32))
    assert (tmp_path / "secret.key").read_text() == original


def test_creating_the_key_flushes_the_file_and_its_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[int] = []
    real_fsync = os.fsync

    def fsync(descriptor: int) -> None:
        synced.append(descriptor)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", fsync)
    load_secret_key(load_settings({"PANOPTES_DATA_DIR": str(tmp_path)}))
    assert len(synced) == 2


def test_key_mismatch_names_every_secret() -> None:
    assert KEY_MISMATCH == (
        "The secrets in the database were sealed with another key, so Panoptes will not start: "
        "set PANOPTES_SECRET_KEY (or restore secret.key) to the key they were sealed with, or run "
        "panoptes reset-2fa to start again with this one. That deletes every stored secret, so "
        "type the model keys, the channels' addresses, the Home Assistant token and the "
        "heartbeat's address again, and add each Docker host again."
    )


def test_derive_is_stable_for_a_label_and_differs_across_labels() -> None:
    box = SecretBox(K)
    first = box.derive("mcp-aliases")
    assert len(first) == 32
    assert first == SecretBox(K).derive("mcp-aliases")
    assert first != box.derive("another purpose")
    assert first != K


def test_derive_differs_across_keys() -> None:
    assert SecretBox(K).derive("mcp-aliases") != SecretBox(OTHER).derive("mcp-aliases")
