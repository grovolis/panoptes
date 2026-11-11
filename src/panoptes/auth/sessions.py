import hashlib
import secrets

SESSION_COOKIE = "panoptes_session"
CSRF_COOKIE = "panoptes_csrf"
SETUP_COOKIE = "panoptes_setup"

IDLE_MS = 72 * 3_600_000
LIFETIME_MS = 30 * 86_400_000
# Writing last_seen on every request would make every page load a database write.
TOUCH_EVERY_MS = 60_000


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    # Only the hash is stored, so a copy of the database does not hold a usable session.
    return hashlib.sha256(token.encode()).hexdigest()
