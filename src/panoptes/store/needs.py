"""What needs the owner's attention, as SQL over `issues` joined to `sources` and outer-joined to
`streams`: the rank of each kind of need and the filter of what is watched and not set aside,
which the dashboard, the lanes and the issue list's groups share."""

from typing import Any

from sqlalchemy import and_, case, func, not_, or_

from panoptes.db.schema import issues, sources, streams
from panoptes.pipeline.lifecycle import Status
from panoptes.store.maintenance import unsettled_windows

UNREACHABLE_KEY = "obs:unreachable"
SILENT_KEY = "obs:silent"

_RESOLVED = str(Status.RESOLVED)
_NEW = (str(Status.NEW), str(Status.UNTRIAGED))
_SILENT_RANK = 6
_NEW_RANK = 5
_WORSE_RANK = 3
_RETURNED_RANK = 4
_URGENT_RANK = 2


def rank() -> Any:
    c = issues.c
    # An open issue that triage settled as an alert keeps the reason of the episode it is in.
    alert = and_(c.severity == "alert", c.status == str(Status.OPEN))
    return case(
        (c.hard_rule, 1),
        (and_(c.kind == "observation", c.key == SILENT_KEY), _SILENT_RANK),
        (c.status == str(Status.WORSE), _WORSE_RANK),
        (c.status == str(Status.RETURNED), _RETURNED_RANK),
        (c.status.in_(_NEW), _NEW_RANK),
        # Urgent is an alert the model itself gave; one a pin raised keeps its episode's reason.
        (
            and_(
                alert,
                func.json_extract(c.verdict, "$.by") == "model",
                func.json_extract(c.verdict, "$.base") == "alert",
            ),
            _URGENT_RANK,
        ),
        (and_(alert, c.escalated_ms >= c.episode_started_ms), _WORSE_RANK),
        (and_(alert, c.episode_started_ms > c.first_seen_ms), _RETURNED_RANK),
        (alert, _NEW_RANK),
        else_=None,
    )


def needs_filter(now_ms: int) -> list[Any]:
    c = issues.c
    return [
        c.status != _RESOLVED,
        or_(c.muted_until_ms.is_(None), c.muted_until_ms <= now_ms),
        or_(c.pin.is_(None), c.pin != "ignore"),
        or_(c.severity.is_(None), c.severity != "ignore"),
        # A stream pinned to ignore takes its issues with it, except those with a pin of their own.
        or_(c.pin.is_not(None), streams.c.pin.is_(None), streams.c.pin != "ignore"),
        # A source turned off is not watched, so what it found last is not news.
        sources.c.enabled,
        # What a maintenance window explains is not news until it settles, and one message then
        # says what is still going; the overview's maintenance line stands for it meanwhile.
        or_(c.maintenance_id.is_(None), c.maintenance_id.not_in(unsettled_windows(now_ms))),
        # Log issues wait for the learning period; hard rules and observations do not.
        not_(and_(c.kind == "log", sources.c.learning_until_ms > now_ms)),
        # The source's own row stands for it while the source is still out of reach.
        not_(
            and_(
                c.kind == "observation",
                c.key == UNREACHABLE_KEY,
                c.stream_id.is_(None),
                sources.c.unreachable_since_ms.is_not(None),
            )
        ),
    ]
