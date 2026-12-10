"""What a conversation's answer may offer the owner, checked before it is kept.

The model wrote the offer after reading untrusted text, so it is held to what Panoptes would
show the owner anyway: a fact passes the checks a proposed fact passes, and an action must be one
the issue's page would show for that issue now (`actions.fits`, which never offers an ignore for a
hard rule), name a label the thread gave an issue it is about and not one there only as context,
and name `all` only for a resolve or a mute in a thread about several. An offer that fails any
check is dropped and the reply kept. Nothing here applies anything: the owner's tap does, through
the owner's own routes."""

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from panoptes.learning.calls import checked_fact
from panoptes.pipeline.redact import Redactor
from panoptes.store.triage import PendingIssue
from panoptes.triage.actions import ACTION_REASON_LIMIT, Action, fits
from panoptes.triage.chat_prompt import FOR_ALL, OFFERED_ACTIONS
from panoptes.triage.privacy import Placeholders
from panoptes.triage.response import tidy

_KEYS = frozenset({"kind", "group", "text", "action", "why"})


@dataclass(frozen=True)
class Label:
    issue_id: int
    context: bool


def labels(data: str, members: tuple[int, ...]) -> dict[str, Label]:
    """Each group's label in the thread's data, with the issue it stands for, as sent."""
    try:
        document = json.loads(data)
    except ValueError:
        return {}
    groups = document.get("groups") if isinstance(document, dict) else None
    # A thread whose groups and members do not pair one for one is offered nothing, rather
    # than an action on the wrong issue.
    if not isinstance(groups, list) or len(groups) != len(members):
        return {}
    found: dict[str, Label] = {}
    for group, issue_id in zip(groups, members, strict=True):
        if isinstance(group, dict) and isinstance(group.get("id"), str):
            found[group["id"]] = Label(issue_id, group.get("role") == "context")
    return found


def _muted(issue: PendingIssue, now_ms: int) -> bool:
    return issue.muted_until_ms is not None and issue.muted_until_ms > now_ms


def checked_offer(
    raw: object,
    *,
    labelled: Mapping[str, Label],
    issues: Mapping[int, PendingIssue],
    group_thread: bool,
    reveal: Placeholders,
    redactor: Redactor,
    now_ms: int,
) -> dict[str, Any] | None:
    """The offer as it is kept, or None for no offer or one that fails a check."""
    if not isinstance(raw, dict) or set(raw) != _KEYS:
        return None
    if not all(isinstance(raw[key], str) for key in _KEYS):
        return None
    kind, label = raw["kind"], raw["group"]
    why = tidy(reveal.reveal(raw["why"]), ACTION_REASON_LIMIT)
    asked = {k: v for k, v in labelled.items() if not v.context}
    if kind == "fact":
        target = asked.get(label) or (next(iter(asked.values())) if len(asked) == 1 else None)
        issue = None if target is None else issues.get(target.issue_id)
        if issue is None:
            return None
        text = checked_fact(raw["text"], reveal, redactor, Counter())
        if text is None:
            return None
        return {
            "kind": "fact",
            "text": text,
            "why": why,
            "source_id": issue.source_id,
            # A story's or a topic's members may be on several streams; the host holds them.
            "stream_id": None if group_thread else issue.stream_id,
        }
    if kind != "action" or raw["action"] not in OFFERED_ACTIONS:
        return None
    action = Action(raw["action"])
    if label == "all":
        if not group_thread or action not in FOR_ALL:
            return None
        chosen = [issues[v.issue_id] for v in asked.values() if v.issue_id in issues]
    else:
        target = asked.get(label)
        chosen = (
            [] if target is None or target.issue_id not in issues else [issues[target.issue_id]]
        )
    shown = [
        issue
        for issue in chosen
        if fits(
            action,
            kind=issue.kind,
            stream_id=issue.stream_id,
            status=str(issue.status),
            muted=_muted(issue, now_ms),
            hard_rule=issue.hard_rule,
        )
    ]
    # Each one it names must take it, so that "all" never quietly means fewer.
    if not shown or len(shown) != len(chosen):
        return None
    return {
        "kind": "action",
        "action": str(action),
        "issue_ids": [issue.id for issue in shown],
        "why": why,
    }
