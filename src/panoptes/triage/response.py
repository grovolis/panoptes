"""Read a model's answer to a triage request as data and nothing more.

The reply is written by a model that has read untrusted log text, so it is treated as hostile
input: its size and nesting are bounded before it is parsed, its keys and types must be exactly
those of the schema, and its text is cleaned and cut before anything keeps it. A refusal says what
was wrong in Panoptes's own words and never quotes the reply, which can hold text from the logs."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from panoptes.triage.actions import ACTION_REASON_LIMIT, Action
from panoptes.triage.severity import Severity

SUMMARY_LIMIT = 200
CAUSE_LIMIT = 400
NEXT_STEP_LIMIT = 400
TOPIC_LIMIT = 60

# 50 groups of the longest verdicts, each at its worst with every character escaped, is well
# under this; a reply past it is not an answer to the request.
_MAX_REPLY = 256 * 1024
# The reply is an object holding a list of objects: three levels, with room for a provider that
# wraps it once. Python's parser recurses, so deeper input is refused before it sees it.
_MAX_DEPTH = 6
_KEYS = frozenset(
    {"group", "severity", "summary", "cause", "next_step", "action", "action_reason", "topic"}
)

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x9b[0-?]*[ -/]*[@-~]")
_SPACES = re.compile(r"[\n\t\u2028\u2029]")
# Control characters of every class (C0, C1, DEL), the marks that reverse the direction of text,
# and surrogates, which a database or a socket cannot encode.
_REMOVED = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


class InvalidVerdicts(ValueError):
    """The reply is not a valid set of verdicts for the request."""


@dataclass(frozen=True)
class GroupVerdict:
    severity: Severity
    summary: str
    cause: str
    next_step: str
    # Defaults for the verdicts Panoptes words itself, which suggest nothing.
    action: Action = Action.NONE
    action_reason: str = ""
    # The model's name for the underlying problem, shared by the groups that are one problem.
    topic: str = ""


def tidy(text: str, limit: int) -> str:
    """Text safe to keep and show: no control characters, one line, at most `limit` characters.

    Escaping for display is the display's job; markup survives here as the characters it is."""
    text = _ANSI.sub("", text)
    text = _SPACES.sub(" ", text)
    text = _REMOVED.sub("", text)
    return text[:limit].strip()


def revealed_topic(text: str) -> str:
    """A topic once Strict has put its private values back, which makes it longer: cut between
    words, so that no value is kept, shown or sent again in part."""
    text = " ".join(tidy(text, len(text) + 1).split())
    if len(text) <= TOPIC_LIMIT:
        return text
    cut = text[: TOPIC_LIMIT + 1].rsplit(" ", 1)[0]
    return cut if len(cut) <= TOPIC_LIMIT else ""


def parse_verdicts(text: str, ids: Mapping[str, int]) -> dict[int, GroupVerdict]:
    if len(text) > _MAX_REPLY:
        raise InvalidVerdicts("The reply is too long to be a set of verdicts.")
    if too_deep(text, _MAX_DEPTH):
        raise InvalidVerdicts("The reply is nested more deeply than a set of verdicts is.")
    try:
        document = strict_json(text)
    except ValueError, RecursionError:
        raise InvalidVerdicts("The reply is not valid JSON.") from None
    if not isinstance(document, dict) or set(document) != {"verdicts"}:
        raise InvalidVerdicts("The reply is not an object with one key, verdicts.")
    entries = document["verdicts"]
    if not isinstance(entries, list):
        raise InvalidVerdicts("The verdicts are not a list.")
    found: dict[int, GroupVerdict] = {}
    for entry in entries:
        group, verdict = _entry(entry)
        if group not in ids:
            raise InvalidVerdicts("A verdict names a group that was not in the request.")
        if ids[group] in found:
            raise InvalidVerdicts("A group has more than one verdict.")
        found[ids[group]] = verdict
    if len(found) != len(ids):
        raise InvalidVerdicts("A group of the request has no verdict.")
    return found


def _entry(entry: Any) -> tuple[str, GroupVerdict]:
    if not isinstance(entry, dict) or set(entry) != _KEYS:
        raise InvalidVerdicts("A verdict does not have exactly the keys of the schema.")
    if not all(isinstance(value, str) for value in entry.values()):
        raise InvalidVerdicts("A verdict has a value that is not a string.")
    try:
        severity = Severity(entry["severity"])
    except ValueError:
        raise InvalidVerdicts(
            "A verdict has a severity that is not ignore, digest or alert."
        ) from None
    try:
        action = Action(entry["action"])
    except ValueError:
        raise InvalidVerdicts("A verdict has an action that is not one of the list.") from None
    summary = tidy(entry["summary"], SUMMARY_LIMIT)
    if not summary:
        raise InvalidVerdicts("A verdict has no summary.")
    return entry["group"], GroupVerdict(
        severity,
        summary,
        tidy(entry["cause"], CAUSE_LIMIT),
        tidy(entry["next_step"], NEXT_STEP_LIMIT),
        action,
        tidy(entry["action_reason"], ACTION_REASON_LIMIT),
        " ".join(tidy(entry["topic"], TOPIC_LIMIT).split()),
    )


def strict_json(text: str) -> Any:
    """JSON with no repeated key and no number that JSON lacks, such as NaN; raises ValueError
    otherwise. Check `too_deep` first, since the parser recurses."""
    return json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _no_constant(_: str) -> Any:
    raise ValueError("not a JSON value")


def too_deep(text: str, limit: int) -> bool:
    """Whether JSON text nests more than `limit` arrays and objects deep, read without parsing."""
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > limit:
                return True
        elif char in "]}":
            depth -= 1
    return False
