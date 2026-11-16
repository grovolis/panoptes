import logging
from typing import Any

import apprise
import pytest
from pydantic import TypeAdapter, ValidationError

from panoptes.notify.addresses import (
    ADDRESS,
    MAX_URL,
    EmailForm,
    PushoverForm,
    check_url,
    email_url,
    pushover_url,
)

PASSWORD = "not-a-real-password"  # noqa: S105  (made up for the tests)
AWKWARD = "p@ss/w:rd?"


def parsed(url: str) -> Any:
    """What Apprise reads from the address, or None."""
    return apprise.Apprise.instantiate(url)


def email(**changes: object) -> EmailForm:
    values: dict[str, object] = {
        "host": "smtp.example.org",
        "port": 587,
        "security": "starttls",
        "username": "owner",
        "password": PASSWORD,
        "sender": "hub@example.org",
        "recipient": "owner@example.org",
    } | changes
    return TypeAdapter(EmailForm).validate_python(values)


def test_email_url_without_a_sender_name_has_the_bare_address() -> None:
    found = parsed(email_url(email()))
    assert found is not None
    assert tuple(found.from_addr) == (False, "hub@example.org")


ACCEPTED_NAMES = [
    "Panoptes",
    "Panoptes (home)",
    "Ünïcödé Hub",
    "Smith, Panoptes",
    "Hub-1_a.b & c! 24/7",
    "x" * 60,
]
REFUSED_NAMES = [
    "Evil %3Cceo@bank.com%3E",
    "A%0D%0ABcc%3A x@evil.org",
    "=?utf-8?b?SGk=?=",
    "x@example.org",
    "C++",
    "a:b",
    " Panoptes",
    "Panoptes ",
    "Pano  ptes",
    "x" * 61,
    "100%",
    "a=b",
    "what?",
    "a;b",
    "a#b",
    "it's",
    'say "hi"',
    "a<b",
    "a>b",
    "a\\b",
    "a\tb",
    "a\nb",
    "a\rb",
    "a\x00b",
    "password=hunter2hunter2",
]


@pytest.mark.parametrize("name", ACCEPTED_NAMES)
def test_email_url_puts_the_sender_name_before_the_address(name: str) -> None:
    found = parsed(email_url(email(sender_name=name)))
    assert found is not None
    # What Apprise reads back is the name and the address the form was given, and nothing else.
    assert tuple(found.from_addr) == (name, "hub@example.org")
    assert found.targets == [(False, "owner@example.org")]


@pytest.mark.parametrize("name", REFUSED_NAMES)
def test_a_sender_name_outside_the_allowed_characters_is_refused(name: str) -> None:
    with pytest.raises(ValidationError) as caught:
        email(sender_name=name)
    assert [(error["loc"], error["type"]) for error in caught.value.errors()] == [
        (("sender_name",), "sender_name")
    ]


def test_every_allowed_character_reads_back_as_typed() -> None:
    # Apprise unquotes and trims what it is given, so each allowed character is tried in the
    # middle and at both ends of a name.
    allowed = [ch for ch in "aZ09é日٣ .,-_()&!/" if ch != " "] + ["ß", "Ω"]
    for ch in allowed:
        for name in (f"a{ch}b", f"{ch}b", f"a{ch}", f"a {ch} b"):
            found = parsed(email_url(email(sender_name=name)))
            assert found is not None
            assert tuple(found.from_addr) == (name, "hub@example.org"), name


def test_an_empty_sender_name_is_the_bare_address() -> None:
    assert email(sender_name="").sender_name == ""


def test_email_url_quotes_every_part() -> None:
    url = email_url(
        EmailForm(
            "smtp.example.org",
            587,
            "starttls",
            "owner",
            AWKWARD,
            "hub@example.org",
            "owner@example.org",
        )
    )
    assert AWKWARD not in url
    found = parsed(url)
    assert found is not None
    assert found.password == AWKWARD
    assert found.user == "owner"
    assert found.smtp_host == "smtp.example.org"
    assert found.port == 587
    assert found.secure_mode == "starttls"
    assert found.from_addr[1] == "hub@example.org"
    assert [target[1] for target in found.targets] == ["owner@example.org"]


@pytest.mark.parametrize(
    ("security", "scheme", "mode"),
    [
        ("starttls", "mailtos", "starttls"),
        ("ssl", "mailtos", "ssl"),
        ("none", "mailto", "insecure"),
    ],
)
def test_email_url_security(security: str, scheme: str, mode: str) -> None:
    url = email_url(email(security=security))
    assert url.startswith(f"{scheme}://")
    found = parsed(url)
    assert found is not None and found.secure_mode == mode


