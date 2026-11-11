"""Patterns the owner writes, for ignore rules. They are matched with the `regex` module, which
can stop a match after a time, so that one that backtracks without end costs a run 50 ms and
not the run. Panoptes's own patterns stay on `re`: they are tested against pathological input
instead."""

import regex

MAX_PATTERN_CHARS = 300
MATCH_TIMEOUT_S = 0.05
# What one rule may spend matching in a whole run, across every line and stream.
RULE_BUDGET_S = 1.0

EMPTY = "Write the pattern to ignore."
TOO_LONG = f"Keep the pattern to {MAX_PATTERN_CHARS} characters."
UNREADABLE = "This is not a pattern Panoptes can read. Check its brackets and escapes."
MATCHES_EVERYTHING = "This pattern matches every line, so it would ignore everything."


class PatternProblem(ValueError):
    """Why a pattern is refused, as one plain sentence that does not repeat it."""


def compile_user_pattern(pattern: str) -> regex.Pattern[str]:
    if not pattern:
        raise PatternProblem(EMPTY)
    if len(pattern) > MAX_PATTERN_CHARS:
        raise PatternProblem(TOO_LONG)
    try:
        # V0 reads a pattern as Python's own `re` does, which is what the owner will have tried.
        compiled = regex.compile(pattern, regex.V0)
    except regex.error, OverflowError, RecursionError, ValueError:
        raise PatternProblem(UNREADABLE) from None
    try:
        # A pattern that matches nothing at all also matches inside every line.
        everything = compiled.search("", timeout=MATCH_TIMEOUT_S) is not None
    except TimeoutError:
        raise PatternProblem(UNREADABLE) from None
    if everything:
        raise PatternProblem(MATCHES_EVERYTHING)
    return compiled


def search(compiled: regex.Pattern[str], text: str) -> bool:
    """Whether the pattern is found in the text; raises TimeoutError past MATCH_TIMEOUT_S."""
    return compiled.search(text, timeout=MATCH_TIMEOUT_S) is not None
