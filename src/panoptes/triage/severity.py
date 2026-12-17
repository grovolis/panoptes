"""How much an issue matters, decided in a fixed order in which the first rung that applies wins:
the issue's pin, the owner's watches, its stream's pin, a hard rule, a silent stream or a routine's
missed run, flapping, a level below the one sent to triage, the model's verdict, and a digest when
there is none.

The order is split in two so that a pin can change without the issue being triaged again: the
base is everything below the pins, and is kept with the verdict.

A stream pin that came from a suggestion rather than the owner applies only to the stream's log
issues that are not hard rules, since what was learnt from the noise of its logs says nothing about
a container that exits, restarts in a loop or is killed for memory, which the owner would not want
hidden by a pin they never chose. A pin on trial is one Panoptes set alone: it binds what a
suggested one binds, less any issue that has got worse since it began.

A watch is unlike the other rungs in that it only ever raises: what it says wins only when it is
louder than everything below the issue's own pin. `store/triage.py` writes the same order as SQL,
which is what is kept; `tests/integration/test_watch_rung.py` holds the two to one table."""

from collections.abc import Iterable
from enum import StrEnum


class Severity(StrEnum):
    IGNORE = "ignore"
    DIGEST = "digest"
    ALERT = "alert"


def base_severity(
    *,
    model: Severity | None,
    hard_rule: bool,
    silent: bool,
    flapping: bool,
    below_triage_level: bool,
    missed: Severity | None = None,
) -> Severity:
    """`missed` is what the owner chose for a routine's missed run, which has no lines to judge
    and takes the silent stream's rung."""
    # The model cannot suppress a hard rule, which bounds what a crafted log line can achieve.
    if hard_rule:
        return Severity.ALERT
    if silent:
        return Severity.DIGEST
    if missed is not None:
        return missed
    found = Severity.DIGEST if below_triage_level or model is None else model
    # An issue that keeps coming back is reported in the digest only, never louder.
    if flapping and found is Severity.ALERT:
        return Severity.DIGEST
    return found


_RANK = {Severity.IGNORE: 0, Severity.DIGEST: 1, Severity.ALERT: 2}
# The cadences a watch says how loud with from its verdict alone, past the digest on a flapping
# issue: only the one that asked for every return.
EVERY_RETURN = "back"
# A watch that escalates, or waits for a problem to have lasted, is told in the digest until the
# sweep after a pass alerts it; the verdict alone never does.
SWEPT = ("escalate", "lasts")


def _pin(pin: str) -> Severity:
    try:
        return Severity(pin)
    except ValueError:
        raise ValueError(f"A pin must be alert, digest or ignore, not {pin!r}") from None


def watch_over(watched: Iterable[tuple[str, str]], *, flapping: bool) -> Severity | None:
    """The loudest of the watches that match an issue, each given as its loudness and cadence,
    or None when none does."""
    found: Severity | None = None
    for loud, cadence in watched:
        if loud not in ("alert", "digest"):
            raise ValueError(f"A watch must be loud as an alert or a digest, not {loud!r}")
        level = Severity(loud)
        if cadence in SWEPT or (flapping and cadence != EVERY_RETURN):
            level = min(level, Severity.DIGEST, key=_RANK.__getitem__)
        if found is None or _RANK[level] > _RANK[found]:
            found = level
    return found


def pinned(
    issue_pin: str | None,
    stream_pin: str | None,
    base: Severity,
    watch: Severity | None = None,
) -> Severity:
    if issue_pin is not None:
        return _pin(issue_pin)
    below = base if stream_pin is None else _pin(stream_pin)
    if watch is not None and _RANK[watch] > _RANK[below]:
        return watch
    return below


def stream_pin_over(
    stream_pin: str | None,
    origin: str | None,
    *,
    kind: str,
    hard_rule: bool,
    escalated: bool = False,
) -> str | None:
    """The stream's pin as it applies to an issue: a suggested one binds only log issues that are
    not hard rules, and one on trial, which Panoptes set alone, also lets go of an issue that got
    worse in this episode, so that it alerts in the pass that sees it."""
    spared = kind != "log" or hard_rule
    if origin == "suggestion" and spared:
        return None
    if origin == "trial" and (spared or escalated):
        return None
    return stream_pin


def effective_severity(
    *,
    model: Severity | None,
    hard_rule: bool,
    issue_pin: str | None,
    stream_pin: str | None,
    silent: bool,
    flapping: bool,
    below_triage_level: bool,
    watched: Iterable[tuple[str, str]] = (),
) -> Severity:
    base = base_severity(
        model=model,
        hard_rule=hard_rule,
        silent=silent,
        flapping=flapping,
        below_triage_level=below_triage_level,
    )
    return pinned(issue_pin, stream_pin, base, watch_over(watched, flapping=flapping))
