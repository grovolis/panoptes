import json

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from panoptes.notify import webpush
from panoptes.notify.message import Message, Section
from panoptes.notify.webpush import Subscription, b64, unb64

# RFC 8291, appendix A.
PLAIN = unb64("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24")
AS_PRIVATE = unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")
AS_PUBLIC = (
    "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"
)
UA_PRIVATE = unb64("q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94")
UA_PUBLIC = unb64(
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
)
SALT = unb64("DGv6ra1nlYgDCS1FRnbzlw")
AUTH = unb64("BTBZMqHH6r4Tts7J_aSIgg")
HEADER = "DGv6ra1nlYgDCS1FRnbzlwAAEABB" + AS_PUBLIC
CIPHERTEXT = "8pfeW0KbunFT06SuDKoJH9Ql87S1QUrdirN6GcG7sFz1y1sqLgVi1VhjVkHsUoEsbI_0LpXMuGvnzQ"

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"


def _private(raw: bytes) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def test_encrypts_the_rfc_8291_example_exactly() -> None:
    sealed = webpush.encrypt(PLAIN, UA_PUBLIC, AUTH, sender=_private(AS_PRIVATE), salt=SALT)
    assert len(sealed) == 86 + len(unb64(CIPHERTEXT))
    assert b64(sealed[:86]) == HEADER
    assert b64(sealed[86:]) == CIPHERTEXT


def _decrypt(sealed: bytes, ua_private: ec.EllipticCurvePrivateKey, auth: bytes) -> bytes:
    """The browser's side, written from RFC 8291 apart from the module."""
    salt, keyid = sealed[:16], sealed[21:86]
    assert int.from_bytes(sealed[16:20], "big") == 4096 and sealed[20] == 65
    ua_public = ua_private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    shared = ua_private.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), keyid)
    )

    def hkdf(s: bytes, ikm: bytes, info: bytes, n: int) -> bytes:
        return HKDF(algorithm=SHA256(), length=n, salt=s, info=info).derive(ikm)

    ikm = hkdf(auth, shared, b"WebPush: info\x00" + ua_public + keyid, 32)
    cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, sealed[86:], None)
    assert plain.endswith(b"\x02")
    return plain[:-1]


def test_each_message_has_its_own_sender_key_and_salt() -> None:
    first = webpush.encrypt(b"hello", UA_PUBLIC, AUTH)
    second = webpush.encrypt(b"hello", UA_PUBLIC, AUTH)
    assert first[:86] != second[:86]
    assert _decrypt(first, _private(UA_PRIVATE), AUTH) == b"hello"


def test_the_vapid_token_is_signed_for_the_push_service_s_origin() -> None:
    stored = webpush.new_server_key()
    header = webpush.authorization(ENDPOINT, stored, "https://hub.example.test", 1_000)
    assert header.startswith("vapid t=")
    token, key = header.removeprefix("vapid t=").split(", k=")
    assert key == webpush.public_key(stored)
    head, body, signature = token.split(".")
    assert json.loads(unb64(head)) == {"typ": "JWT", "alg": "ES256"}
    assert json.loads(unb64(body)) == {
        "aud": "https://fcm.googleapis.com",
        "exp": 1_000 + 12 * 3_600,
        "sub": "https://hub.example.test",
    }
    raw = unb64(signature)
    assert len(raw) == 64
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(key))
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public.verify(der, f"{head}.{body}".encode(), ec.ECDSA(SHA256()))
    with pytest.raises(InvalidSignature):
        public.verify(der, f"{head}.{body}x".encode(), ec.ECDSA(SHA256()))


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://fcm.googleapis.com/fcm/send/abc",
        "https://updates.push.services.mozilla.com/wpush/v2/abc",
        "https://web.push.apple.com/QGx1",
        "https://wns2-db5p.notify.windows.com/w/?token=abc",
        "https://fcm.googleapis.com:443/wp/abc",
    ],
)
def test_takes_the_known_push_services(endpoint: str) -> None:
    assert webpush.endpoint_problem(endpoint) is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/fcm/send/abc",
        "https://fcm.googleapis.com.example.test/abc",
        "https://example.test/push",
        "https://127.0.0.1/push",
        "https://notify.windows.com.example.test/w",
        "https://fcm.googleapis.com:8443/abc",
        "https://user:pass@fcm.googleapis.com/abc",
        "https://fcm.googleapis.com/abc#x",
        "https://[::1]/abc",
        "https://fcm.googleapis.com/" + "a" * 1_100,
        "https://fcm.googleapis.com/é",
        "",
    ],
)
def test_refuses_any_other_address(endpoint: str) -> None:
    assert webpush.endpoint_problem(endpoint) == webpush.ENDPOINT_REFUSED


def test_a_subscription_is_kept_and_read_back_whole() -> None:
    made = Subscription(ENDPOINT, UA_PUBLIC, AUTH, "https://hub.example.test")
    assert Subscription.read(made.stored()) == made
    assert Subscription.read("not json") is None
    assert Subscription.read(json.dumps({"endpoint": ENDPOINT})) is None
    wrong = json.loads(made.stored()) | {"endpoint": "https://example.test/x"}
    assert Subscription.read(json.dumps(wrong)) is None


def test_refuses_a_key_that_is_not_a_p256_point() -> None:
    with pytest.raises(ValueError, match="P-256"):
        webpush.browser_key(b"\x04" + b"\x00" * 64)
    with pytest.raises(ValueError, match="P-256"):
        webpush.browser_key(UA_PUBLIC[:33])


def _message(link: str | None, body: str = "Disk almost full") -> Message:
    return Message(
        title="Panoptes: nas needs you",
        sections=(Section(None, body, untrusted=True),),
        link=link,
    )


def test_the_payload_opens_the_issue_s_page_on_the_app_s_own_address() -> None:
    words = json.loads(webpush.payload(_message("https://hub.example.test/issues/12?tab=log")))
    assert words["path"] == "/issues/12?tab=log"
    assert words["title"] == "Panoptes: nas needs you"
    assert "Disk almost full" in words["body"]
    assert json.loads(webpush.payload(_message(None)))["path"] == "/"
    assert json.loads(webpush.payload(_message("https://x.example.test//evil")))["path"] == "/"


def test_the_payload_is_bounded_for_a_notification() -> None:
    words = json.loads(webpush.payload(_message(None, body="é" * 5_000)))
    assert len(words["body"]) == webpush.MAX_BODY
    assert words["body"].endswith("…")
    assert len(webpush.payload(_message(None, body="😀" * 5_000))) < 3_993
