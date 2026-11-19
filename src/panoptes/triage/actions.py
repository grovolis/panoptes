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


def fits(action: Action | None, *, kind: str, stream_id: int | None, status: str) -> bool:
    """Whether a suggestion names something the issue's page can do: an ignore rule needs a log
    pattern of a stream, and only an issue still open can be marked resolved."""
    if action is None or action is Action.NONE:
        return False
    if action is Action.IGNORE_PATTERN:
        return kind == "log" and stream_id is not None
    if action is Action.RESOLVE:
        return status != "resolved"
    return True
