import re

from panoptes.auth import sessions
from panoptes.auth.sessions import new_token, token_hash


def test_token_and_hash() -> None:
    token = new_token()
    assert len(token) >= 43
    assert re.fullmatch(r"[0-9a-f]{64}", token_hash(token))
    assert token_hash(token) != token
    assert token_hash(token) == token_hash(token)
    assert new_token() != token


def test_the_cookie_names_and_times() -> None:
    assert sessions.SESSION_COOKIE == "panoptes_session"
    assert sessions.CSRF_COOKIE == "panoptes_csrf"
    assert sessions.SETUP_COOKIE == "panoptes_setup"
    assert sessions.IDLE_MS == 72 * 3_600_000
    assert sessions.LIFETIME_MS == 30 * 86_400_000
    assert sessions.TOUCH_EVERY_MS == 60_000
