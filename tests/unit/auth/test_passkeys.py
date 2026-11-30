import base64
import logging

import pytest

from fakes.authenticator import SoftAuthenticator
from panoptes.auth.passkeys import (
    CHALLENGE_MS,
    MAX_CHALLENGES,
    MAX_PER_BINDING,
    Challenges,
    NewPasskey,
    Party,
    PasskeyRefused,
    authentication_options,
    credential_id_of,
    party_of,
    registration_options,
    verify_assertion,
    verify_registration,
)
from panoptes.store.passkeys import StoredPasskey

PARTY = Party(rp_id="hub.example.test", origin="https://hub.example.test")
NOW_MS = 1_767_323_045_000


def b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


@pytest.mark.parametrize(
    ("scheme", "host", "expected"),
    [
        (
            "https",
            "Hub.Example.Test:8443",
            Party("hub.example.test", "https://hub.example.test:8443"),
        ),
        ("https", "hub.example.test", Party("hub.example.test", "https://hub.example.test")),
        ("https", "hub.example.test:443", Party("hub.example.test", "https://hub.example.test")),
        ("https", "hub.example.test.", None),
        ("https", "hub.example.test.:8443", None),
        ("http", "localhost:7266", Party("localhost", "http://localhost:7266")),
        ("http", "LOCALHOST:7266", Party("localhost", "http://localhost:7266")),
        ("http", "localhost.:7266", None),
        ("http", "localhost", Party("localhost", "http://localhost")),
        ("https", "localhost", Party("localhost", "https://localhost")),
        ("https", "192.0.2.5", None),
        ("https", "192.0.2.5:8443", None),
        ("https", "[2001:db8::1]", None),
        ("https", "[2001:db8::1]:8443", None),
        ("https", "10.1", None),
        ("http", "hub.example.test", None),
        ("http", "hub.localhost", None),
        ("https", "", None),
        ("https", ":8443", None),
        ("https", "hub.example.test:0", None),
        ("https", "hub.example.test:99999", None),
        ("https", "hub.example.test:port", None),
        ("https", "hub example.test", None),
        ("https", "hub..example.test", None),
        ("ftp", "hub.example.test", None),
    ],
)
def test_party_of(scheme: str, host: str, expected: Party | None) -> None:
    assert party_of(scheme, host) == expected


def stored_from(new: NewPasskey, *, rp_id: str = PARTY.rp_id) -> StoredPasskey:
    return StoredPasskey(
        id=7,
        name="Laptop",
        credential_id=new.credential_id,
        public_key=new.public_key,
        sign_count=new.sign_count,
        transports=new.transports,
        rp_id=rp_id,
        created_ms=NOW_MS,
        last_used_ms=None,
    )


def register(authenticator: SoftAuthenticator, party: Party = PARTY) -> StoredPasskey:
    challenge = b"r" * 32
    options = registration_options(party, user_name="owner", challenge=challenge, exclude=())
    credential = authenticator.create(options)
    return stored_from(verify_registration(party, credential, challenge), rp_id=party.rp_id)


def assert_with(
    authenticator: SoftAuthenticator, stored: StoredPasskey, party: Party = PARTY
) -> int:
    challenge = b"a" * 32
    options = authentication_options(party, challenge=challenge)
    return verify_assertion(party, authenticator.get(options), challenge, stored)


def test_registration_options_ask_for_a_discoverable_verified_credential() -> None:
    challenge = b"c" * 32
    options = registration_options(
        PARTY, user_name="owner", challenge=challenge, exclude=[b"old-one"]
    )
    assert options["challenge"] == b64url(challenge)
    assert options["rp"] == {"id": "hub.example.test", "name": "Panoptes"}
    user = options["user"]
    assert isinstance(user, dict)
    assert user["name"] == "owner"
    # The same id whoever the owner is, since the hub has one account.
    other = registration_options(PARTY, user_name="someone", challenge=challenge, exclude=())
    other_user = other["user"]
    assert isinstance(other_user, dict)
    assert other_user["id"] == user["id"]
    assert options["attestation"] == "none"
    selection = options["authenticatorSelection"]
    assert isinstance(selection, dict)
    assert selection["residentKey"] == "required"
    assert selection["userVerification"] == "required"
    params = options["pubKeyCredParams"]
    assert isinstance(params, list)
    assert [param["alg"] for param in params] == [-7, -257]
    assert options["excludeCredentials"] == [{"id": b64url(b"old-one"), "type": "public-key"}]


