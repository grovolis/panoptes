import base64
import re

import pyotp

from panoptes.auth.totp import new_secret, provisioning_uri, qr_data_uri, verify_code

NOW_MS = 1_767_323_045_000
STEP_MS = 30_000


def code_at(secret: str, at_ms: int) -> str:
    return pyotp.TOTP(secret).at(at_ms // 1000)


def test_totp_accepts_now_and_one_step_either_side() -> None:
    secret = new_secret()
    for drift in (-STEP_MS, 0, STEP_MS):
        assert verify_code(secret, code_at(secret, NOW_MS + drift), now_ms=NOW_MS, last_step=None)
    assert (
        verify_code(secret, code_at(secret, NOW_MS + 3 * STEP_MS), now_ms=NOW_MS, last_step=None)
        is None
    )
    assert (
        verify_code(secret, code_at(secret, NOW_MS - 3 * STEP_MS), now_ms=NOW_MS, last_step=None)
        is None
    )


def test_the_matched_step_is_returned() -> None:
    secret = new_secret()
    step = verify_code(secret, code_at(secret, NOW_MS), now_ms=NOW_MS, last_step=None)
    assert step == NOW_MS // STEP_MS


def test_totp_step_is_never_accepted_twice() -> None:
    secret = new_secret()
    code = code_at(secret, NOW_MS)
    step = verify_code(secret, code, now_ms=NOW_MS, last_step=None)
    assert step is not None
    assert verify_code(secret, code, now_ms=NOW_MS, last_step=step) is None


def test_an_earlier_step_is_not_accepted_after_a_later_one() -> None:
    secret = new_secret()
    later = verify_code(secret, code_at(secret, NOW_MS + STEP_MS), now_ms=NOW_MS, last_step=None)
    assert later is not None
    assert (
        verify_code(secret, code_at(secret, NOW_MS - STEP_MS), now_ms=NOW_MS, last_step=later)
        is None
    )


def test_totp_ignores_spaces_and_refuses_non_digits() -> None:
    secret = new_secret()
    code = code_at(secret, NOW_MS)
    spaced = f"{code[:3]} {code[3:]}"
    assert verify_code(secret, spaced, now_ms=NOW_MS, last_step=None) is not None
    for wrong in ("12345a", "", "1234567", "12345", "١٢٣٤٥٦"):
        assert verify_code(secret, wrong, now_ms=NOW_MS, last_step=None) is None


def test_secret_is_160_bits_base32() -> None:
    assert re.fullmatch(r"[A-Z2-7]{32}", new_secret())
    assert new_secret() != new_secret()


def test_uri_and_qr() -> None:
    uri = provisioning_uri("JBSWY3DPEHPK3PXP", "owner")
    assert uri.startswith("otpauth://totp/Panoptes:owner?")
    assert "issuer=Panoptes" in uri
    assert "secret=JBSWY3DPEHPK3PXP" in uri
    assert qr_data_uri(uri).startswith("data:image/svg+xml;base64,")


def test_the_qr_code_carries_its_own_light_ground() -> None:
    # A code is scanned dark on light with a quiet zone of four modules round it, whatever the
    # page's theme is, so the image draws both itself.
    image = qr_data_uri(provisioning_uri("JBSWY3DPEHPK3PXP", "owner"))
    svg = base64.b64decode(image.split(",", 1)[1]).decode()
    ground = re.search(r'<path fill="#fff" d="M0 0h(\d+)v(\d+)h-\d+z"/>', svg)
    assert ground is not None
    assert ground.group(1) == ground.group(2)
    assert svg.index(ground.group(0)) < svg.index('stroke="#000"')
    # The first dark module begins after the four of the quiet zone.
    assert re.search(r'stroke="#000" d="M4 4\.5h7', svg)


def test_a_user_name_cannot_inject_uri_parameters() -> None:
    uri = provisioning_uri("JBSWY3DPEHPK3PXP", "a?issuer=Evil&x=")
    assert "issuer=Evil" not in uri
