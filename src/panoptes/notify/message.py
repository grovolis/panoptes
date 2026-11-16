"""A notification's content, and how it is written for each format a channel takes.

Text from logs, the systems watched or the model is untrusted here as everywhere: it is tidied,
its mentions are broken so that it cannot ping a room, it is escaped for the format, and the whole
is bounded. The format is the one passed to Apprise as `body_format`, so that Apprise converts
nothing.
"""

import html
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

from panoptes.triage.response import tidy

type Format = Literal["text", "html", "markdown"]

MAX_TITLE = 120
MAX_BODY = 8_000
LINK_TEXT = "Open in Panoptes"
_CUT = "…"
# Discord writes a role as <@&id> and a user also as <@!id>.
_MENTION = re.compile(r"@(?=[\w&!])")
# A Markdown link written as text, which services such as Discord render from plain text.
_MASKED_LINK = re.compile(r"\](?=\()")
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
class Message:
    title: str
    sections: tuple[Section, ...]
    link: str | None

    def to_json(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "sections": [
                {"label": s.label, "text": s.text, "untrusted": s.untrusted} for s in self.sections
            ],
            "link": self.link,
        }

    @classmethod
    def from_json(cls, value: object) -> Message:
        if not isinstance(value, dict):
            raise ValueError("This is not a message.")
        title, sections, link = value.get("title"), value.get("sections"), value.get("link")
        if (
            not isinstance(title, str)
            or not isinstance(sections, list)
            or not (link is None or isinstance(link, str))
        ):
            raise ValueError("This is not a message.")
        return cls(title, tuple(_section(item) for item in sections), link)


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


def _escape(text: str, fmt: Format) -> str:
    escape = _ESCAPE[fmt]
    return "".join(escape(char) for char in text)


def _fitted(text: str, fmt: Format, room: int) -> tuple[str, bool]:
    """The escaped text, or as much of it as fits in `room` with the mark of a cut, never ending
    inside an escape; and whether it was cut."""
    escaped = _escape(text, fmt)
    if len(escaped) <= room:
        return escaped, False
    escape = _ESCAPE[fmt]
    kept: list[str] = []
    used = len(_CUT)
    for char in text:
        piece = escape(char)
        if used + len(piece) > room:
            break
        kept.append(piece)
        used += len(piece)
    return "".join(kept).rstrip() + _CUT, True


def _clean_title(title: str) -> str:
    # A title carries a place's name and the model's summary, so it is untrusted, and on its own
    # it is plain text in every format: a masked link is broken as in a plain-text body.
    return break_links(break_mentions(tidy(title, MAX_TITLE)))[:MAX_TITLE]


def _clean_text(section: Section, fmt: Format) -> str:
    if not section.untrusted:
        return section.text.strip()
    text = break_mentions(tidy(section.text, MAX_BODY))
    # HTML and Markdown escape the brackets; plain text has only this.
    return break_links(text) if fmt == "text" else text


def _safe_link(link: str) -> str:
    return quote(link, safe=_LINK_SAFE)


def _link_block(link: str, fmt: Format) -> str:
    safe = _safe_link(link)
    if fmt == "html":
        return f'<p><a href="{html.escape(safe, quote=True)}">{LINK_TEXT}</a></p>'
    if fmt == "markdown":
        return f"[{LINK_TEXT}](<{safe}>)"
    return safe


# What each format puts around a section and between sections, for the arithmetic of the bound.
_SEPARATOR: dict[Format, str] = {"text": "\n\n", "markdown": "\n\n", "html": ""}


def _open(label: str | None, fmt: Format) -> str:
    if fmt == "html":
        return "<p>" if label is None else f"<p><b>{_escape(label, fmt)}</b><br>"
    if label is None:
        return ""
    return f"**{_escape(label, fmt)}**\n" if fmt == "markdown" else f"{label}\n"


def _close(fmt: Format) -> str:
    return "</p>" if fmt == "html" else ""


def _title_block(title: str, fmt: Format) -> str:
    if fmt == "html":
        return f"<p><b>{_escape(title, fmt)}</b></p>"
    if fmt == "markdown":
        return f"**{_escape(title, fmt)}**\n\n"
    return f"{title}\n"


def render(
    message: Message, fmt: Format, *, title_in_body: bool = False, max_body: int = MAX_BODY
) -> tuple[str, str]:
    """The title and body to send in this format.

    The title is plain text, for a channel that shows it on its own; `title_in_body` writes it
    escaped at the head of the body instead, for one that has no place for a title, and the
    title returned is then empty. `max_body` is a service's own limit when it is below
    `MAX_BODY`, so that the cut is made here, marked and before the link.
    """
    title = _clean_title(message.title)
    head = _title_block(title, fmt) if title_in_body and title else ""
    separator = _SEPARATOR[fmt]
    tail = ""
    if message.link is not None:
        tail = _link_block(message.link, fmt)
    room = min(max_body, MAX_BODY) - len(head) - (len(separator) + len(tail) if tail else 0)
    parts: list[str] = []
    for section in message.sections:
        text = _clean_text(section, fmt)
        opening, closing = _open(section.label, fmt), _close(fmt)
        gap = separator if parts else ""
        frame = len(gap) + len(opening) + len(closing)
        if room - frame <= len(_CUT):
            break
        fitted, cut = _fitted(text, fmt, room - frame)
        parts.append(gap + opening + fitted + closing)
        room -= frame + len(fitted)
        if cut:
            break
    body = "".join(parts)
    if tail:
        body = f"{body}{separator}{tail}" if body else tail
    return ("", head + body) if title_in_body else (title, head + body)
