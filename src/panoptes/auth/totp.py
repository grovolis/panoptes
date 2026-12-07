import base64
import hmac
import io
import re

import pyotp
import segno

ISSUER = "Panoptes"
STEP_SECONDS = 30
# One step either side, for a phone clock a few seconds out.
_TOLERANCE = 1
_SHAPE = re.compile(r"[0-9]{6}")


def new_secret() -> str:
    # 32 base32 characters are 160 bits, what RFC 4226 recommends for HMAC-SHA-1.
    return pyotp.random_base32(32)


def provisioning_uri(secret: str, username: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=ISSUER)


def qr_data_uri(uri: str) -> str:
    # An image the page shows with an `<img>`, so that the secret is never parsed as markup. It
    # draws its own white ground and quiet zone, since a code scans dark on light and the page
    # around it may be dark.
    buffer = io.BytesIO()
    segno.make(uri, error="m").save(
        buffer, kind="svg", xmldecl=False, scale=4, border=4, light="#fff"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def verify_code(secret: str, code: str, *, now_ms: int, last_step: int | None) -> int | None:
    digits = "".join(code.split())
    if not _SHAPE.fullmatch(digits):
        return None
    totp = pyotp.TOTP(secret, interval=STEP_SECONDS)
    current = now_ms // 1000 // STEP_SECONDS
    matched: int | None = None
    # Every step is compared, so that the time taken does not say which one matched.
    for step in range(current - _TOLERANCE, current + _TOLERANCE + 1):
        expected = totp.at(step * STEP_SECONDS)
        if hmac.compare_digest(expected, digits) and (last_step is None or step > last_step):
            matched = step
    return matched
