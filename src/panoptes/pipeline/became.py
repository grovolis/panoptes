"""What became of a line the logs view shows: the pipeline's own fingerprint of it, looked up in
what is stored. Nothing here is stored."""

from dataclasses import dataclass
from typing import Any

from panoptes.pipeline.clusters import Templates
from panoptes.pipeline.fingerprint import fingerprint, template, title_of
from panoptes.pipeline.ignore import RuleUse, ignored_by
from panoptes.store.became import Stored

IGNORED = "ignored"
ISSUE = "issue"
HARMLESS = "harmless"
NEW = "new"
KNOWN = "known"
# What the view's "only what is new or part of an issue" keeps.
WORTH = frozenset({ISSUE, HARMLESS, NEW})


@dataclass(frozen=True)
class Shape:
    fingerprint: str
    title: str


def shape_of(
    source_id: int, stream_key: str, redacted: str, templates: Templates | None = None
) -> Shape:
    """The line's fingerprint and title, as a pass makes them from the same redacted text and
    the stream's `templates`, which its shape may join."""
    raw = template(redacted)
    fp = fingerprint(source_id, stream_key, raw)
    if templates is not None:
        fp, raw = templates.place(fp, raw)
    return Shape(fp, title_of(raw))


def made_of(
    shape: Shape, redacted: str, stored: Stored, use: RuleUse, *, new_from_ms: int
) -> dict[str, Any]:
    """What became of a line, as `{"kind": …}` with the rule or the issue it names.

    A rule that holds it comes first, as in a pass, then the open issue of its pattern; a pattern
    with neither is new when it was first seen in the period read, or is not stored yet.
    """
    rule = ignored_by(stored.rules, shape.fingerprint, shape.title, redacted, use)
    if rule is not None:
        return {"kind": IGNORED, "rule": rule}
    issue = stored.issues.get(shape.fingerprint)
    if issue is not None:
        if not issue.judged:
            return {"kind": NEW, "issue": issue.id}
        return {"kind": HARMLESS if issue.harmless else ISSUE, "issue": issue.id}
    first = stored.first_seen_ms.get(shape.fingerprint)
    return {"kind": NEW if first is None or first >= new_from_ms else KNOWN}
