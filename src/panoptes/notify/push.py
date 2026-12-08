"""Sends a notification to a paired phone, through the project's relay, sealed for that phone.

The relay and Apple see the phone's token and an opaque blob; only the phone's own key, made on
the phone and never sent, opens it. Sealing is ECIES over P-256: an ephemeral key's agreement with
the phone's public key, HKDF-SHA256 over it, AES-256-GCM. The layout is the app's to open
(`clients/ios/PanoptesKit`), so it changes only with a new version byte. Only this module sends to
the relay, as only `send.py` sends through Apprise.
"""

import base64
import json
import os
from dataclasses import dataclass
from typing import Literal

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from panoptes.notify.message import CUT, Message, render
from panoptes.notify.send import SendResult

VERSION = 1
INFO = b"panoptes push v1"
MAX_PUSH_TITLE = 120
MAX_PUSH_BODY = 400
TIMEOUT_SECONDS = 10.0
type Environment = Literal["sandbox", "production"]


@dataclass(frozen=True)
class Device:
    """A paired phone: its APNs token, its public key (X9.63, 65 bytes) and Apple's environment."""

    token: str
    key: bytes
    environment: Environment

    def stored(self) -> str:
        """As the channel's sealed address keeps it."""
        return json.dumps(
            {"token": self.token, "key": _b64(self.key), "environment": self.environment},
            separators=(",", ":"),
        )

    @classmethod
    def read(cls, stored: str) -> Device | None:
        try:
            found = json.loads(stored)
            key = unb64(found["key"])
            environment = found["environment"]
            if environment not in ("sandbox", "production"):
                return None
            return cls(token=str(found["token"]), key=key, environment=environment)
        except ValueError, KeyError, TypeError:
            return None


_B64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    """Base64url without padding, as the app sends a key; ValueError for anything else."""
    if not text or any(c not in _B64URL for c in text):
        raise ValueError("Not base64url.")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def public_key(raw: bytes) -> ec.EllipticCurvePublicKey:
    """The phone's key, refused unless it is an uncompressed point on P-256."""
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("The key is not an uncompressed P-256 point.")
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except ValueError:
        raise ValueError("The key is not a point on P-256.") from None


def _bounded(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - len(CUT)] + CUT


def payload(message: Message, *, issue: int | None, at_ms: int) -> dict[str, object]:
    """What the phone shows: the alert's own words as text, bounded for a notification."""
    title, body = render(message, "text")
    return {
        "v": VERSION,
        "title": _bounded(title, MAX_PUSH_TITLE),
        "body": _bounded(body, MAX_PUSH_BODY),
        "issue": issue,
        "at": at_ms,
    }


def seal(
    key: bytes,
    words: dict[str, object],
    *,
    ephemeral: ec.EllipticCurvePrivateKey | None = None,
    nonce: bytes | None = None,
) -> str:
    """The words sealed for the phone whose public key this is, base64url without padding.
    `ephemeral` and `nonce` are given only by the test vector; otherwise each seal is fresh."""
    phone = public_key(key)
    ephemeral = ephemeral or ec.generate_private_key(ec.SECP256R1())
    nonce = nonce or os.urandom(12)
    spoken = ephemeral.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    shared = ephemeral.exchange(ec.ECDH(), phone)
    derived = HKDF(algorithm=SHA256(), length=32, salt=spoken, info=INFO).derive(shared)
    plain = json.dumps(words, separators=(",", ":"), ensure_ascii=False).encode()
    sealed = AESGCM(derived).encrypt(nonce, plain, None)
    return _b64(bytes([VERSION]) + spoken + nonce + sealed)


# A test swaps it for one over a fake relay.
TRANSPORT: httpx.AsyncBaseTransport | None = None


async def send(
    relay: str | None,
    device: Device,
    message: Message,
    *,
    issue: int | None,
    at_ms: int,
    collapse: str | None = None,
) -> SendResult:
    """Seal the message for the phone and hand it to the relay, once."""
    if relay is None:
        return SendResult(False, "no_relay")
    blob = seal(device.key, payload(message, issue=issue, at_ms=at_ms))
    body = {
        "token": device.token,
        "environment": device.environment,
        "blob": blob,
        "collapse": collapse,
    }
    try:
        async with httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS, transport=TRANSPORT, follow_redirects=False
        ) as client:
            answer = await client.post(f"{relay.rstrip('/')}/v1/push", json=body)
    except httpx.TimeoutException:
        return SendResult(False, "timeout")
    except httpx.HTTPError:
        return SendResult(False, "failed")
    if answer.status_code == 200:
        return SendResult(True)
    if answer.status_code == 410:
        return SendResult(False, "gone")
    if answer.status_code == 400:
        return SendResult(False, "refused")
    # 429 and 502: worth another attempt later, as the courier's retries give.
    return SendResult(False, "failed")
