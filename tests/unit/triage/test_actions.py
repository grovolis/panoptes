import pytest

from panoptes.triage.actions import Action, fits
from panoptes.triage.prompt import FIXED, SCHEMA

ALL = [
    "none",
    "mute_hour",
    "mute_day",
    "mute_week",
    "ignore_pattern",
    "pin_ignore",
    "pin_digest",
    "pin_alert",
    "resolve",
    "fix",
]


def test_the_ten_actions() -> None:
    assert [action.value for action in Action] == ALL


@pytest.mark.parametrize(
    ("action", "kind", "stream_id", "status", "expected"),
    [
        (None, "log", 1, "open", False),
        (Action.NONE, "log", 1, "open", False),
        (Action.IGNORE_PATTERN, "log", 1, "open", True),
        (Action.IGNORE_PATTERN, "observation", 1, "open", False),
        (Action.IGNORE_PATTERN, "log", None, "open", False),
        (Action.RESOLVE, "log", 1, "open", True),
        (Action.RESOLVE, "log", 1, "resolved", False),
        (Action.MUTE_DAY, "observation", None, "resolved", True),
        (Action.PIN_ALERT, "observation", None, "open", True),
        (Action.FIX, "log", 1, "open", True),
    ],
)
def test_fits(
    action: Action | None, kind: str, stream_id: int | None, status: str, expected: bool
) -> None:
    assert fits(action, kind=kind, stream_id=stream_id, status=status) is expected


def test_the_prompt_names_every_action_and_the_asked_reason() -> None:
    for action in ALL:
        assert f'"{action}"' in FIXED
    assert '"asked"' in FIXED
    assert '"action_reason"' in FIXED
    item = SCHEMA["properties"]["verdicts"]["items"]
    assert item["properties"]["action"]["enum"] == ALL
    assert {"action", "action_reason"} <= set(item["required"])


def test_no_ignore_on_a_resolved_issue_and_no_mute_on_a_muted_one() -> None:
    assert not fits(Action.IGNORE_PATTERN, kind="log", stream_id=1, status="resolved")
    for mute in (Action.MUTE_HOUR, Action.MUTE_DAY, Action.MUTE_WEEK):
        assert not fits(mute, kind="log", stream_id=1, status="open", muted=True)
        assert fits(mute, kind="log", stream_id=1, status="open", muted=False)


def test_a_hard_rule_is_never_offered_an_ignore() -> None:
    for ignore in (Action.IGNORE_PATTERN, Action.PIN_IGNORE):
        assert not fits(ignore, kind="log", stream_id=1, status="open", hard_rule=True)
        assert fits(ignore, kind="log", stream_id=1, status="open", hard_rule=False)
    assert fits(Action.MUTE_DAY, kind="observation", stream_id=1, status="open", hard_rule=True)
