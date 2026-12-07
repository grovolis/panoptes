import re
import time

import pytest

from panoptes.pipeline.select import BAD_PATTERNS, is_candidate
from panoptes.pipeline.types import Level, LogEvent


def ev(text: str, level: Level | None) -> LogEvent:
    return LogEvent(1_000, text, level, text.count("\n") + 1)


BAD = [
    "out of memory",
    "oom-kill",
    "killed process",
    "panic:",
    "segmentation fault",
    "segfault",
    "connection refused",
    "no space left on device",
    "read-only file system",
    "too many open files",
    "certificate has expired",
    "certificate verify failed",
    "database is locked",
    "Traceback (most recent call last)",
]


def test_candidate_by_level_and_by_bad_pattern() -> None:
    assert is_candidate(ev("x", Level.ERROR), Level.WARNING)
    assert not is_candidate(ev("all good", Level.INFO), Level.WARNING)
    assert is_candidate(ev("dial tcp: connection refused", None), Level.WARNING)


@pytest.mark.parametrize("level", list(Level))
def test_the_level_is_a_threshold(level: Level) -> None:
    for minimum in Level:
        assert is_candidate(ev("all good", level), minimum) == (level >= minimum)


@pytest.mark.parametrize("phrase", BAD)
@pytest.mark.parametrize("level", [None, Level.DEBUG, Level.INFO, Level.CRITICAL])
def test_a_bad_pattern_makes_a_candidate_at_any_level(phrase: str, level: Level | None) -> None:
    assert is_candidate(ev(f"2026-01-02 something: {phrase} (code 3)", level), Level.CRITICAL)


@pytest.mark.parametrize("phrase", BAD)
def test_a_bad_pattern_matches_in_any_case(phrase: str) -> None:
    assert BAD_PATTERNS.search(phrase.upper())
    assert BAD_PATTERNS.search(phrase.title())
    assert BAD_PATTERNS.search(f"prefix {phrase}")
    assert BAD_PATTERNS.search(f"{phrase} suffix")


def test_a_bad_pattern_on_a_later_line_counts() -> None:
    assert is_candidate(ev("started\nworking\nno space left on device", Level.INFO), Level.ERROR)


def test_a_level_less_event_without_a_bad_pattern_is_not_a_candidate() -> None:
    assert not is_candidate(ev("hello", None), Level.DEBUG)
    assert not is_candidate(ev("hello", None), Level.CRITICAL)


def test_a_level_less_event_is_below_every_minimum() -> None:
    for minimum in Level:
        assert not is_candidate(ev("hello", None), minimum)


@pytest.mark.parametrize(
    "text",
    [
        "all good",
        "connection established",
        "memory is fine",
        "kill process requested",
        "panic",
        "no space",
        "file system mounted read-write",
        "certificate renewed",
    ],
)
def test_ordinary_text_is_not_a_bad_pattern(text: str) -> None:
    assert BAD_PATTERNS.search(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "java.lang.OutOfMemoryError: Java heap space",
        "out\u00a0of\u00a0memory",
        "no\u00a0space left on device",
        "Oom-kill:constraint=CONSTRAINT_NONE",
        "x\npanic: boom",
        "[panic: boom]",
    ],
)
def test_more_ways_to_say_a_bad_thing(text: str) -> None:
    assert BAD_PATTERNS.search(text)


@pytest.mark.parametrize(
    "text",
    [
        "rpanic: boom",
        "gopanic: boom",
        "nosegfault",
        "xoom-kill",
        "0 processes killed process-wide",
        "unkilled process x",
    ],
)
def test_a_bad_phrase_is_a_whole_word_at_its_start(text: str) -> None:
    assert BAD_PATTERNS.search(text) is None


@pytest.mark.parametrize(
    "text",
    [
        # Unicode case folding would match these: a dotless i is an `I`, a long s is an `s`.
        "cert\u0131ficate has expired",
        "CERT\u0130FICATE HAS EXPIRED",
        "\u017fegfault",
        "\u017fegmentation fault",
        "no space left on dev\u0131ce",
    ],
)
def test_case_is_folded_for_ascii_only(text: str) -> None:
    assert BAD_PATTERNS.search(text) is None


def test_the_pattern_is_case_insensitive_and_ascii() -> None:
    assert BAD_PATTERNS.flags & re.IGNORECASE
    assert BAD_PATTERNS.flags & re.ASCII


@pytest.mark.alone
@pytest.mark.parametrize("unit", ["a", "out of ", "oom-", " ", "x\n", "Traceback "])
def test_a_large_event_is_scanned_quickly(unit: str) -> None:
    text = unit * (2_000_000 // len(unit))
    started = time.perf_counter()
    is_candidate(ev(text, None), Level.WARNING)
    assert time.perf_counter() - started < 0.5
