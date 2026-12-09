"""Sends a notification to a browser that subscribed in the web app, through its push service.

Standard Web Push: the message is encrypted for the browser's own key (RFC 8291, `aes128gcm` of
RFC 8188), so the push service carries a blob it cannot read, and each request is signed with
the hub's VAPID key (RFC 8292), which the browser bound the subscription to. The hub posts only to
the push services of the browsers it knows, never to an address a caller chose freely, since a
subscription's endpoint comes from the browser. Only this module sends to a push service, as only
`send.py` sends through Apprise.
"""

import base64
import json
import os
import time
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from panoptes.notify.message import CUT, Message, render
from panoptes.notify.send import SendResult

MAX_TITLE = 120
MAX_BODY = 400
MAX_ENDPOINT = 1_024
TIMEOUT_SECONDS = 10.0
# A day: an alert older than that is better read in the digest.
TTL_SECONDS = 86_400
# Twelve hours, inside the day push services allow.
TOKEN_SECONDS = 12 * 3_600
RECORD_SIZE = 4_096
type Urgency = Literal["normal", "high"]

# The push services of Chrome and the browsers built on it (Firebase), Firefox (Mozilla), Safari
# on every Apple platform (Apple) and Edge (Windows Push Notification Services).
_EXACT_HOSTS = frozenset(
    {"fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com"}
)
_HOST_SUFFIXES = (".push.apple.com", ".notify.windows.com", ".push.services.mozilla.com")

ENDPOINT_REFUSED = (
    "Must be the https address of a known browser push service (Google, Mozilla, Apple or "
    "Microsoft)."
)
KEY_REFUSED = "Must be the browser's P-256 public key, base64url."
AUTH_REFUSED = "Must be the browser's 16-byte authentication secret, base64url."

_B64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=")


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    """Base64url with or without padding, as browsers give keys; ValueError for anything else."""
    if not text or any(c not in _B64URL for c in text):
        raise ValueError("Not base64url.")
    text = text.rstrip("=")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def endpoint_problem(endpoint: str) -> str | None:
    """Why the hub will not post to this endpoint, or None when it is a known push service's."""
    if not endpoint.isascii() or not 0 < len(endpoint) <= MAX_ENDPOINT:
        return ENDPOINT_REFUSED
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        return ENDPOINT_REFUSED
    host = (parts.hostname or "").lower()
    known = host in _EXACT_HOSTS or any(host.endswith(s) for s in _HOST_SUFFIXES)
    if (
        parts.scheme != "https"
        or not known
        or port not in (None, 443)
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
    ):
        return ENDPOINT_REFUSED
    return None


def browser_key(raw: bytes) -> ec.EllipticCurvePublicKey:
    """The browser's key, refused unless it is an uncompressed point on P-256."""
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError(KEY_REFUSED)
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except ValueError:
        raise ValueError(KEY_REFUSED) from None


@dataclass(frozen=True)
class Subscription:
    """What a browser gave when it subscribed, and the contact its pushes are signed with."""

    endpoint: str
    key: bytes
    auth: bytes
    subject: str

    def stored(self) -> str:
        """As the channel's sealed address keeps it."""
        return json.dumps(
            {
                "endpoint": self.endpoint,
                "key": b64(self.key),
                "auth": b64(self.auth),
                "subject": self.subject,
            },
            separators=(",", ":"),
        )

    @classmethod
    def read(cls, stored: str) -> Subscription | None:
        try:
            found = json.loads(stored)
            made = cls(
                endpoint=str(found["endpoint"]),
                key=unb64(found["key"]),
                auth=unb64(found["auth"]),
                subject=str(found["subject"]),
            )
        except ValueError, KeyError, TypeError:
            return None
        if endpoint_problem(made.endpoint) is not None or len(made.auth) != 16:
            return None
        try:
            browser_key(made.key)
        except ValueError:
            return None
        return made


def new_server_key() -> str:
    """A fresh VAPID private key, as the hub keeps it: the scalar, base64url."""
    key = ec.generate_private_key(ec.SECP256R1())
    return b64(key.private_numbers().private_value.to_bytes(32, "big"))


