import re
from collections.abc import Callable

import pytest

from panoptes.auth.grants import (
    Scope,
    UnknownScope,
    carries_token,
    new_access_token,
    new_code,
    new_owner_token,
    new_refresh_token,
    parse_scopes,
)


@pytest.mark.parametrize(
    ("make", "prefix"),
    [
        (new_owner_token, "pno_"),
        (new_access_token, "pna_"),
        (new_refresh_token, "pnr_"),
        (new_code, "pnc_"),
    ],
)
def test_each_kind_of_token_has_its_prefix_and_a_fresh_body(
    make: Callable[[], str], prefix: str
) -> None:
    token = make()
    # The body is what secrets.token_urlsafe(32) gives: 43 characters of the base64url alphabet.
    assert re.fullmatch(re.escape(prefix) + r"[A-Za-z0-9_-]{43}", token)
    assert make() != token


def test_scopes_are_their_words() -> None:
    assert [scope.value for scope in Scope] == ["read", "logs", "act", "owner"]


@pytest.mark.parametrize(
    ("text", "scopes"),
    [
        ("", {Scope.READ}),
        ("read", {Scope.READ}),
        ("logs", {Scope.READ, Scope.LOGS}),
        ("act logs", {Scope.READ, Scope.LOGS, Scope.ACT}),
        ("  read\tact  read ", {Scope.READ, Scope.ACT}),
    ],
)
def test_parse_scopes_always_holds_read(text: str, scopes: set[Scope]) -> None:
    assert parse_scopes(text) == frozenset(scopes)


@pytest.mark.parametrize("text", ["write", "read admin", "READ", "read,logs", "logs act*"])
def test_parse_scopes_refuses_a_word_it_does_not_know(text: str) -> None:
    with pytest.raises(UnknownScope):
        parse_scopes(text)


@pytest.mark.parametrize("make", [new_owner_token, new_access_token, new_refresh_token, new_code])
def test_each_kind_of_token_is_recognised_wherever_it_sits(make: Callable[[], str]) -> None:
    token = make()
    for text in (token, f"Bearer {token}", f"Token {token}", f"x{token}y", f'"{token}"'):
        assert carries_token(text), text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Bearer",
        "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl",
        "Basic dXNlcjpwYXNz",
        "pno_" + "x" * 42,
        "pnx_" + "x" * 43,
        "PNO_" + "x" * 43,
        "pno_" + "x" * 42 + "=",
    ],
)
def test_other_text_carries_no_token(text: str) -> None:
    assert not carries_token(text)
