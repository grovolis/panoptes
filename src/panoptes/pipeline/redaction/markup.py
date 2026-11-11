"""XML and HTML: the text of an element with a sensitive name, and `name`/`value` attributes.

An element is sensitive by its own name (`<password>x</password>`) or by the name it is given
in an attribute (`<param name="password">x</param>`); a tag that gives a name in one attribute
and a value in another (`<property name="password" value="x"/>`) loses the value.
"""

import re
from bisect import bisect_left

from panoptes.pipeline.redaction.text import (
    BLANK,
    MARKER,
    REDACTED,
    Edit,
    apply,
    is_marked,
    lower_ascii,
    skip_blanks,
)
from panoptes.pipeline.redaction.words import (
    IF_RANDOM,
    NOT_SENSITIVE,
    SECRET,
    classify,
    is_null,
    is_ordinary,
    looks_random,
)

# An opening tag, with its attributes. A tag that closes itself (`<a/>`) has no text.
_OPENING = re.compile(rf"<([A-Za-z_][\w.:-]*+)((?:{BLANK}[^<>\n]*+)?)>", re.ASCII)
_CLOSING = re.compile(rf"</([A-Za-z_][\w.:-]*+){BLANK}*+>", re.ASCII)
_TAG = re.compile(r"<[A-Za-z_][^<>\n]*+>", re.ASCII)
# One attribute. The name starts where no name character stands before it, so that a long run
# of such characters (an unquoted data URI, say) is read once and not again from each of its
# characters.
_ATTRIBUTE = re.compile(
    rf"(?<![\w:-])([\w:-]++){BLANK}*+={BLANK}*+(\"[^\"\n]*+\"|'[^'\n]*+')", re.ASCII
)
_NAMING_ATTRIBUTES = ("name", "key", "id")
_CDATA = ("<![CDATA[", "]]>")


# Attributes that are all `name="value"`, as markup writes them: `<Session id=42 at 0x7f>` is a
# printed object, not a tag.
_ATTRIBUTES = re.compile(
    rf"(?:{BLANK}++[\w:-]++{BLANK}*+={BLANK}*+(?:\"[^\"\n]*+\"|'[^'\n]*+'))*+{BLANK}*+",
    re.ASCII,
)


# The rest of a tag's line, blank or one word, then the line break. The word stops at a `<`, so
# that a line of many tags is read once and not again from each of them.
_ONTO_NEXT_LINE = re.compile(rf"{BLANK}*+[^\s<]*+{BLANK}*+\n")


def _opens_onto_lines(text: str, position: int, attributes: str) -> bool:
    """Whether an element that is never closed opens onto the lines after it.

    Only then is what follows taken for its text: the rest of the tag's line is blank or one
    word, the start of the value, and more lines follow. On a single line a tag with no close
    is usually text that reads like one (`--password <password>`, `Vec<Token>`).
    """
    return (
        _ONTO_NEXT_LINE.match(text, position) is not None
        and _ATTRIBUTES.fullmatch(attributes) is not None
    )


def _keeps(kind: int, content: str) -> bool:
    if kind == NOT_SENSITIVE or not content or is_marked(content) or is_null(content):
        return True
    return kind == IF_RANDOM and REDACTED not in content and not looks_random(content)


def _named_kind(attributes: str) -> int:
    """The strongest class among the names a tag's attributes give: a secret, prose, a bare key."""
    if "=" not in attributes:
        return NOT_SENSITIVE
    given = {lower_ascii(name): value[1:-1] for name, value in _ATTRIBUTE.findall(attributes)}
    if lower_ascii(given.get("type", "")) == "password":
        return SECRET
    kinds = [classify(given.get(name, "")).kind for name in _NAMING_ATTRIBUTES]
    return min((kind for kind in kinds if kind != NOT_SENSITIVE), default=NOT_SENSITIVE)


