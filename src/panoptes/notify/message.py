"""A notification's content, and how it is written for each format a channel takes.

Text from logs, the systems watched or the model is untrusted here as everywhere: it is tidied,
its mentions are broken so that it cannot ping a room, it is escaped for the format, and the whole
is bounded. The format is the one passed to Apprise as `body_format`, so that Apprise converts
nothing. HTML, which is mostly email, gets the layout in `email_html.py`; text and Markdown write
the same message as lines.
"""

import dataclasses
import html
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

from panoptes.store.lanes import CELL_VALUES
from panoptes.triage.response import tidy

type Format = Literal["text", "html", "markdown"]

MAX_TITLE = 120
MAX_BODY = 8_000
# The email layout spends much of a body on inline styles, and mail takes far more than chat.
EMAIL_MAX_BODY = 32_000
LINK_TEXT = "Open in Panoptes"
NEEDS_LABEL = "Needs you"
CUT = "…"
# Discord writes a role as <@&id> and a user also as <@!id>.
_MENTION = re.compile(r"@(?=[\w&!])")
# A Markdown link written as text, which services such as Discord render from plain text, inline
# (`[a](b)`), by reference (`[a][1]`) or as a reference's definition (`[1]: b`), which Mattermost
# renders from one section into a masked link in another.
_MASKED_LINK = re.compile(r"\](?=[(\[:])")
_ZERO_WIDTH_SPACE = "\u200b"
_MARKDOWN_SPECIAL = frozenset("\\`*_{}[]()#+-.!|<>~")
# Everything a URL may hold except what could end the markup around it: quotes, angle brackets,
# spaces, backslashes and backticks are percent-encoded.
_LINK_SAFE = ":/?#[]@!$&'()*+,;=%-._~"


@dataclass(frozen=True)
class Section:
    label: str | None
    text: str
    # Text from logs, a system watched or the model, as against Panoptes's own words.
    untrusted: bool


@dataclass(frozen=True)
class Item:
    """One problem in a list: what it is, where (both untrusted), how often in Panoptes's words,
    and its page in the web app."""

    title: str
    where: str
    seen: str
    link: str | None


type ItemGroup = tuple[str, tuple[Item, ...]]


@dataclass(frozen=True)
class LaneRow:
    """One source's strip of hours, for the email layout. The name is untrusted. A cell is a value
    of `CELL_VALUES`, or None for an hour before the source existed."""

    name: str
    cells: tuple[str | None, ...]


@dataclass(frozen=True)
class Message:
    title: str
    sections: tuple[Section, ...]
    link: str | None
    # The state in a few words, above everything else in the email layout.
    headline: str | None = None
    # Problems by the label of their group, after the sections.
    items: tuple[ItemGroup, ...] = ()
    # A table of plain, untrusted cells, its first row the header and the first cell of each row
    # what the row counts; a row of one cell is a note beneath it.
    counts: tuple[tuple[str, ...], ...] = ()
    # Why the message came, in the email layout only, since only email has room for it.
    footer: str | None = None
    # A strip of hours for each source, in the email layout only, with the words at its left,
    # middle and right ends, which are Panoptes's own.
    lanes: tuple[LaneRow, ...] = ()
    lanes_axis: tuple[str, str, str] | None = None
    # What needs the owner, ranked, ahead of everything else.
    needs: tuple[Item, ...] = ()
    # The words of the message's link; None is `LINK_TEXT`.
    link_text: str | None = None
    # Panoptes's small words beside its name in the email's head, as against the title; and its
    # small line under the headline. Both are trusted, and escaped all the same.
    kicker: str | None = None
    subline: str | None = None
    # What changed on the hosts, such as maintenance, in a short untrusted line each, under the
    # strips in the email and after the needs elsewhere.
    lane_notes: tuple[str, ...] = ()
    # The sources with no strip in `lanes`, which the email layout counts with those it has no
    # room to draw. Nothing else draws strips, so nothing else counts them.
    more_lanes: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "sections": [
                {"label": s.label, "text": s.text, "untrusted": s.untrusted} for s in self.sections
            ],
            "link": self.link,
            "headline": self.headline,
            "items": [
                [label, [dataclasses.asdict(item) for item in group]] for label, group in self.items
            ],
            "counts": [list(row) for row in self.counts],
            "footer": self.footer,
            "lanes": [{"name": row.name, "cells": list(row.cells)} for row in self.lanes],
            "lanes_axis": None if self.lanes_axis is None else list(self.lanes_axis),
            "needs": [dataclasses.asdict(item) for item in self.needs],
            "link_text": self.link_text,
            "kicker": self.kicker,
            "subline": self.subline,
            "lane_notes": list(self.lane_notes),
            "more_lanes": self.more_lanes,
        }

    @classmethod
    def from_json(cls, value: object) -> Message:
        """A stored message; one stored before the layout has none of its fields."""
        if not isinstance(value, dict):
            raise ValueError("This is not a message.")
        title, sections, link = value.get("title"), value.get("sections"), value.get("link")
        headline, footer = value.get("headline"), value.get("footer")
        items, counts = value.get("items", []), value.get("counts", [])
        lanes, needs = value.get("lanes", []), value.get("needs", [])
        lane_notes, more_lanes = value.get("lane_notes", []), value.get("more_lanes", 0)
        link_text, kicker, subline = (
            value.get("link_text"),
            value.get("kicker"),
            value.get("subline"),
        )
        if (
            not isinstance(title, str)
            or not isinstance(sections, list)
            or not all(
                text is None or isinstance(text, str)
                for text in (link, headline, footer, link_text, kicker, subline)
            )
            or not isinstance(items, list)
            or not isinstance(counts, list)
            or not isinstance(lanes, list)
            or not isinstance(needs, list)
            or not isinstance(lane_notes, list)
            or not all(isinstance(note, str) for note in lane_notes)
            or type(more_lanes) is not int
            or more_lanes < 0
        ):
            raise ValueError("This is not a message.")
        return cls(
            title,
            tuple(_section(item) for item in sections),
            link,
            headline=headline,
            items=tuple(_group(group) for group in items),
            counts=tuple(_row(row) for row in counts),
            footer=footer,
            lanes=tuple(_lane(row) for row in lanes),
            lanes_axis=_axis(value.get("lanes_axis")),
            needs=tuple(_item(item) for item in needs),
            link_text=link_text,
            kicker=kicker,
            subline=subline,
            lane_notes=tuple(lane_notes),
            more_lanes=more_lanes,
        )


