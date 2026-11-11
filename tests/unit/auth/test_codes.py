import re

from panoptes.auth.codes import (
    code_hash,
    looks_like_totp,
    new_recovery_codes,
    new_setup_code,
    normalise_code,
)


def test_recovery_codes_shape_and_uniqueness() -> None:
    codes = new_recovery_codes()
    assert len(codes) == 10 == len(set(codes))
    assert all(
        re.fullmatch(r"[a-hjkmnp-z2-9]{4}-[a-hjkmnp-z2-9]{4}-[a-hjkmnp-z2-9]{4}", c) for c in codes
    )


def test_recovery_codes_count_can_be_chosen() -> None:
    assert len(new_recovery_codes(3)) == 3


def test_code_hash_ignores_case_spaces_and_hyphens() -> None:
    assert code_hash("ABCD-efgh-2345") == code_hash(" abcd efgh 2345 ")
    assert normalise_code(" ABCD-efgh 2345 ") == "abcdefgh2345"
    assert re.fullmatch(r"[0-9a-f]{64}", code_hash("abcd-efgh-2345"))
    assert code_hash("abcd-efgh-2345") != code_hash("abcd-efgh-2346")


def test_setup_code_shape() -> None:
    assert re.fullmatch(r"[a-hjkmnp-z2-9]{5}-[a-hjkmnp-z2-9]{5}", new_setup_code())
    assert new_setup_code() != new_setup_code()


def test_looks_like_totp() -> None:
    assert looks_like_totp("123 456")
    assert looks_like_totp("123456")
    assert not looks_like_totp("abcd-efgh-2345")
    assert not looks_like_totp("12345")
    assert not looks_like_totp("1234567")
