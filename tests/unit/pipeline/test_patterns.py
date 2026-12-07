import time

import pytest

from panoptes.pipeline.patterns import (
    MATCH_TIMEOUT_S,
    MAX_PATTERN_CHARS,
    PatternProblem,
    compile_user_pattern,
    search,
)


@pytest.mark.alone
def test_catastrophic_pattern_times_out_quickly() -> None:
    compiled = compile_user_pattern("(a+)+$")
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        search(compiled, "a" * 40_000 + "!")
    assert time.monotonic() - started < 0.5
    assert MATCH_TIMEOUT_S == 0.05


def test_an_ordinary_pattern_matches_and_misses() -> None:
    compiled = compile_user_pattern(r"(?i)deprecated api v\d")
    assert search(compiled, "WARNING call to Deprecated API v2")
    assert not search(compiled, "ERROR job 4 failed")


@pytest.mark.parametrize(
    ("pattern", "sentence"),
    [
        ("", "Write the pattern to ignore."),
        ("x" * (MAX_PATTERN_CHARS + 1), "Keep the pattern to 300 characters."),
        ("(unclosed", "This is not a pattern Panoptes can read. Check its brackets and escapes."),
        ("[z-a]", "This is not a pattern Panoptes can read. Check its brackets and escapes."),
        ("a*", "This pattern matches every line, so it would ignore everything."),
        ("|", "This pattern matches every line, so it would ignore everything."),
    ],
)
def test_pattern_too_long_or_invalid_is_refused_plainly(pattern: str, sentence: str) -> None:
    with pytest.raises(PatternProblem) as raised:
        compile_user_pattern(pattern)
    assert str(raised.value) == sentence
    # The sentence never repeats the pattern.
    assert pattern == "" or pattern not in str(raised.value)


def test_a_pattern_at_the_limit_is_accepted() -> None:
    compiled = compile_user_pattern("x" * MAX_PATTERN_CHARS)
    assert search(compiled, "x" * MAX_PATTERN_CHARS)