def _section(value: object) -> Section:
    if not isinstance(value, dict):
        raise ValueError("This is not a message.")
    label, text, untrusted = value.get("label"), value.get("text"), value.get("untrusted")
    if (
        not (label is None or isinstance(label, str))
        or not isinstance(text, str)
        or not isinstance(untrusted, bool)
    ):
        raise ValueError("This is not a message.")
    return Section(label, text, untrusted)


def _group(value: object) -> ItemGroup:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("This is not a message.")
    label, items = value
    if not isinstance(label, str) or not isinstance(items, list):
        raise ValueError("This is not a message.")
    return label, tuple(_item(item) for item in items)


def _item(value: object) -> Item:
    if not isinstance(value, dict) or set(value) != {"title", "where", "seen", "link"}:
        raise ValueError("This is not a message.")
    title, where, seen, link = value["title"], value["where"], value["seen"], value["link"]
    if not all(isinstance(text, str) for text in (title, where, seen)) or not (
        link is None or isinstance(link, str)
    ):
        raise ValueError("This is not a message.")
    return Item(title, where, seen, link)


def _lane(value: object) -> LaneRow:
    if not isinstance(value, dict) or set(value) != {"name", "cells"}:
        raise ValueError("This is not a message.")
    name, cells = value["name"], value["cells"]
    # A cell reaches a colour in the email, so only the values the layout knows are let through.
    if (
        not isinstance(name, str)
        or not isinstance(cells, list)
        or not all(
            cell is None or (isinstance(cell, str) and cell in CELL_VALUES) for cell in cells
        )
    ):
        raise ValueError("This is not a message.")
    return LaneRow(name, tuple(cells))