def test_authentication_options_require_user_verification() -> None:
    challenge = b"c" * 32
    options = authentication_options(PARTY, challenge=challenge, allow=[b"one"])
    assert options["challenge"] == b64url(challenge)
    assert options["rpId"] == "hub.example.test"
    assert options["userVerification"] == "required"
    assert options["allowCredentials"] == [{"id": b64url(b"one"), "type": "public-key"}]
    assert authentication_options(PARTY, challenge=challenge)["allowCredentials"] == []


def test_register_then_assert_round_trip() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    challenge = b"r" * 32
    options = registration_options(PARTY, user_name="owner", challenge=challenge, exclude=())
    credential = authenticator.create(options)

    new = verify_registration(PARTY, credential, challenge)

    assert new.credential_id == credential_id_of(credential)
    assert new.sign_count == 0
    assert new.transports == ("internal",)
    stored = stored_from(new)
    assert assert_with(authenticator, stored) == 0


def test_round_trip_on_localhost() -> None:
    party = party_of("http", "localhost:7266")
    assert party is not None
    authenticator = SoftAuthenticator(party.origin)
    stored = register(authenticator, party)
    assert assert_with(authenticator, stored, party) == 0


def test_registration_without_user_verification_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin, user_verified=False)
    with pytest.raises(PasskeyRefused):
        register(authenticator)


def test_registration_with_another_challenge_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    options = registration_options(PARTY, user_name="owner", challenge=b"r" * 32, exclude=())
    credential = authenticator.create(options)
    with pytest.raises(PasskeyRefused):
        verify_registration(PARTY, credential, b"x" * 32)


def test_registration_from_another_origin_is_refused() -> None:
    authenticator = SoftAuthenticator("https://other.example.test")
    with pytest.raises(PasskeyRefused):
        register(authenticator)


def test_assertion_without_user_verification_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    authenticator.user_verified = False
    with pytest.raises(PasskeyRefused):
        assert_with(authenticator, stored)


def test_assertion_from_another_origin_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    authenticator.origin = "https://other.example.test"
    with pytest.raises(PasskeyRefused):
        assert_with(authenticator, stored)


def test_assertion_with_another_challenge_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    options = authentication_options(PARTY, challenge=b"a" * 32)
    with pytest.raises(PasskeyRefused):
        verify_assertion(PARTY, authenticator.get(options), b"x" * 32, stored)


def test_assertion_at_another_hostname_is_refused() -> None:
    other = Party(rp_id="other.example.test", origin="https://other.example.test")
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    authenticator.origin = other.origin
    challenge = b"a" * 32
    credential = authenticator.get(authentication_options(PARTY, challenge=challenge))
    with pytest.raises(PasskeyRefused):
        verify_assertion(other, credential, challenge, stored)


def test_assertion_signed_for_another_relying_party_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    # The stored passkey and the party agree, but the authenticator signs for another rp_id.
    authenticator.credentials[stored.credential_id].rp_id = "other.example.test"
    challenge = b"a" * 32
    options = authentication_options(PARTY, challenge=challenge)
    credential = authenticator.get({**options, "rpId": "other.example.test"})
    with pytest.raises(PasskeyRefused):
        verify_assertion(PARTY, credential, challenge, stored)


def test_assertion_by_another_key_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    impostor = register(SoftAuthenticator(PARTY.origin))
    swapped = StoredPasskey(**{**stored.__dict__, "public_key": impostor.public_key})
    with pytest.raises(PasskeyRefused):
        assert_with(authenticator, swapped)


