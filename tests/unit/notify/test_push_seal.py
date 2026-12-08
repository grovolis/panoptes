"""What the hub seals for a paired phone: only the phone's key opens it, and the relay and Apple
see an opaque blob. The layout is the one the app opens (`clients/ios`), checked from both sides
by a vector `scripts/ios_fixtures.py` writes."""

import base64
import json

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from panoptes.notify.message import Message, Section
from panoptes.notify.push import INFO, MAX_PUSH_BODY, MAX_PUSH_TITLE, payload, seal


def device() -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    return key, key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def unpad(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def opened(private: ec.EllipticCurvePrivateKey, blob: str) -> dict[str, object]:
    raw = unpad(blob)
    assert raw[0] == 1
    ephemeral, nonce, sealed = raw[1:66], raw[66:78], raw[78:]
    shared = private.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ephemeral)
    )
    key = HKDF(algorithm=SHA256(), length=32, salt=ephemeral, info=INFO).derive(shared)
    found: dict[str, object] = json.loads(AESGCM(key).decrypt(nonce, sealed, None))
    return found


def test_only_the_phones_key_opens_what_is_sealed_for_it() -> None:
    private, public = device()
    blob = seal(public, {"v": 1, "title": "Disk full", "body": "db-1", "issue": 7, "at": 1})
    assert "=" not in blob and "Disk" not in blob
    assert opened(private, blob) == {
        "v": 1,
        "title": "Disk full",
        "body": "db-1",
        "issue": 7,
        "at": 1,
    }
    other, _ = device()
    with pytest.raises(Exception):  # noqa: B017  (any failure to open is the point)
        opened(other, blob)


def test_each_seal_differs_even_for_the_same_words() -> None:
    _, public = device()
    words = {"v": 1, "title": "t", "body": "b", "issue": None, "at": 1}
    assert seal(public, words) != seal(public, words)


def test_a_key_that_is_no_point_on_the_curve_is_refused() -> None:
    with pytest.raises(ValueError, match="key"):
        seal(b"\x04" + b"\x00" * 64, {"v": 1})


def test_the_payload_is_the_alerts_own_words_bounded_and_untouched_by_markup() -> None:
    long = "x" * 1_000
    message = Message("Disk full on db-1 <b>", (Section("Summary", long, True),), None)
    words = payload(message, issue=12, at_ms=5)
    assert words["v"] == 1 and words["issue"] == 12 and words["at"] == 5
    assert words["title"] == "Disk full on db-1 <b>"
    assert isinstance(words["body"], str) and len(words["body"]) <= MAX_PUSH_BODY
    assert len(str(words["title"])) <= MAX_PUSH_TITLE
