"""What the model may suggest the owner does about an issue, in the terms of the issue page's own
controls. A suggestion is only ever shown; Panoptes never carries one out."""

from enum import StrEnum

ACTION_REASON_LIMIT = 200


class Action(StrEnum):
    NONE = "none"
    MUTE_HOUR = "mute_hour"
    MUTE_DAY = "mute_day"
    MUTE_WEEK = "mute_week"
    IGNORE_PATTERN = "ignore_pattern"
    PIN_IGNORE = "pin_ignore"
    PIN_DIGEST = "pin_digest"
    PIN_ALERT = "pin_alert"
    RESOLVE = "resolve"
    FIX = "fix"


_MUTES = frozenset({Action.MUTE_HOUR, Action.MUTE_DAY, Action.MUTE_WEEK})


_IGNORES = frozenset({Action.IGNORE_PATTERN, Action.PIN_IGNORE})


def fits(
    action: Action | None,
    *,
    kind: str,
    stream_id: int | None,
    status: str,
    muted: bool = False,
    hard_rule: bool = False,
) -> bool:
    """Whether a suggestion names a control the issue's page shows: an ignore rule needs a log
    pattern of a stream not resolved, only an issue not resolved can be marked resolved, and a
    muted issue shows Unmute in place of Mute. A hard rule is never offered an ignore: the
    suggestion is the model's, which a log line can steer, and pressing it would silence the one
    alert that does not depend on the model."""
    if action is None or action is Action.NONE:
        return False
    if hard_rule and action in _IGNORES:
        return False
    if action is Action.IGNORE_PATTERN:
        return kind == "log" and stream_id is not None and status != "resolved"
    if action is Action.RESOLVE:
        return status != "resolved"
    if action in _MUTES:
        return not muted
    return True