def test_backwards_count_is_refused(caplog: pytest.LogCaptureFixture) -> None:
    authenticator = SoftAuthenticator(PARTY.origin, counts=True)
    stored = register(authenticator)
    count = assert_with(authenticator, stored)
    assert count == 1
    stored = stored_from_count(stored, count)
    count = assert_with(authenticator, stored)
    assert count == 2
    stored = stored_from_count(stored, count)

    authenticator.rewind()
    with caplog.at_level(logging.DEBUG), pytest.raises(PasskeyRefused):
        assert_with(authenticator, stored)

    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "7" in warnings[0].getMessage()


def test_the_same_count_again_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin, counts=True)
    stored = register(authenticator)
    count = assert_with(authenticator, stored)
    with pytest.raises(PasskeyRefused):
        assert_with(authenticator, stored_from_count(stored, count + 1))


def stored_from_count(stored: StoredPasskey, count: int) -> StoredPasskey:
    return StoredPasskey(**{**stored.__dict__, "sign_count": count})


def test_zero_count_authenticator_is_accepted_repeatedly() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    for _ in range(3):
        assert assert_with(authenticator, stored) == 0


def test_credential_id_of() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    options = authentication_options(PARTY, challenge=b"a" * 32)
    assert credential_id_of(authenticator.get(options)) == stored.credential_id
    assert credential_id_of({}) is None
    assert credential_id_of({"rawId": 5}) is None
    assert credential_id_of({"rawId": ""}) is None


@pytest.mark.parametrize(
    "credential",
    [
        {},
        {"id": "abc", "rawId": "abc", "type": "public-key", "response": "nope"},
        {"id": "abc", "rawId": "abc", "type": "public-key", "response": {}},
        {
            "id": "abc",
            "rawId": "abc",
            "type": "public-key",
            "response": {"clientDataJSON": "!!", "attestationObject": "!!"},
        },
    ],
)
def test_malformed_registration_is_refused(credential: dict[str, object]) -> None:
    with pytest.raises(PasskeyRefused):
        verify_registration(PARTY, credential, b"r" * 32)


def test_malformed_assertion_is_refused() -> None:
    authenticator = SoftAuthenticator(PARTY.origin)
    stored = register(authenticator)
    options = authentication_options(PARTY, challenge=b"a" * 32)
    credential = authenticator.get(options)
    credential["response"] = {**credential["response"], "signature": "AAAA"}
    with pytest.raises(PasskeyRefused):
        verify_assertion(PARTY, credential, b"a" * 32, stored)
    with pytest.raises(PasskeyRefused):
        verify_assertion(PARTY, {"rawId": "x"}, b"a" * 32, stored)


def test_refusal_message_names_nothing_from_the_library(
    caplog: pytest.LogCaptureFixture,
) -> None:
    authenticator = SoftAuthenticator("https://other.example.test")
    challenge = b"r" * 32
    options = registration_options(PARTY, user_name="owner", challenge=challenge, exclude=())
    credential = authenticator.create(options)

    with caplog.at_level(logging.DEBUG), pytest.raises(PasskeyRefused) as caught:
        verify_registration(PARTY, credential, challenge)

    refused = caught.value
    assert str(refused) == ""
    assert refused.args == ()
    assert refused.__cause__ is None
    assert refused.__suppress_context__
    assert caplog.records == []


class Clock:
    def __init__(self) -> None:
        self.now_ms = NOW_MS

    def __call__(self) -> int:
        return self.now_ms


def test_challenge_single_use() -> None:
    challenges = Challenges(Clock())
    challenge_id, challenge = challenges.issue("sign-in", bound="192.0.2.5")
    assert len(challenge) == 32
    assert challenges.take(challenge_id, "sign-in", bound="192.0.2.5") == challenge
    assert challenges.take(challenge_id, "sign-in", bound="192.0.2.5") is None