def test_email_url_keeps_the_host_typed() -> None:
    # Apprise would otherwise swap a well-known provider's domain for its own server and user.
    found = parsed(email_url(email(host="gmail.com", port=2525)))
    assert found is not None
    assert (found.smtp_host, found.port, found.user) == ("gmail.com", 2525, "owner")


def test_email_url_without_a_login() -> None:
    found = parsed(email_url(email(username="", password="")))
    assert found is not None and found.user is None and found.password is None


@pytest.mark.parametrize("host", ["192.0.2.5", "2001:db8::1"])
def test_email_url_with_an_address_for_a_host(host: str) -> None:
    found = parsed(email_url(email(host=host)))
    # Unbracketed, as the SMTP client takes an IPv6 address.
    assert found is not None and found.smtp_host == host


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("host", ""),
        ("host", "smtp example.org"),
        ("host", "smtp.example.org/x"),
        ("host", "-bad.example.org"),
        ("port", 0),
        ("port", 65_536),
        ("port", "587"),
        ("port", True),
        ("security", "tls"),
        ("username", "x" * 201),
        ("username", "own\ner"),
        ("password", "x" * 501),
        ("password", "pass\x00word"),
        ("sender", "hub"),
        ("sender", "hub@"),
        ("sender_name", 7),
        ("recipient", "owner@exa mple.org"),
        ("recipient", "a@b@example.org"),
    ],
)
def test_email_form_refuses(field: str, value: object) -> None:
    with pytest.raises(ValidationError) as caught:
        email(**{field: value})
    assert [error["loc"][0] for error in caught.value.errors()] == [field]


def test_email_form_refuses_a_password_without_a_user_name() -> None:
    # Apprise would drop the password without a user name, and the owner would never know.
    with pytest.raises(ValidationError) as caught:
        email(username="")
    assert [(error["loc"][0], error["type"]) for error in caught.value.errors()] == [
        ("password", "password_without_username")
    ]


def test_email_form_refuses_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        email(extra="x")


def test_pushover_url() -> None:
    url = pushover_url(PushoverForm("test-user-not-real", "test-token-not-real", None, 0))
    assert url.startswith("pover://")
    found = parsed(url)
    assert found is not None
    assert found.user_key == "test-user-not-real"
    assert found.token == "test-token-not-real"  # noqa: S105  (made up for the tests)
    assert found.priority == 0


def test_pushover_url_with_a_device_and_priority() -> None:
    url = pushover_url(PushoverForm("test-user-not-real", "test-token-not-real", "phone", -2))
    found = parsed(url)
    assert found is not None and found.priority == -2 and found.devices == ["phone"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("user_key", ""),
        ("user_key", "has space"),
        ("app_token", "x" * 101),
        ("device", ""),
        ("device", "a/b"),
        ("priority", 3),
        ("priority", -3),
        ("priority", False),
    ],
)
def test_pushover_form_refuses(field: str, value: object) -> None:
    values: dict[str, object] = {
        "user_key": "test-user-not-real",
        "app_token": "test-token-not-real",
        "device": None,
        "priority": 0,
    } | {field: value}
    with pytest.raises(ValidationError) as caught:
        TypeAdapter(PushoverForm).validate_python(values)
    assert [error["loc"][0] for error in caught.value.errors()] == [field]


def test_check_url_takes_what_apprise_can_use() -> None:
    assert check_url(f"json://owner:{PASSWORD}@example.org") is None
    assert check_url(email_url(email())) is None


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "nope",
        "json://\x00x",
        "x" * 2001,
        f"json://owner:{PASSWORD}@",
        "json://example.org/\npath",
        "json://example.org/ path",
    ],
)
def test_check_url_refuses(bad: str) -> None:
    assert check_url(bad) == ADDRESS


def test_check_url_refuses_a_url_too_long_even_when_apprise_reads_it() -> None:
    url = "json://example.org/" + "a" * MAX_URL
    assert check_url(url) == ADDRESS


def test_check_url_logs_nothing_of_the_address(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    check_url(f"nope://owner:{PASSWORD}@example.org")
    check_url(f"json://owner:{PASSWORD}@example.org")
    assert PASSWORD not in caplog.text
    assert "example.org" not in caplog.text
