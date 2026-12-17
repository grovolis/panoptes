"""What a watch does to an issue's severity, as one table that both forms of the order are held to:
the Python in `triage/severity.py` (`tests/unit/triage/test_severity.py`) and the SQL that is
kept (`tests/integration/test_watch_rung.py`). Each case is the arguments of
`effective_severity` beyond its plain ones, with `watched` as (loudness, cadence) pairs."""

from typing import Any

from panoptes.triage.severity import Severity

ALERT, DIGEST, IGNORE = Severity.ALERT, Severity.DIGEST, Severity.IGNORE

WATCH_CASES: list[tuple[dict[str, Any], Severity]] = [
    # A watch raises over the model, the stream's pin and the rungs below them.
    ({"model": DIGEST, "watched": [("alert", "once")]}, ALERT),
    ({"model": IGNORE, "watched": [("digest", "once")]}, DIGEST),
    ({"model": ALERT, "stream_pin": "ignore", "watched": [("alert", "once")]}, ALERT),
    ({"silent": True, "watched": [("alert", "once")]}, ALERT),
    ({"below_triage_level": True, "watched": [("alert", "back")]}, ALERT),
    # It never lowers.
    ({"model": ALERT, "watched": [("digest", "once")]}, ALERT),
    ({"hard_rule": True, "watched": [("digest", "once")]}, ALERT),
    ({"stream_pin": "alert", "watched": [("digest", "once")]}, ALERT),
    # The issue's own pin is the owner's last word about it.
    ({"issue_pin": "digest", "watched": [("alert", "back")]}, DIGEST),
    ({"issue_pin": "ignore", "watched": [("alert", "once")]}, IGNORE),
    # Flapping holds a watch to the digest unless it asked for every return.
    ({"flapping": True, "model": ALERT, "watched": [("alert", "once")]}, DIGEST),
    ({"flapping": True, "model": ALERT, "watched": [("alert", "back")]}, ALERT),
    ({"flapping": True, "model": IGNORE, "watched": [("alert", "back")]}, ALERT),
    # One that escalates is in the digest until the sweep alerts it.
    ({"model": IGNORE, "watched": [("alert", "escalate")]}, DIGEST),
    # So is one that waits for a problem to have lasted.
    ({"model": IGNORE, "watched": [("alert", "lasts")]}, DIGEST),
    ({"model": ALERT, "watched": [("alert", "lasts")]}, ALERT),
    # Of several, the loudest.
    ({"model": IGNORE, "watched": [("digest", "once"), ("alert", "once")]}, ALERT),
    ({"flapping": True, "watched": [("alert", "once"), ("alert", "back")]}, ALERT),
    # None at all leaves the order as it was.
    ({"model": IGNORE, "watched": []}, IGNORE),
]
