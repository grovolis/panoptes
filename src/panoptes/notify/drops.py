"""The one message a drop of the network several hosts share is told by, in place of an alert for
each thing it set off. Host names come from the systems watched, so every sentence holding one is
an untrusted section, escaped as log text is."""

from collections.abc import Collection, Sequence

from panoptes.notify.alerts import (
    FOOTER,
    MAX_ISSUES,
    AlertIssue,
    AlertPlace,
    issue_link,
    summary_of,
    where_of,
)
from panoptes.notify.message import Item, Message, Section
from panoptes.store.drops import DropView

HELD = "What it set off that would have alerted:"
STILL = "Still going:"


def drop_message(
    drop: DropView,
    held: Sequence[AlertPlace],
    began: int,
    base_url: str | None,
    *,
    going: Collection[int] | None = None,
) -> Message:
    """What was seen and where to look, how much began with it, and the alerts it stands in for,
    at most ten of a kind by name. `going` is given for a drop told only as it settles, whose
    message says itself what is still going, since no other alert follows it."""

    def listed(found: Sequence[tuple[AlertPlace, AlertIssue]]) -> tuple[Item, ...]:
        items = [
            Item(summary_of(issue), where_of(place), "", issue_link(base_url, issue.id))
            for place, issue in found[:MAX_ISSUES]
        ]
        if len(found) > MAX_ISSUES:
            items.append(Item(f"And {len(found) - MAX_ISSUES} more.", "", "", None))
        return tuple(items)

    every = [(place, issue) for place in held for issue in place.issues]
    still = [found for found in every if found[1].id in (going or ())]
    over = [found for found in every if found[1].id not in (going or ())]
    groups = ((STILL, listed(still)), (HELD, listed(over)))
    count = f"{began} issue{'' if began == 1 else 's'} began with it."
    promise = " Whatever is still going a few minutes after the hosts are back alerts as usual."
    return Message(
        drop.title,
        (
            Section(None, " ".join(drop.words), True),
            Section(None, count + (promise if going is None else ""), False),
        ),
        None,
        items=tuple(group for group in groups if group[1]),
        footer=FOOTER,
    )