def _axis(value: object) -> tuple[str, str, str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 3 or not all(isinstance(x, str) for x in value):
        raise ValueError("This is not a message.")
    left, middle, right = value
    return left, middle, right


def _row(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(cell, str) for cell in value):
        raise ValueError("This is not a message.")
    return tuple(value)


def break_mentions(text: str) -> str:
    return _MENTION.sub("@" + _ZERO_WIDTH_SPACE, text)


def break_links(text: str) -> str:
    return _MASKED_LINK.sub("]" + _ZERO_WIDTH_SPACE, text)


def _plain(char: str) -> str:
    return char


def _markdown(char: str) -> str:
    return "\\" + char if char in _MARKDOWN_SPECIAL else char


def _html(char: str) -> str:
    return "<br>" if char == "\n" else html.escape(char, quote=True)


_ESCAPE: dict[Format, Callable[[str], str]] = {
    "text": _plain,
    "markdown": _markdown,
    "html": _html,
}


def escape(text: str, fmt: Format) -> str:
    escape_char = _ESCAPE[fmt]
    return "".join(escape_char(char) for char in text)


def fitted(text: str, fmt: Format, room: int) -> tuple[str, bool]:
    """The escaped text, or as much of it as fits in `room` with the mark of a cut, never ending
    inside an escape; and whether it was cut."""
    escaped = escape(text, fmt)
    if len(escaped) <= room:
        return escaped, False
    escape_char = _ESCAPE[fmt]
    kept: list[str] = []
    used = len(CUT)
    for char in text:
        piece = escape_char(char)
        if used + len(piece) > room:
            break
        kept.append(piece)
        used += len(piece)
    return "".join(kept).rstrip() + CUT, True


def clean_title(title: str) -> str:
    # A title carries a place's name and the model's summary, so it is untrusted, and on its own
    # it is plain text in every format: a masked link is broken as in a plain-text body.
    return break_links(break_mentions(tidy(title, MAX_TITLE)))[:MAX_TITLE]


def clean_text(section: Section, fmt: Format) -> str:
    if not section.untrusted:
        return section.text.strip()
    text = break_mentions(tidy(section.text, MAX_BODY))
    # HTML and Markdown escape the brackets; plain text has only this.
    return break_links(text) if fmt == "text" else text


def safe_link(link: str) -> str:
    return quote(link, safe=_LINK_SAFE)


def _link_block(link: str, fmt: Format, link_text: str | None = None) -> str:
    safe = safe_link(link)
    words = escape(link_text or LINK_TEXT, fmt)
    if fmt == "html":
        return f'<p><a href="{html.escape(safe, quote=True)}">{words}</a></p>'
    if fmt == "markdown":
        return f"[{words}](<{safe}>)"
    return safe


# What each format puts around a section and between sections, for the arithmetic of the bound.
_SEPARATOR: dict[Format, str] = {"text": "\n\n", "markdown": "\n\n", "html": ""}


def _open(label: str | None, fmt: Format) -> str:
    if fmt == "html":
        return "<p>" if label is None else f"<p><b>{escape(label, fmt)}</b><br>"
    if label is None:
        return ""
    return f"**{escape(label, fmt)}**\n" if fmt == "markdown" else f"{label}\n"


def _close(fmt: Format) -> str:
    return "</p>" if fmt == "html" else ""


def _title_block(title: str, fmt: Format) -> str:
    if fmt == "html":
        return f"<p><b>{escape(title, fmt)}</b></p>"
    if fmt == "markdown":
        return f"**{escape(title, fmt)}**\n\n"
    return f"{title}\n"


def _item_line(item: Item) -> str:
    line = f"{item.where}: {item.title}" if item.where else item.title
    return f"{line} ({item.seen})" if item.seen else line


@dataclass(frozen=True)
class _OwnLink:
    """A link Panoptes made from the hub's address, never from logs or the model, so it may be
    written as a link."""

    link: str


@dataclass(frozen=True)
class _Numbered:
    """A need's line, untrusted, after its number, which is Panoptes's own and so is not escaped."""

    number: int
    label: str | None
    text: str


type _Unit = Section | _OwnLink | _Numbered


def _item_units(message: Message) -> list[_Unit]:
    units: list[_Unit] = []
    for label, group in message.items:
        for n, item in enumerate(group):
            units.append(Section(label if n == 0 and label else None, _item_line(item), True))
            if item.link is not None:
                units.append(_OwnLink(item.link))
    return units


def _need_units(message: Message) -> list[_Unit]:
    units: list[_Unit] = []
    for n, item in enumerate(message.needs, 1):
        units.append(_Numbered(n, NEEDS_LABEL if n == 1 else None, _item_line(item)))
        if item.link is not None:
            units.append(_OwnLink(item.link))
    return units


def _count_units(message: Message) -> list[_Unit]:
    if not message.counts:
        return []
    header, *rows = message.counts
    units: list[_Unit] = []
    for row in rows:
        line = row[0]
        if len(row) > 1:
            found = [
                f"{cell} {name.lower()}"
                for cell, name in zip(row[1:], header[1:], strict=False)
                if cell not in ("", "0")
            ]
            line = f"{row[0]}: {', '.join(found)}"
        units.append(Section(None if units else f"By {header[0].lower()}", line, True))
    return units


def _written(unit: _Unit, fmt: Format, room: int) -> tuple[str, bool] | None:
    """The unit as written, and whether it was cut to fit `room`; None when it does not fit."""
    if isinstance(unit, _OwnLink):
        safe = safe_link(unit.link)
        piece = safe
        if fmt == "markdown":
            # An autolink, which every Markdown service makes clickable.
            piece = f"<{safe}>"
        elif fmt == "html":
            piece = f'<p><a href="{html.escape(safe, quote=True)}">{escape(safe, fmt)}</a></p>'
        return (piece, False) if len(piece) <= room else None
    opening, closing = _open(unit.label, fmt), _close(fmt)
    if isinstance(unit, _Numbered):
        opening += f"{unit.number}. "
        unit = Section(unit.label, unit.text, True)
    frame = len(opening) + len(closing)
    if room - frame <= len(CUT):
        return None
    kept, cut = fitted(clean_text(unit, fmt), fmt, room - frame)
    return opening + kept + closing, cut


def _fit(
    units: list[_Unit], fmt: Format, room: int, *, after_others: bool
) -> tuple[list[str], int, bool]:
    """As many units as fit in `room`, each after a separator unless it comes first; the room
    left; and whether any unit was cut or left out."""
    separator = _SEPARATOR[fmt]
    pieces: list[str] = []
    for unit in units:
        gap = len(separator) if after_others or pieces else 0
        written = _written(unit, fmt, room - gap)
        if written is None:
            return pieces, room, True
        piece, cut = written
        pieces.append(piece)
        room -= gap + len(piece)
        if cut:
            return pieces, room, True
    return pieces, room, False


def _needs(
    message: Message, fmt: Format, room: int, *, after_others: bool
) -> tuple[list[str], int, bool]:
    """The subline, the needs numbered, then the lane notes, as `_fit` writes them, so that under a
    small limit such as Pushover's the notes give way to the needs. When the needs do not all fit
    the last line says how many are left, in the room of the lines it displaces."""
    units: list[_Unit] = [Section(None, message.subline, False)] if message.subline else []
    units += _need_units(message)
    units += [Section(None, note, True) for note in message.lane_notes]
    pieces, left, stopped = _fit(units, fmt, room, after_others=after_others)
    # Only a need left out calls for the line; a cut subline or a link that did not fit does not.
    if not stopped or _unwritten(message, units[: len(pieces)]) == 0:
        return pieces, left, stopped
    separator = _SEPARATOR[fmt]
    for kept in range(len(pieces), -1, -1):
        gaps = kept if after_others else max(kept - 1, 0)
        left = room - sum(len(piece) for piece in pieces[:kept]) - len(separator) * gaps
        more = Section(None, f"And {_unwritten(message, units[:kept])} more.", False)
        gap = len(separator) if kept or after_others else 0
        written = _written(more, fmt, left - gap)
        if written is not None and not written[1]:
            return [*pieces[:kept], written[0]], left - gap - len(written[0]), True
    return [], room, True


def _unwritten(message: Message, written: list[_Unit]) -> int:
    return len(message.needs) - sum(isinstance(unit, _Numbered) for unit in written)


def paragraphs(message: Message, fmt: Format, head_title: str, max_body: int) -> str:
    """The body as a paragraph or line for each section, item and row of counts, then the link,
    within `max_body`, with `head_title` (already clean) at its head when it is not empty. What
    needs the owner comes first, numbered, after the subline, and what changed on the hosts after
    it. The counts are fitted before the items, so that a list cut short still says how many there
    are. The strips of hours, and the count of the sources without one, are the email layout's
    alone."""
    head = _title_block(head_title, fmt) if head_title else ""
    separator = _SEPARATOR[fmt]
    tail = ""
    if message.link is not None:
        tail = _link_block(message.link, fmt, message.link_text)
    room = min(max_body, MAX_BODY) - len(head) - (len(separator) + len(tail) if tail else 0)
    lead, room, stopped = _needs(message, fmt, room, after_others=False)
    sections: list[str] = []
    counts: list[str] = []
    items: list[str] = []
    if not stopped:
        sections, room, stopped = _fit(list(message.sections), fmt, room, after_others=bool(lead))
    if not stopped:
        counts, room, stopped = _fit(_count_units(message), fmt, room, after_others=True)
    if not stopped:
        items, room, _ = _fit(_item_units(message), fmt, room, after_others=bool(lead or sections))
    body = separator.join([*lead, *sections, *items, *counts])
    if tail:
        body = f"{body}{separator}{tail}" if body else tail
    return head + body


def render(
    message: Message, fmt: Format, *, title_in_body: bool = False, max_body: int | None = None
) -> tuple[str, str]:
    """The title and body to send in this format.

    The title is plain text, for a channel that shows it on its own; `title_in_body` writes it
    escaped at the head of the body instead, for one that has no place for a title, and the
    title returned is then empty. The email layout always has the title at its head. `max_body`
    is a service's own limit, and the body is held to it or to the format's own bound, whichever
    is smaller (`EMAIL_MAX_BODY` for the email layout, `MAX_BODY` otherwise), so that the cut is
    made here, marked and before the link.
    """
    title = clean_title(message.title)
    if fmt == "html":
        # Imported here because the layout is built from this module's pieces.
        from panoptes.notify.email_html import render_email_html

        body = render_email_html(message, max_body=max_body or EMAIL_MAX_BODY)
    else:
        body = paragraphs(message, fmt, title if title_in_body else "", max_body or MAX_BODY)
    return ("", body) if title_in_body else (title, body)