class _Sections:
    """The CDATA sections that open right after a tag and stay on their line.

    The ends of sections and of lines are listed once for the text, so that a long run of
    openers with no end costs a lookup each and not a scan of the rest of the text.
    """

    __slots__ = ("_ends", "_lines", "_text")

    def __init__(self, text: str) -> None:
        self._text = text
        self._ends: list[int] | None = None
        self._lines: list[int] | None = None

    def _next(self, found: list[int], position: int) -> int:
        index = bisect_left(found, position)
        return found[index] if index < len(found) else len(self._text)

    def after_tag(self, position: int) -> tuple[int, int, int, bool] | None:
        """The section after a tag, with its start, where its content starts and ends, and
        whether it is closed: the end is after its `]]>`, or at the line's end if nothing
        closes it. A section that a later line closes, or an opener with nothing after it, is
        left to the rules for text over lines."""
        text = self._text
        start = skip_blanks(text, position)
        if not text.startswith(_CDATA[0], start):
            return None
        if self._ends is None:
            self._ends = [found.start() for found in re.finditer(re.escape(_CDATA[1]), text)]
            self._lines = [found.start() for found in re.finditer("\n", text)]
        content = start + len(_CDATA[0])
        end, line_end = self._next(self._ends, content), self._next(self._lines or [], content)
        if end == len(text):
            # Nothing after the opener: its value is on the lines below, which the rules for
            # text over lines read as they do for any tag.
            if skip_blanks(text, content) >= line_end:
                return None
            return start, content, line_end, False
        return None if end > line_end else (start, content, end + len(_CDATA[1]), True)


def _redact_elements(text: str) -> str:
    """Redact the text of each sensitive element that has no child elements.

    The text runs to the first closing tag, which has to be the element's own (in any case),
    and may hold a `<` or a CDATA section; with no closing tag after it, to the end of the
    text. The closing tag found for one element is remembered for the next, so that a run of
    opening tags with no close is searched once.
    """
    edits: list[Edit] = []
    position = 0
    closing: re.Match[str] | None = None
    searched = False
    sections = _Sections(text)
    while (opening := _OPENING.search(text, position)) is not None:
        position = opening.end()
        name, attributes = opening.group(1), opening.group(2)
        if attributes.endswith("/"):
            continue
        kind = classify(name.rpartition(":")[2]).kind
        if kind == NOT_SENSITIVE:
            kind = _named_kind(attributes)
        if kind == NOT_SENSITIVE:
            continue
        # A password may hold a `<`, which is what CDATA is for, so a section that opens right
        # after the tag is read whole and not looked into for child elements or a closing tag.
        cdata = sections.after_tag(position)
        if cdata is not None:
            _, content_start, end, terminated = cdata
            own_close = _CLOSING.match(text, skip_blanks(text, end)) if terminated else None
            if own_close is not None and lower_ascii(own_close.group(1)) == lower_ascii(name):
                if not _keeps(kind, text[content_start : end - len(_CDATA[1])].strip()):
                    edits.append(Edit(position, own_close.start(), REDACTED))
                position = own_close.end()
                continue
        if not searched or (closing is not None and closing.start() < position):
            closing, searched = _CLOSING.search(text, position), True
        if closing is None:
            # Never closed: the event may have ended inside the element, because the joiner
            # ended it at the unindented closing tag, so what follows the tag is its text.
            if not _opens_onto_lines(text, position, attributes):
                # On one line only the value glued to the tag goes, and that is left to
                # `redact_glued_values`, after every other rule has read the line.
                continue
            if not _keeps(kind, text[position:].strip()):
                edits.append(Edit(position, len(text), REDACTED))
            break
        if lower_ascii(closing.group(1)) != lower_ascii(name):
            continue
        if _OPENING.search(text, position, closing.start()) is not None:
            continue  # it has child elements, which are read on their own
        content = text[position : closing.start()].strip()
        if content.startswith(_CDATA[0]) and content.endswith(_CDATA[1]):
            content = content[len(_CDATA[0]) : -len(_CDATA[1])].strip()
        if not _keeps(kind, content):
            edits.append(Edit(position, closing.start(), REDACTED))
            position = closing.end()
    return apply(text, edits)


def _tag(found: re.Match[str]) -> str:
    tag = found.group(0)
    if "value" not in tag.lower():
        return tag
    kind = _named_kind(tag)

    def value(attribute: re.Match[str]) -> str:
        quoted = attribute.group(2)
        if lower_ascii(attribute.group(1)) != "value" or _keeps(kind, quoted[1:-1]):
            return attribute.group(0)
        lead = attribute.group(0)[: attribute.start(2) - attribute.start()]
        return f"{lead}{quoted[0]}{REDACTED}{quoted[0]}"

    return _ATTRIBUTE.sub(value, tag)


def redact_markup(text: str) -> str:
    return _TAG.sub(_tag, _redact_elements(text))


# --- the value glued to an open tag on one line ----------------------------------------------

