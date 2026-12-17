from typing import Any

import pytest

from panoptes.triage.severity import (
    Severity,
    base_severity,
    effective_severity,
    pinned,
    stream_pin_over,
)
from watch_cases import WATCH_CASES

ALERT, DIGEST, IGNORE = Severity.ALERT, Severity.DIGEST, Severity.IGNORE

PLAIN: dict[str, Any] = {
    "model": None,
    "hard_rule": False,
    "issue_pin": None,
    "stream_pin": None,
    "silent": False,
    "flapping": False,
    "below_triage_level": False,
}


def severity(**changes: Any) -> Severity:
    return effective_severity(**(PLAIN | changes))


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        # Each rung beats every rung below it.
        ({"issue_pin": "digest", "stream_pin": "alert", "hard_rule": True}, DIGEST),
        ({"stream_pin": "ignore", "hard_rule": True, "model": ALERT}, IGNORE),
        ({"hard_rule": True, "silent": True, "flapping": True, "model": IGNORE}, ALERT),
        ({"silent": True, "model": ALERT}, DIGEST),
        ({"silent": True, "model": IGNORE}, DIGEST),
        ({"flapping": True, "model": ALERT}, DIGEST),
        ({"below_triage_level": True, "model": ALERT}, DIGEST),
        ({"below_triage_level": True, "model": IGNORE}, DIGEST),
        ({"model": ALERT}, ALERT),
        ({"model": IGNORE}, IGNORE),
        ({}, DIGEST),
    ],
)
def test_the_order_of_the_rungs(changes: dict[str, Any], expected: Severity) -> None:
    assert severity(**changes) is expected


def test_hard_rule_beats_the_model() -> None:
    assert severity(model=IGNORE, hard_rule=True) is ALERT


def test_issue_pin_beats_a_hard_rule() -> None:
    assert severity(issue_pin="ignore", hard_rule=True) is IGNORE


def test_issue_pin_beats_a_stream_pin() -> None:
    assert severity(issue_pin="alert", stream_pin="ignore") is ALERT


def test_a_stream_pin_beats_a_silent_observation() -> None:
    assert severity(stream_pin="alert", silent=True) is ALERT


def test_flapping_caps_a_model_alert_at_digest() -> None:
    assert severity(model=ALERT, flapping=True) is DIGEST


@pytest.mark.parametrize("model", [IGNORE, DIGEST])
def test_flapping_leaves_a_lower_verdict_as_it_is(model: Severity) -> None:
    assert severity(model=model, flapping=True) is model


def test_a_triage_without_a_verdict_is_a_digest() -> None:
    assert severity(model=None) is DIGEST


def test_the_effective_severity_is_the_pins_over_the_base() -> None:
    base = base_severity(
        model=ALERT, hard_rule=False, silent=False, flapping=False, below_triage_level=False
    )
    assert base is ALERT
    assert pinned(None, None, base) is ALERT
    assert pinned(None, "digest", base) is DIGEST
    assert pinned("ignore", "digest", base) is IGNORE


def test_an_unknown_pin_is_refused() -> None:
    with pytest.raises(ValueError, match="pin"):
        pinned("loud", None, DIGEST)


@pytest.mark.parametrize(
    ("pin", "origin", "kind", "hard_rule", "expected"),
    [
        ("digest", "suggestion", "log", True, None),
        ("digest", "suggestion", "log", False, "digest"),
        ("digest", "suggestion", "observation", False, None),
        ("alert", "suggestion", "observation", True, None),
        ("digest", "owner", "log", True, "digest"),
        ("digest", "owner", "observation", False, "digest"),
        ("ignore", "owner", "observation", True, "ignore"),
        (None, None, "log", True, None),
    ],
)
def test_a_suggested_stream_pin_applies_to_log_issues_only(
    pin: str | None, origin: str | None, kind: str, hard_rule: bool, expected: str | None
) -> None:
    assert stream_pin_over(pin, origin, kind=kind, hard_rule=hard_rule) == expected


@pytest.mark.parametrize("chosen", [ALERT, DIGEST])
def test_a_missed_run_takes_the_owners_choice_on_the_silent_rung(chosen: Severity) -> None:
    base = {k: v for k, v in PLAIN.items() if k not in ("issue_pin", "stream_pin")}
    assert base_severity(**(base | {"model": IGNORE, "missed": chosen})) is chosen
    assert base_severity(**(base | {"hard_rule": True, "missed": DIGEST})) is ALERT
    # The issue's and the stream's pins still win over it.
    assert pinned("ignore", None, base_severity(**(base | {"missed": chosen}))) is IGNORE


@pytest.mark.parametrize(
    ("kind", "hard_rule", "escalated", "expected"),
    [
        ("log", False, False, "digest"),
        # A trial is Panoptes's own guess, so it lets go of an issue that got worse.
        ("log", False, True, None),
        ("log", True, False, None),
        ("observation", False, False, None),
        ("observation", True, True, None),
    ],
)
def test_a_pin_on_trial_spares_what_a_suggested_one_does_and_an_issue_that_got_worse(
    kind: str, hard_rule: bool, escalated: bool, expected: str | None
) -> None:
    found = stream_pin_over("digest", "trial", kind=kind, hard_rule=hard_rule, escalated=escalated)
    assert found == expected


@pytest.mark.parametrize("origin", ["owner", "suggestion"])
def test_only_a_trial_lets_go_of_an_issue_that_got_worse(origin: str) -> None:
    found = stream_pin_over("digest", origin, kind="log", hard_rule=False, escalated=True)
    assert found == "digest"


@pytest.mark.parametrize(("changes", "expected"), WATCH_CASES)
def test_a_watch_only_raises(changes: dict[str, Any], expected: Severity) -> None:
    assert severity(**changes) is expected


def test_a_watch_of_no_known_loudness_is_refused() -> None:
    with pytest.raises(ValueError, match="loud"):
        severity(watched=[("shout", "once")])