def test_challenges_differ() -> None:
    challenges = Challenges(Clock())
    first = challenges.issue("register", bound="")
    second = challenges.issue("register", bound="")
    assert first[0] != second[0]
    assert first[1] != second[1]


def test_challenge_unknown() -> None:
    assert Challenges(Clock()).take("nothing", "sign-in", bound="") is None


def test_challenge_expires_after_five_minutes() -> None:
    assert CHALLENGE_MS == 5 * 60 * 1000
    clock = Clock()
    challenges = Challenges(clock)
    kept_id, kept = challenges.issue("confirm", bound="")
    late_id, _ = challenges.issue("confirm", bound="")
    clock.now_ms += CHALLENGE_MS - 1
    assert challenges.take(kept_id, "confirm", bound="") == kept
    clock.now_ms += 1
    assert challenges.take(late_id, "confirm", bound="") is None


def test_challenge_wrong_purpose() -> None:
    challenges = Challenges(Clock())
    challenge_id, _ = challenges.issue("register", bound="")
    assert challenges.take(challenge_id, "sign-in", bound="") is None
    # A wrong guess spends it, so that it cannot be tried again.
    assert challenges.take(challenge_id, "register", bound="") is None


def test_challenge_wrong_binding() -> None:
    challenges = Challenges(Clock())
    challenge_id, _ = challenges.issue("sign-in", bound="192.0.2.5")
    assert challenges.take(challenge_id, "sign-in", bound="192.0.2.6") is None
    assert challenges.take(challenge_id, "sign-in", bound="192.0.2.5") is None


def test_challenge_oldest_dropped_past_100() -> None:
    assert MAX_CHALLENGES == 100
    challenges = Challenges(Clock())
    issued = [
        challenges.issue("sign-in", bound=f"192.0.2.{n % 250}:{n}")
        for n in range(MAX_CHALLENGES + 1)
    ]
    assert len(challenges) == MAX_CHALLENGES
    assert challenges.take(issued[0][0], "sign-in", bound="192.0.2.0:0") is None
    assert challenges.take(issued[1][0], "sign-in", bound="192.0.2.1:1") == issued[1][1]
    last = MAX_CHALLENGES
    bound = f"192.0.2.{last % 250}:{last}"
    assert challenges.take(issued[-1][0], "sign-in", bound=bound) == issued[-1][1]


def test_one_address_asking_again_and_again_pushes_out_only_its_own() -> None:
    assert MAX_PER_BINDING == 5
    challenges = Challenges(Clock())
    owner_id, owner_challenge = challenges.issue("sign-in", bound="192.0.2.5")
    flood = [challenges.issue("sign-in", bound="198.51.100.9") for _ in range(MAX_CHALLENGES)]
    assert len(challenges) == 1 + MAX_PER_BINDING
    assert challenges.take(owner_id, "sign-in", bound="192.0.2.5") == owner_challenge
    assert challenges.take(flood[0][0], "sign-in", bound="198.51.100.9") is None
    assert challenges.take(flood[-1][0], "sign-in", bound="198.51.100.9") == flood[-1][1]


def test_sign_in_challenges_never_push_out_another_purpose() -> None:
    challenges = Challenges(Clock())
    register_id, register_challenge = challenges.issue("register", bound="")
    confirm_id, confirm_challenge = challenges.issue("confirm", bound="")
    for n in range(MAX_CHALLENGES + 1):
        challenges.issue("sign-in", bound=str(n))
    assert len(challenges) == MAX_CHALLENGES + 2
    assert challenges.take(register_id, "register", bound="") == register_challenge
    assert challenges.take(confirm_id, "confirm", bound="") == confirm_challenge


def test_expired_challenges_are_dropped_as_new_ones_come() -> None:
    clock = Clock()
    challenges = Challenges(clock)
    for _ in range(10):
        challenges.issue("sign-in", bound="")
    clock.now_ms += CHALLENGE_MS
    challenges.issue("sign-in", bound="")
    assert len(challenges) == 1
