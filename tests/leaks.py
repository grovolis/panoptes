"""Whether any part of a secret is left in what the redactor gave back."""

_WIDTH = 4


def parts(secret: str) -> frozenset[str]:
    """Every stretch of a secret long enough to matter: no window of it may survive."""
    return frozenset(secret[i : i + _WIDTH] for i in range(max(len(secret) - _WIDTH, 0) + 1))


def survives(secret: str, out: str) -> bool:
    return any(part in out for part in parts(secret))
