"""A browser that subscribes to Web Push, and the push service it was given, for the hub to post
to: the service records what arrives and the browser opens it, as RFC 8291 says a browser does."""

import json
from dataclasses import dataclass, field
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from panoptes.notify.webpush import b64

ENDPOINT = "https://fcm.googleapis.com/fcm/send/fake-browser"


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=SHA256(), length=length, salt=salt, info=info).derive(ikm)


@dataclass
class Browser:
    endpoint: str = ENDPOINT
    private: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )
    auth: bytes = b"0123456789abcdef"

    @property
    def public(self) -> bytes:
        return self.private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)

    def subscription(self, **changes: Any) -> dict[str, Any]:
        """What the web app sends when the browser subscribes."""
        return {
            "endpoint": self.endpoint,
            "key": b64(self.public),
            "auth": b64(self.auth),
            "name": "Firefox",
        } | changes

    def open(self, body: bytes) -> dict[str, Any]:
        salt, keyid = body[:16], body[21 : 21 + body[20]]
        shared = self.private.exchange(
            ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), keyid)
        )
        ikm = _hkdf(self.auth, shared, b"WebPush: info\x00" + self.public + keyid, 32)
        cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
        nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
        plain = AESGCM(cek).decrypt(nonce, body[21 + body[20] :], None)
        found: dict[str, Any] = json.loads(plain.removesuffix(b"\x02"))
        return found


@dataclass
class PushService:
    status: int = 201
    seen: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return httpx.Response(self.status)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)
