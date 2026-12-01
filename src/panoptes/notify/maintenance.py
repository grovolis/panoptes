"""The one message a maintenance window settles into, once what followed it has had time to stop.

Host, container and version names come from the systems watched, so every line holding one is an
untrusted section, escaped as log text is; the counts are Panoptes's own words.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime, tzinfo

from panoptes.notify.alerts import (
    FOOTER,
    MAX_ISSUES,
    AlertPlace,
    issue_link,
    summary_of,
    where_of,
)
from panoptes.notify.message import Item, ItemGroup, Message, Section
from panoptes.pipeline.maintenance import event_words
from panoptes.store.maintenance import EventRef, SettledWindow

MAX_EVENTS = 5
STILL = "Still happening:"


def _counted(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _short(kind: str, detail: Mapping[str, str]) -> str:
    name = detail.get("name") or "A container"
    words = {
        "docker_upgraded": "Docker upgraded",
        "host_rebooted": "rebooted",
        "docker_restarted": "Docker restarted",
        "container_restarted": f"{name} restarted",
        "container_recreated": f"{name} recreated",
        "container_upgraded": f"{name} moved to a new image",
        "ha_updated": "Home Assistant updated",
        "ha_rebooted": "Home Assistant OS restarted",
    }
    return words.get(kind, kind)


def _clock(at_ms: int, zone: tzinfo) -> str:
    return datetime.fromtimestamp(at_ms / 1000, zone).strftime("%H:%M")


def _title(events: Sequence[EventRef], began: int) -> str:
    followed = f"{_counted(began, 'issue', 'issues')} followed"
    if len(events) == 1:
        [event] = events
        return f"{event.host}: {_short(event.kind, event.detail)}, {followed}"
    hosts = len({event.source_id for event in events})
    return f"Maintenance on {_counted(hosts, 'host', 'hosts')}, {followed}"


def maintenance_message(
    window: SettledWindow, still: Sequence[AlertPlace], base_url: str | None, *, zone: tzinfo
) -> Message:
    """Each change at its time in the digest's zone, at most five, how many issues followed and
    how many stopped, and the alerts it held that are still happening as items."""
    sections = [
        Section(None, f"{event_words(e.kind, e.detail, e.host)} at {_clock(e.at_ms, zone)}", True)
        for e in window.events[:MAX_EVENTS]
    ]
    if len(window.events) > MAX_EVENTS:
        more = _counted(len(window.events) - MAX_EVENTS, "more change", "more changes")
        sections.append(Section(None, f"And {more}.", False))
    sections.append(
        Section(
            None,
            f"{_counted(window.began, 'issue', 'issues')} began on "
            f"{_counted(window.hosts, 'host', 'hosts')} while it lasted; "
            f"{_counted(window.stopped, 'has', 'have')} stopped and "
            f"{'was' if window.stopped == 1 else 'were'} resolved.",
            False,
        )
    )
    found = [(place, issue) for place in still for issue in place.issues]
    items: tuple[ItemGroup, ...] = ()
    if found:
        listed = [
            Item(summary_of(issue), where_of(place), "", issue_link(base_url, issue.id))
            for place, issue in found[:MAX_ISSUES]
        ]
        if len(found) > MAX_ISSUES:
            listed.append(Item(f"And {len(found) - MAX_ISSUES} more.", "", "", None))
        items = ((STILL, tuple(listed)),)
    elif window.still == 0:
        # Only when nothing it linked is open: an issue still open but no longer alerting has not
        # stopped, and the counts above already say so.
        stopped = "It has stopped." if window.began == 1 else f"All {window.began} have stopped."
        sections.append(Section(None, stopped, False))
    return Message(
        _title(window.events, window.began), tuple(sections), None, items=items, footer=FOOTER
    )