def server_key(stored: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(unb64(stored), "big"), ec.SECP256R1())


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def public_key(stored: str) -> str:
    """The VAPID public key a browser subscribes with (`applicationServerKey`), base64url."""
    return b64(_point(server_key(stored).public_key()))


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(
    plain: bytes,
    ua_public: bytes,
    auth: bytes,
    *,
    sender: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """One `aes128gcm` record for the browser (RFC 8291, section 3). `sender` and `salt` are
    given only by the RFC's test vector; otherwise each message has its own."""
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    as_public = _point(sender.public_key())
    shared = sender.exchange(ec.ECDH(), browser_key(ua_public))
    ikm = _hkdf(auth, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    # A single record ends with the delimiter 2 and no padding.
    sealed = AESGCM(cek).encrypt(nonce, plain + b"\x02", None)
    header = salt + RECORD_SIZE.to_bytes(4, "big") + bytes([len(as_public)]) + as_public
    return header + sealed


def authorization(endpoint: str, stored_key: str, subject: str, now_s: int) -> str:
    """The `Authorization` header of RFC 8292: a JWT for the push service's origin, signed
    ES256, and the public key it is checked with."""
    parts = urlsplit(endpoint)
    head = b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": now_s + TOKEN_SECONDS}
    claims["sub"] = subject
    body = b64(json.dumps(claims, separators=(",", ":")).encode())
    signing = f"{head}.{body}".encode()
    key = server_key(stored_key)
    r, s = decode_dss_signature(key.sign(signing, ec.ECDSA(SHA256())))
    signature = b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={head}.{body}.{signature}, k={public_key(stored_key)}"


def _bounded(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - len(CUT)] + CUT


def _path(link: str | None) -> str:
    """The page the notification opens, as a path on whatever address the app was installed
    from, since the hub's base address and the app's may differ."""
    if link is None:
        return "/"
    parts = urlsplit(link)
    path = parts.path or "/"
    if not path.startswith("/") or path.startswith("//"):
        return "/"
    return path + (f"?{parts.query}" if parts.query else "")


def payload(message: Message) -> bytes:
    """What the browser shows: the message's own words as text, bounded for a notification."""
    title, body = render(message, "text")
    words = {
        "title": _bounded(title, MAX_TITLE),
        "body": _bounded(body, MAX_BODY),
        "path": _path(message.link),
    }
    return json.dumps(words, separators=(",", ":"), ensure_ascii=False).encode()


# A test swaps it for one over a fake push service.
TRANSPORT: httpx.AsyncBaseTransport | None = None


async def send(
    subscription: Subscription,
    stored_key: str,
    message: Message,
    *,
    urgency: Urgency = "high",
    now_s: int | None = None,
) -> SendResult:
    """Encrypt the message for the browser and post it to its push service, once."""
    if endpoint_problem(subscription.endpoint) is not None:
        return SendResult(False, "address")
    now_s = int(time.time()) if now_s is None else now_s
    body = encrypt(payload(message), subscription.key, subscription.auth)
    headers = {
        "Authorization": authorization(
            subscription.endpoint, stored_key, subscription.subject, now_s
        ),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(TTL_SECONDS),
        "Urgency": urgency,
    }
    try:
        async with httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS, transport=TRANSPORT, follow_redirects=False
        ) as client:
            answer = await client.post(subscription.endpoint, content=body, headers=headers)
    except httpx.TimeoutException:
        return SendResult(False, "timeout")
    except httpx.HTTPError:
        return SendResult(False, "failed")
    if 200 <= answer.status_code < 300:
        return SendResult(True)
    if answer.status_code in (404, 410):
        # The browser unsubscribed, or its push service forgot it.
        return SendResult(False, "gone")
    if answer.status_code in (400, 401, 403, 413):
        return SendResult(False, "refused")
    # 429 and 5xx: worth another attempt later, as the courier's retries give.
    return SendResult(False, "failed")
