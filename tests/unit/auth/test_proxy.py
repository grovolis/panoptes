import pytest

from panoptes.auth.proxy import RESERVED, SECRET_HEADER, ProxySettings, proxy_secret, proxy_settings
from panoptes.config import Settings, load_settings

SECRET = "q" * 40
HEADER = "Remote-User"
TRUSTED = "172.18.0.2"
FIX = "PANOPTES_PROXY_USER_HEADER, PANOPTES_PROXY_SECRET and PANOPTES_TRUSTED_PROXIES"


def settings_with(**given: str) -> Settings:
    names = {
        "header": "PANOPTES_PROXY_USER_HEADER",
        "secret": "PANOPTES_PROXY_SECRET",
        "trusted": "PANOPTES_TRUSTED_PROXIES",
    }
    return load_settings({names[key]: value for key, value in given.items()})


def test_all_three_valid_turn_it_on() -> None:
    found, problem = proxy_settings(settings_with(header=HEADER, secret=SECRET, trusted=TRUSTED))
    assert problem is None
    assert found == ProxySettings(header=HEADER, secret=SECRET.encode(), trusted=TRUSTED)


def test_none_set_is_off_without_a_sentence() -> None:
    assert proxy_settings(load_settings({})) == (None, None)


def test_trusted_proxies_alone_are_not_half_a_set_up() -> None:
    # Forwarded headers use them on their own.
    assert proxy_settings(settings_with(trusted=TRUSTED)) == (None, None)


@pytest.mark.parametrize(
    ("given", "named"),
    [
        ({"header": HEADER}, ["PANOPTES_PROXY_SECRET", "PANOPTES_TRUSTED_PROXIES"]),
        ({"secret": SECRET}, ["PANOPTES_PROXY_USER_HEADER", "PANOPTES_TRUSTED_PROXIES"]),
        ({"header": HEADER, "secret": SECRET}, ["PANOPTES_TRUSTED_PROXIES"]),
        ({"header": HEADER, "trusted": TRUSTED}, ["PANOPTES_PROXY_SECRET"]),
    ],
)
def test_some_but_not_all_names_what_is_missing(given: dict[str, str], named: list[str]) -> None:
    found, problem = proxy_settings(settings_with(**given))
    assert found is None
    assert problem is not None
    assert problem.startswith("Sign-in through a proxy is half set up: ")
    assert all(name in problem for name in named)
    assert SECRET not in problem and TRUSTED not in problem


def test_a_secret_with_trusted_proxies_and_no_header_gates_the_forwarded_headers() -> None:
    # Header sign-in is off, and that is all it is: the secret is there to gate X-Forwarded-*.
    given = settings_with(secret=SECRET, trusted=TRUSTED)
    assert proxy_settings(given) == (None, None)
    assert proxy_secret(given) == SECRET.encode()


@pytest.mark.parametrize("secret", ["q" * 31, "é" * 40, "q" * 39 + "\u2603"])
def test_an_invalid_secret_with_trusted_proxies_and_no_header_is_named(secret: str) -> None:
    # Set alone it gates nothing, so the owner who meant it to must be told.
    given = settings_with(secret=secret, trusted=TRUSTED)
    found, problem = proxy_settings(given)
    assert found is None
    assert problem is not None and problem.startswith("Sign-in through a proxy is half set up: ")
    assert "PANOPTES_PROXY_SECRET" in problem and secret not in problem
    assert proxy_secret(given) is None


@pytest.mark.parametrize(
    ("given", "named"),
    [
        ({"secret": "q" * 31}, "PANOPTES_PROXY_SECRET"),
        ({"header": "Remote User"}, "PANOPTES_PROXY_USER_HEADER"),
        ({"header": "Remote_User"}, "PANOPTES_PROXY_USER_HEADER"),
        ({"header": "R" * 65}, "PANOPTES_PROXY_USER_HEADER"),
        ({"header": "Cookie"}, "PANOPTES_PROXY_USER_HEADER"),
        ({"header": "X-Forwarded-For"}, "PANOPTES_PROXY_USER_HEADER"),
        ({"header": "x-PANOPTES-proxy-Secret"}, "PANOPTES_PROXY_USER_HEADER"),
        ({"header": "X-Forwarded-User"}, "PANOPTES_PROXY_USER_HEADER"),
        ({"header": "x-forwarded-Anything"}, "PANOPTES_PROXY_USER_HEADER"),
        ({"secret": "é" * 40}, "PANOPTES_PROXY_SECRET"),
        ({"secret": "q" * 39 + "\u2603"}, "PANOPTES_PROXY_SECRET"),
    ],
)
def test_an_invalid_value_is_refused_by_name_and_never_repeated(
    given: dict[str, str], named: str
) -> None:
    values = {"header": HEADER, "secret": SECRET, "trusted": TRUSTED} | given
    found, problem = proxy_settings(settings_with(**values))
    assert found is None
    assert problem is not None and named in problem
    for value in given.values():
        assert value not in problem


def test_the_hub_still_starts_with_them_wrong() -> None:
    # A typing mistake turns the sign-in off and is said in the log; it never stops the hub.
    settings_with(header="Cookie", secret="short")  # noqa: S106


def test_the_reserved_names_are_the_ones_the_hub_uses_itself() -> None:
    assert SECRET_HEADER == "x-panoptes-proxy-secret"  # noqa: S105
    assert {
        "host",
        "cookie",
        "origin",
        "x-forwarded-for",
        "x-forwarded-proto",
        "x-forwarded-host",
        "x-csrf-token",
        SECRET_HEADER,
        "authorization",
        "content-type",
        "content-length",
    } == RESERVED


def test_a_valid_name_is_kept_as_typed() -> None:
    found, _ = proxy_settings(
        settings_with(header="X-Authentik-Username", secret=SECRET, trusted=TRUSTED)
    )
    assert found is not None and found.header == "X-Authentik-Username"


def test_the_secret_is_not_in_the_repr() -> None:
    found, _ = proxy_settings(settings_with(header=HEADER, secret=SECRET, trusted=TRUSTED))
    assert SECRET not in repr(found) and SECRET.encode() not in repr(found).encode()
    assert "secret" not in repr(found)


@pytest.mark.parametrize(
    "given",
    [
        {"secret": SECRET},
        {"secret": SECRET, "trusted": TRUSTED},
        {"secret": SECRET, "header": HEADER},
    ],
)
def test_a_valid_secret_is_given_whatever_else_is_set(given: dict[str, str]) -> None:
    assert proxy_secret(settings_with(**given)) == SECRET.encode()


@pytest.mark.parametrize("secret", ["q" * 31, "q" * 39 + "\u00e9"])
def test_a_secret_that_is_not_valid_on_its_own_is_not_given(secret: str) -> None:
    assert proxy_secret(settings_with(secret=secret, header=HEADER, trusted=TRUSTED)) is None


def test_no_secret_is_none() -> None:
    assert proxy_secret(load_settings({})) is None