# What is glued to a tag: up to a blank or the next tag.
_GLUED = re.compile(r"[^\s<]*+")
# The pieces of it: a marker another rule left, a mark that joins pairs, or the text between.
_PIECE = re.compile(rf"(?P<marker>{MARKER})|(?P<joiner>[,;&|])|(?P<text>(?:(?!{MARKER})[^,;&|])++)")
# A piece that is the key of a pair: it ends in a separator, which is not padding.
_KEY = re.compile(r"[^=\s][=:][\"'`]?$")
# The marker opens with a bracket, so a bracket before it is only one that is not the marker's.
_MARKED_VALUE = re.compile(rf"{BLANK}*+(?:[\"'`{{(]|\[(?!{re.escape(REDACTED[1:])}))*+{MARKER}")
_CLOSING_MARKS = re.compile(r"[\"'`)\]}/>]++")
_NEXT_WORD = re.compile(rf"{BLANK}++([^\s<]++)")


def _is_key(piece: str, text: str, end: int) -> bool:
    """Whether a piece is the key of a pair that another rule has read: it ends in a separator,
    and the value after it is a marker, after any blank, quote or bracket. A key whose value
    nothing redacted protects nothing, and a separator with no marker after it may be base64
    padding, so such a piece goes."""
    return _KEY.search(piece) is not None and _MARKED_VALUE.match(text, end) is not None


def redact_glued_values(text: str) -> str:
    """Redact the value glued to a sensitive tag that is never closed and stays on its line.

    This runs after every other rule, so it only ever adds markers to what they left: what any
    of them reads (a pair glued to the tag, a scheme and its credential, a flag) has been read
    already, and every span they redact stays redacted. Of what is glued to the tag, each piece
    between markers and joining marks goes, whatever characters it is made of, except a piece
    that is the key of a pair whose value another rule redacted and the closing marks of what
    another rule redacted (`"/>` after `secret="[redacted]`). A placeholder (`<password>
    [options]`, `Vec<Token>`) has nothing glued to it and stays.
    """
    if "<" not in text:
        return text
    edits: list[Edit] = []
    position = 0
    closing: re.Match[str] | None = None
    searched = False
    sections = _Sections(text)
    while (opening := _OPENING.search(text, position)) is not None:
        position = opening.end()
        name, attributes = opening.group(1), opening.group(2)
        if attributes.endswith("/"):
            continue
        kind = classify(name.rpartition(":")[2]).kind
        if kind == NOT_SENSITIVE:
            kind = _named_kind(attributes)
        if kind == NOT_SENSITIVE and _named_by_a_marker(attributes):
            # The pair rule has already taken the name it was given (`key="password"`).
            kind = SECRET
        if kind == NOT_SENSITIVE:
            continue
        if not searched or (closing is not None and closing.start() < position):
            closing, searched = _CLOSING.search(text, position), True
        if closing is not None or _opens_onto_lines(text, position, attributes):
            continue
        cdata = sections.after_tag(position)
        if cdata is not None:
            # A CDATA section on the tag's line, with nothing to close the tag: it is the value.
            # Done here, after the other rules, so that an element they read inside it, one
            # that opens onto the lines below, has taken those lines already.
            start, content_start, end, terminated = cdata
            stop = end - len(_CDATA[1]) if terminated else end
            if not _keeps(kind, text[content_start:stop].strip()):
                edits.append(Edit(start, end, REDACTED))
            position = end
            continue
        glued = _GLUED.match(text, position)
        if glued is None or _keeps(kind, glued.group()):
            continue
        after_marker = False
        for piece in _PIECE.finditer(text, position, glued.end()):
            content = piece.group("text")
            if (
                content is not None
                and not _is_key(content, text, piece.end())
                and not (after_marker and _CLOSING_MARKS.fullmatch(content))
            ):
                edits.append(Edit(piece.start(), piece.end(), REDACTED))
            after_marker = piece.group("marker") is not None
        if glued.group() and _announces(glued.group()):
            # A word may announce the value after it: an ordinary word (`<password>refused x`),
            # a flag or a sensitive word (`<password>--password x`).
            following = _NEXT_WORD.match(text, glued.end())
            if following is not None and _takes(following.group(1), text, following.end()):
                edits.append(Edit(following.start(1), following.end(), REDACTED))
        position = max(position, glued.end())
    return apply(text, edits)


def _named_by_a_marker(attributes: str) -> bool:
    return any(
        lower_ascii(name) in _NAMING_ATTRIBUTES and is_marked(value[1:-1])
        for name, value in _ATTRIBUTE.findall(attributes)
    )


def _announces(word: str) -> bool:
    return (
        is_ordinary(word)
        or word.startswith("-")
        or classify(word.lstrip("-")).kind != NOT_SENSITIVE
    )


def _takes(word: str, text: str, end: int) -> bool:
    """Whether the word after an ordinary one glued to a tag is taken as its value: not a flag,
    not something another rule has redacted or kept, and not the key of a pair."""
    return not word.startswith("-") and REDACTED not in word and not _is_key(word, text, end)
