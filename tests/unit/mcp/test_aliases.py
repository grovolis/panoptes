import hashlib
import hmac
import re

from panoptes.crypto import SecretBox
from panoptes.mcp.aliases import LABEL, Aliases, Names

K = bytes(range(32))
OTHER = bytes(range(1, 33))


def test_an_alias_is_the_kind_and_eight_hex_of_a_keyed_hash() -> None:
    box = SecretBox(K)
    expected = hmac.new(box.derive(LABEL), b"7:0:host:nas.example.org", hashlib.sha256).hexdigest()
    assert Aliases(box, 7, 0).alias("host", "nas.example.org") == f"host-{expected[:8]}"
    assert re.fullmatch(r"ip-[0-9a-f]{8}", Aliases(box, 7, 0).alias("ip", "192.0.2.10"))


def test_an_alias_is_stable_for_a_grant_and_differs_across_grants_kinds_and_keys() -> None:
    one = Aliases(SecretBox(K), 1, 0)
    assert one.alias("host", "nas") == Aliases(SecretBox(K), 1, 0).alias("host", "nas")
    assert one.alias("host", "nas") != Aliases(SecretBox(K), 2, 0).alias("host", "nas")
    assert one.alias("host", "nas") != one.alias("email", "nas")
    assert one.alias("host", "nas") != Aliases(SecretBox(OTHER), 1, 0).alias("host", "nas")


def test_hide_replaces_addresses_and_hostnames() -> None:
    aliases = Aliases(SecretBox(K), 1, 0)
    text = "nas.example.org at 192.0.2.10 mailed owner@example.org from 02:42:ac:11:00:02"
    hidden = aliases.hide(text, ())
    for value in ("nas.example.org", "192.0.2.10", "owner@example.org", "02:42:ac:11:00:02"):
        assert value not in hidden
    assert aliases.alias("host", "nas.example.org") in hidden
    assert aliases.alias("ip", "192.0.2.10") in hidden
    assert aliases.alias("email", "owner@example.org") in hidden
    assert aliases.alias("mac", "02:42:ac:11:00:02") in hidden


def test_hide_masks_a_known_single_word_name_in_any_case_and_inside_words() -> None:
    aliases = Aliases(SecretBox(K), 1, 0)
    alias = aliases.alias("host", "atlas")
    hidden = aliases.hide("Atlas restarted; atlas-web and myatlas2 too", ["atlas"])
    assert "atlas" not in hidden.lower()
    assert hidden == f"{alias} restarted; {alias}-web and my{alias}2 too"


def test_a_name_inside_a_hostname_goes_with_the_hostname() -> None:
    aliases = Aliases(SecretBox(K), 1, 0)
    hidden = aliases.hide("atlas.lan is down", ["atlas"])
    assert hidden == f"{aliases.alias('host', 'atlas.lan')} is down"


def test_a_name_and_the_host_of_a_url_with_that_name_share_an_alias() -> None:
    aliases = Aliases(SecretBox(K), 1, 0)
    hidden = aliases.hide("http://atlas/x and atlas", ["atlas"])
    alias = aliases.alias("host", "atlas")
    assert hidden == f"http://{alias}/x and {alias}"


def test_text_shaped_like_an_alias_hides_nothing_less() -> None:
    aliases = Aliases(SecretBox(K), 1, 0)
    hidden = aliases.hide("host-deadbeef.example.org and nashost-12345678", ["nashost"])
    assert "example.org" not in hidden
    assert "nashost" not in hidden
    assert hidden.startswith(aliases.alias("host", "host-deadbeef.example.org"))


def test_an_empty_name_hides_nothing() -> None:
    assert Aliases(SecretBox(K), 1, 0).hide("plain words", ["", "absent"]) == "plain words"


def test_a_grant_made_at_another_time_has_other_aliases() -> None:
    # A grant id can be given again after a restore; its aliases must not be the old grant's.
    assert Aliases(SecretBox(K), 1, 0).alias("host", "nas") != Aliases(SecretBox(K), 1, 1).alias(
        "host", "nas"
    )


def test_hiding_again_leaves_this_grant_s_aliases_as_they_are() -> None:
    # A stream called `host`, `ip` or `mac` must not take an alias apart when text is hidden twice.
    aliases = Aliases(SecretBox(K), 1, 0)
    for streams in (["host"], ["ip"], ["email", "mac"]):
        names = Names(["nas", "db"], streams)
        for n in range(50):
            text = f"nas to 192.0.2.{n + 1} via node{n}.example.test by owner{n}@example.test"
            once = aliases.hide(text, names)
            assert aliases.hide(once, names) == once


def test_a_known_name_shaped_like_an_alias_is_still_hidden() -> None:
    aliases = Aliases(SecretBox(K), 1, 0)
    hidden = aliases.hide("started host-deadbeef", ["host-deadbeef"])
    assert "deadbeef" not in hidden


def test_a_look_alike_holding_a_known_name_is_hidden() -> None:
    # Shaped like an alias, but never given by this grant: a name inside it is hidden as in any
    # text, however a log or an attacker shapes it.
    aliases = Aliases(SecretBox(K), 1, 0)
    hidden = aliases.hide("lost host-0000beef and ip-beef0000", ["beef"])
    assert "beef" not in hidden


def test_alias_shaped_text_this_instance_never_gave_is_ordinary_text() -> None:
    given = Aliases(SecretBox(K), 1, 0)
    alias = given.hide("seen on nas", ["nas"]).split()[-1]
    # Another instance, as another grant or call would have, never gave it.
    other = Aliases(SecretBox(K), 1, 0)
    assert other.hide(f"seen on {alias}", ["host"]) != f"seen on {alias}"
    assert given.hide(f"seen on {alias}", ["host"]) == f"seen on {alias}"
