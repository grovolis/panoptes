import time

import pytest

from panoptes.triage.privacy import Placeholders, UnpreparedValue, find_private


def kinds(text: str) -> list[str]:
    return [kind for kind, *_ in find_private(text)]


def values(text: str) -> list[tuple[str, str]]:
    return [(kind, value) for kind, value, *_ in find_private(text)]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("from 192.0.2.10", ["ip"]),
        ("from 192.0.2.10.", ["ip"]),
        ("peer 192.0.2.10:8080 closed", ["ip"]),
        ("net 192.0.2.0/24", ["ip"]),
        ("2001:db8::1", ["ip"]),
        ("peer [2001:db8::1]:8080", ["ip"]),
        ("fe80::1: refused", ["ip"]),
        ("::1 refused", ["ip"]),
        ("2001:db8:0:0:0:0:0:1 up", ["ip"]),
        ("mapped ::ffff:192.0.2.1", ["ip"]),
        ("aa:bb:cc:dd:ee:ff", ["mac"]),
        ("AA-BB-CC-DD-EE-FF", ["mac"]),
        ("ops@example.org", ["email"]),
        ("mail Ops.Team+x@mail.example.org now", ["email"]),
        ("https://nas.example.lan:8443/x", ["host"]),
        ("http://localhost:8080/health", ["host"]),
        ("http://db/", ["host"]),
        ("http://user:[redacted]@queue/path", ["host"]),
        ("db.internal", ["host"]),
        ("printer.local", ["host"]),
        ("1.0.168.192.in-addr.arpa", ["host"]),
        ("see www.example.org.", ["host"]),
        ("*.example.org", ["host"]),
        ("registry.example.org/team/app:1.0", ["host"]),
        ("a 192.0.2.1 b nas.example.org c ops@example.org", ["ip", "host", "email"]),
    ],
)
def test_finds(text: str, found: list[str]) -> None:
    assert kinds(text) == found


@pytest.mark.parametrize(
    "text",
    [
        "config.yaml",
        "app.py",
        "server.log",
        "data.json",
        "docker-compose.yml",
        "notes.md",
        "self.name",
        "v1.2.3",
        "1.2.3.4.5",
        "256.1.1.1",
        "sda1",
        "image example/app:1.0",
        "12:30:45",
        "[12:30:45.123]",
        "00:11:22:33:44:55:66:77",
        "std::string and Foo::bar",
        "::",
        "package@1.2.3",
        "app@sha256:0123",
        "user@localhost",
        "ssh root@db",
        "<ip> refused",
        "from <ip>:<n> to <email>",
        "[redacted] and <mac> and <hex>",
        "a.b",
        "file:///etc/hosts",
        "e.g. i.e. etc.",
    ],
)
def test_leaves_alone(text: str) -> None:
    assert find_private(text) == []


def test_ipv4_inside_a_hostname_is_part_of_the_hostname() -> None:
    assert values("192.0.2.10.nip.example.org") == [("host", "192.0.2.10.nip.example.org")]


def test_url_host_wins_over_the_address_inside_it() -> None:
    assert values("http://192.0.2.10.example.org/x") == [("host", "192.0.2.10.example.org")]


def test_email_wins_over_its_domain() -> None:
    assert values("ops@nas.example.org") == [("email", "ops@nas.example.org")]


def test_a_url_with_an_address_is_an_address() -> None:
    assert values("http://192.0.2.10:8080/x") == [("ip", "192.0.2.10")]
    assert values("http://[2001:db8::1]:8080/x") == [("ip", "2001:db8::1")]


def test_values_are_normalised() -> None:
    assert values("Nas.Example.ORG") == [("host", "nas.example.org")]
    assert values("Ops@Example.org") == [("email", "ops@example.org")]
    assert values("AA-BB-CC-DD-EE-FF") == [("mac", "aa:bb:cc:dd:ee:ff")]
    assert values("2001:DB8:0:0::1") == [("ip", "2001:db8::1")]
    assert values("2001:db8::1%eth0") == [("ip", "2001:db8::1")]


def test_positions_cut_the_text_at_the_match() -> None:
    text = "to nas.example.org, then 192.0.2.7."
    (_, _, start, end), (_, _, start2, end2) = find_private(text)
    assert text[start:end] == "nas.example.org"
    assert text[start2:end2] == "192.0.2.7"


@pytest.mark.parametrize(
    "text",
    [
        "a.b." * 20_000,
        "a1" * 30_000 + ".",
        "x" * 30_000 + "@" + "a." * 10_000,
        "a-" * 30_000 + ".org",
        "://" * 20_000,
        "1:" * 30_000,
        "-" * 50_000 + ".com",
        "http://a" + ".a" * 20_000,
    ],
)
def test_a_long_line_is_found_in_linear_time(text: str) -> None:
    start = time.monotonic()
    find_private(text)
    assert time.monotonic() - start < 0.5


def test_a_name_before_an_at_sign_is_not_a_host() -> None:
    assert find_private("http://ops@[redacted]") == []


def numbered() -> Placeholders:
    return Placeholders(
        {
            ("ip", "192.0.2.10"): 1,
            ("ip", "192.0.2.11"): 10,
            ("host", "nas.example.org"): 1,
            ("host", "db.internal"): 10,
            ("email", "ops@example.org"): 3,
            ("mac", "aa:bb:cc:dd:ee:ff"): 2,
        }
    )


def test_hide_replaces_each_value_with_its_stable_token() -> None:
    hidden = numbered().hide(
        "192.0.2.10 -> nas.example.org (ops@example.org, aa-bb-cc-dd-ee-ff) via 192.0.2.10:80"
    )
    assert hidden == "ip-1 -> host-1 (email-3, mac-2) via ip-1:80"


def test_hide_leaves_text_without_private_values_and_the_masks_alone() -> None:
    placeholders = numbered()
    text = "Connection to <ip> refused, [redacted] at <n> ms in config.yaml"
    assert placeholders.hide(text) == text
    assert placeholders.used == {}


def test_hide_refuses_a_value_that_was_not_prepared() -> None:
    with pytest.raises(UnpreparedValue) as raised:
        numbered().hide("from 192.0.2.99")
    assert "192.0.2.99" not in str(raised.value)


def test_used_lists_only_what_was_handed_out() -> None:
    placeholders = numbered()
    placeholders.hide("192.0.2.11 and db.internal")
    assert placeholders.used == {
        "ip-10": ("ip", "192.0.2.11"),
        "host-10": ("host", "db.internal"),
    }
    copy = dict(placeholders.used)
    copy["ip-1"] = ("ip", "x")
    assert "ip-1" not in placeholders.used


def test_reveal_maps_back_only_tokens_handed_out_and_whole_tokens() -> None:
    placeholders = numbered()
    placeholders.hide("nas.example.org and 192.0.2.11 and 192.0.2.10")
    assert (
        placeholders.reveal("host-1 is down; host-10 too, ip-10 and ip-1.")
        == "nas.example.org is down; host-10 too, 192.0.2.11 and 192.0.2.10."
    )
    assert placeholders.reveal("xhost-1 my-host-1 host-1x host-12 Host-1") == (
        "xhost-1 my-host-1 host-1x host-12 nas.example.org"
    )


def test_reveal_does_not_read_what_it_wrote() -> None:
    placeholders = Placeholders({("host", "ip-2.example.org"): 1, ("ip", "192.0.2.1"): 2})
    placeholders.hide("ip-2.example.org 192.0.2.1")
    assert placeholders.reveal("host-1 ip-2") == "ip-2.example.org 192.0.2.1"
