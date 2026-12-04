"""Which of the owner's ignore rules holds an event, as a pass decides it and as the logs view
tells it again for the lines it shows."""

import functools
import logging
import time
from dataclasses import dataclass, field

import regex

from panoptes.pipeline import patterns
from panoptes.store.pipeline import IgnoreRules

logger = logging.getLogger(__name__)

# Ignore patterns are user-written; reading only the start of an event bounds what one costs.
REGEX_CHARS = 4096


@dataclass
class RuleUse:
    """What the regex rules have cost so far, across the events they were tried on."""

    # Each rule may spend this long matching before it is passed over for the rest.
    budget_s: float = field(default_factory=lambda: patterns.RULE_BUDGET_S)
    # What all of them together may spend, beyond which none is tried again; None for no bound
    # but each rule's own.
    total_s: float | None = None
    all_spent: float = 0.0
    # Rules that ran out of time, or cannot be used, passed over from then on.
    passed_over: set[int] = field(default_factory=set)
    # Seconds each rule has spent matching.
    spent: dict[int, float] = field(default_factory=dict)
    # Those passed over since the caller last took them, for it to mark on the rule.
    timed_out: list[int] = field(default_factory=list)
    unusable: list[int] = field(default_factory=list)
    # Whether an event was judged without a rule that ran out of time.
    cut_short: bool = False


def ignored_by(rules: IgnoreRules, fp: str, title: str, text: str, use: RuleUse) -> int | None:
    """The rule that ignores an event of fingerprint `fp`, titled `title`, whose redacted text is
    `text`, or None."""
    if rules.whole_stream is not None:
        return rules.whole_stream
    if fp in rules.fingerprints:
        return rules.fingerprints[fp]
    if title in rules.titles:
        return rules.titles[title]
    head = text[:REGEX_CHARS]
    for rule in rules.regexes:
        if use.total_s is not None and use.all_spent > use.total_s:
            use.cut_short = True
            return None
        if rule.id in use.passed_over:
            # A pattern that cannot be used was never the owner's rule in effect.
            use.cut_short = use.cut_short or _compiled(rule.pattern) is not None
            continue
        compiled = _compiled(rule.pattern)
        if compiled is None:
            use.passed_over.add(rule.id)
            use.unusable.append(rule.id)
            continue
        started = time.perf_counter()
        try:
            found: bool | None = patterns.search(compiled, head)
        except TimeoutError:
            found = None
        # Each line is held to a limit of its own, and the rule to a budget across all of them,
        # so that a pattern just under the limit on every line cannot hold the caller either.
        took = time.perf_counter() - started
        use.all_spent += took
        spent = use.spent[rule.id] = use.spent.get(rule.id, 0.0) + took
        # Whether or not it matched: a pattern that matches slowly costs as much.
        if found is None or spent > use.budget_s:
            use.passed_over.add(rule.id)
            use.timed_out.append(rule.id)
            # Neither the pattern nor the line: both may be what the owner would rather not log.
            logger.warning(
                "Ignore rule %d took too long on log lines, so it is passed over for the rest "
                "of this read of them.",
                rule.id,
            )
        if found:
            return rule.id
    return None


@functools.lru_cache(maxsize=1024)
def _compiled(pattern: str) -> regex.Pattern[str] | None:
    try:
        return patterns.compile_user_pattern(pattern)
    except patterns.PatternProblem:
        # Cached, so this is said once and not for every event.
        logger.warning("An ignore rule's pattern cannot be used, so the rule is passed over.")
        return None
