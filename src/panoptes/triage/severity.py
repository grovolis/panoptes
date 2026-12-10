"""How much an issue matters, decided in a fixed order in which the first rung that applies wins:
the issue's pin, its stream's pin, a hard rule, a silent stream or a routine's missed run,
flapping, a level below the one
sent to triage, the model's verdict, and a digest when there is none.

The order is split in two so that a pin can change without the issue being triaged again: the
base is everything below the pins, and is kept with the verdict.

A stream pin that came from a suggestion rather than the owner applies only to the stream's log
issues that are not hard rules, since what was learnt from the noise of its logs says nothing about
a container that exits, restarts in a loop or is killed for memory, which the owner would not want
hidden by a pin they never chose. A pin on trial is one Panoptes set alone: it binds what a
suggested one binds, less any issue that has got worse since it began."""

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


def pinned(issue_pin: str | None, stream_pin: str | None, base: Severity) -> Severity:
    for pin in (issue_pin, stream_pin):
        if pin is not None:
            try:
                return Severity(pin)
            except ValueError:
                raise ValueError(f"A pin must be alert, digest or ignore, not {pin!r}") from None
    return base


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
) -> Severity:
    base = base_severity(
        model=model,
        hard_rule=hard_rule,
        silent=silent,
        flapping=flapping,
        below_triage_level=below_triage_level,
    )
    return pinned(issue_pin, stream_pin, base)
