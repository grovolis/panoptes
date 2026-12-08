"""The first look's one message: what was already wrong when Panoptes started watching a host.

The host's, the streams' and the issues' names come from the systems watched, and the summaries
from the model, so each is an untrusted section or item, escaped as log text is; the counts are
Panoptes's own words.
"""

from panoptes.notify.alerts import FOOTER, MAX_ISSUES, MAX_SUMMARY, issue_link
from panoptes.notify.message import Item, ItemGroup, Message, Section
from panoptes.store.first_look import FirstLook, LookedIssue
from panoptes.triage.response import tidy

NEEDS_YOU = "Needs you:"


def _what(issue: LookedIssue) -> str:
    return tidy(issue.summary, MAX_SUMMARY) or tidy(issue.title, MAX_SUMMARY)


def _rest(look: FirstLook) -> str | None:
    parts = []
    if look.digest:
        parts.append(f"{look.digest} more can wait for the digest")
    if look.ignore:
        parts.append(
            f"{look.ignore} looked like noise and {'was' if look.ignore == 1 else 'were'} set aside"
        )
    return ", and ".join(parts) + "." if parts else None


def first_look_message(look: FirstLook, base_url: str | None) -> Message:
    """What needs the owner, at most ten with how many more, how many can wait or were set
    aside, how many are still being judged, and when nothing was wrong, that the host looked
    healthy."""
    title = f"What Panoptes found when it started watching {look.name}"
    link = None if base_url is None else f"{base_url}/hosts/{look.source_id}"
    needing = len(look.needs) + look.more
    if needing == 0 and not (look.digest or look.ignore or look.judging or look.alerted):
        healthy = "Nothing was wrong when Panoptes started watching: the host looked healthy."
        return Message(title, (Section(None, healthy, False),), link, footer=FOOTER)
    if needing:
        lead = (
            "1 problem was already there and needs you."
            if needing == 1
            else f"{needing} problems were already there and need you."
        )
    elif look.alerted:
        lead = "Nothing more that was already there needs you now."
    else:
        lead = "Nothing that was already there needs you now."
    sections = [Section(None, lead, False)]
    if look.alerted:
        sections.append(
            Section(
                None,
                f"{look.alerted} {'was' if look.alerted == 1 else 'were'} sent in an alert "
                "already, and not told again here.",
                False,
            )
        )
    rest = _rest(look)
    if rest is not None:
        sections.append(Section(None, rest, False))
    if look.judging:
        verb = "is" if look.judging == 1 else "are"
        sections.append(
            Section(
                None, f"{look.judging} {verb} still being judged, and will be in the digest.", False
            )
        )
    items: tuple[ItemGroup, ...] = ()
    if look.needs:
        listed = [
            Item(_what(issue), issue.where, "", issue_link(base_url, issue.id))
            for issue in look.needs[:MAX_ISSUES]
        ]
        if needing > MAX_ISSUES:
            listed.append(Item(f"And {needing - MAX_ISSUES} more.", "", "", None))
        items = ((NEEDS_YOU, tuple(listed)),)
    return Message(title, tuple(sections), link, items=items, footer=FOOTER)
