import hashlib
import re
import secrets

# No i, l, o, 0 or 1, which are easily misread when a code is copied by hand.
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
_TOTP_SHAPE = re.compile(r"[0-9]{6}")


def _group(length: int) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def new_recovery_codes(count: int = 10) -> list[str]:
    codes: dict[str, None] = {}
    while len(codes) < count:
        codes[f"{_group(4)}-{_group(4)}-{_group(4)}"] = None
    return list(codes)


def new_setup_code() -> str:
    return f"{_group(5)}-{_group(5)}"


def normalise_code(code: str) -> str:
    return "".join(code.split()).replace("-", "").lower()


def code_hash(code: str) -> str:
    # Fast and unsalted on purpose: the codes carry about 59 bits from a CSPRNG, and a lookup by
    # hash lets a code be spent with one conditional update.
    return hashlib.sha256(normalise_code(code).encode()).hexdigest()


def looks_like_totp(code: str) -> bool:
    return _TOTP_SHAPE.fullmatch("".join(code.split())) is not None
