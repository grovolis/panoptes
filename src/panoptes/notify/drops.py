"""The one message a drop of the network several hosts share is told by, in place of an alert for
each thing it set off. Host names come from the systems watched, so every sentence holding one is
an untrusted section, escaped as log text is."""

from collections.abc import Sequence

from panoptes.notify.alerts import (
    FOOTER,
    MAX_ISSUES,
    AlertPlace,
    issue_link,
    summary_of,
    where_of,
)
from panoptes.notify.message import Item, Message, Section
from panoptes.store.drops import DropView

HELD = "What it set off that would have alerted:"


def drop_message(
    drop: DropView, held: Sequence[AlertPlace], began: int, base_url: str | None
) -> Message:
    """What was seen and where to look, how much began with it, and the alerts it stands in for,
    at most ten by name."""
    found = [(place, issue) for place in held for issue in place.issues]
    listed = [
        Item(summary_of(issue), where_of(place), "", issue_link(base_url, issue.id))
        for place, issue in found[:MAX_ISSUES]
    ]
    if len(found) > MAX_ISSUES:
        listed.append(Item(f"And {len(found) - MAX_ISSUES} more.", "", "", None))
    return Message(
        drop.title,
        (
            Section(None, " ".join(drop.words), True),
            Section(
                None,
                f"{began} issue{'' if began == 1 else 's'} began with it. Whatever is still going "
                "a few minutes after the hosts are back alerts as usual.",
                False,
            ),
        ),
        None,
        items=((HELD, tuple(listed)),),
        footer=FOOTER,
    )
