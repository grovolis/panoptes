"""What the value of a sensitive key can hold when it is not one scalar.

An object or a list after a sensitive key loses every scalar in it, whatever the inner keys are
called, to its matching close, across lines. A YAML block under such a key is the same thing
with indentation in place of brackets. A cookie header loses each cookie's value and keeps its
name. Structure is always kept: brackets, separators, and the inner keys that are plainly the
names of fields.
"""

import re

from panoptes.pipeline.redaction.text import (
    BLANK,
    BLANKS,
    MARKER,
    REDACTED,
    TO_LINE_END,
    end_of,
    is_blank,
    is_marked,
    lower_ascii,
    quote_at,
    read_quoted,
)
from panoptes.pipeline.redaction.words import is_field_name

# --- objects and lists ---------------------------------------------------------------------------

# The parts of a container: a marker, a bracket or brace, a quote, a scalar, blanks, or any other
# single character (punctuation, a backslash, a line break).
_PART = re.compile(
    rf"(?P<marker>{MARKER})"
    r"|(?P<open>[\[{])"
    r"|(?P<close>[\]}])"
    r"|(?P<quote>\\[\"']|[\"'`])"
    rf"|(?P<scalar>[^{BLANKS}\n\[\]{{}}(),:;=\"'`\\]++)"
    rf"|(?P<blank>{BLANK}++)"
    r"|(?P<other>.)",
    re.DOTALL,
)
_KEY_SEPARATOR = re.compile(rf"{BLANK}*+(?:=>|[:=])")
_CLOSES = {"]": "[", "}": "{"}


def _is_key(text: str, name: str, end: int, opened: list[str]) -> bool:
    """Whether the string that ends at `end` is an inner key to keep.

    Only directly inside an object, only before a separator, and only if it reads as the name
    of a field. Nothing in a list is a key, and a string that is not a known name may be the
    secret itself, used as a key (`{"<key>": "service"}`), so it goes.
    """
    return (
        bool(opened)
        and opened[-1] == "{"
        and _KEY_SEPARATOR.match(text, end) is not None
        and is_field_name(name)
    )


def redact_container(text: str, start: int) -> tuple[int, str]:
    """Redact every scalar in the object or list that opens at `start`.

    Returns where the container ends and what replaces it. A container that never closes is
    redacted to the end of the text: the event may have been cut, and what follows the bracket
    is more likely the rest of the value than something else.
    """
    pieces: list[str] = []
    opened: list[str] = []
    position = start
    while position < len(text):
        part = _PART.match(text, position)
        if part is None:  # pragma: no cover -- the last alternative matches any character
            break
        kind, piece, position = part.lastgroup, part.group(), part.end()
        if kind == "open":
            opened.append(piece)
        elif kind == "close":
            # A close of the other kind closes nothing: `[x} y]` is one list.
            if _CLOSES[piece] == opened[-1]:
                opened.pop()
        elif kind == "quote":
            quoted = read_quoted(text, part.start())
            if quoted is not None:
                position = quoted.end
                content = text[quoted.content_start : quoted.content_end]
                piece = text[quoted.start : quoted.end]
                if content and not _is_key(text, content, position, opened):
                    piece = f"{quoted.opening}{REDACTED}{quoted.closing}"
        elif kind == "scalar" and not _is_key(text, piece, position, opened):
            piece = REDACTED
        pieces.append(piece)
        if not opened:
            break
    return position, "".join(pieces)


# --- YAML blocks ---------------------------------------------------------------------------------

# A block scalar's indicator: `|`, `>`, with chomping and indentation marks.
BLOCK_INDICATOR = re.compile(r"[|>][0-9]?[+-]?[0-9]?", re.ASCII)
_INDENT = re.compile(r"[ \t]*+")
_DASHES = re.compile(r"(?:-[ \t]++)*+")
# A line of a mapping: a key, then a colon, then a blank or the end of the line.
_MAPPING_KEY = re.compile(r"(\"[^\"\n]*+\"|'[^'\n]*+'|[^\s:\"'#][^\s:]*+)[ \t]*+:(?=[ \t]|$)", re.M)


def line_indent(text: str, position: int) -> int:
    """The indentation of the line that `position` is on."""
    line_start = text.rfind("\n", 0, position) + 1
    return end_of(_INDENT, text, line_start) - line_start


def key_starts_line(text: str, key_start: int) -> bool:
    """Whether a key is the first thing on its line, after any list dashes and its quote.

    A key in the middle of a line (`could not read token:`) is the end of a sentence, and the
    indented lines after it a stack trace, not its value.
    """
    line_start = text.rfind("\n", 0, key_start) + 1
    before_key = end_of(_DASHES, text, end_of(_INDENT, text, line_start))
    return before_key + len(quote_at(text, before_key)) == key_start


def _block_line(line: str, scalar: bool) -> str:
    """One line of a block, without its indentation, with its values redacted."""
    if scalar:
        return REDACTED
    lead = end_of(_DASHES, line, 0)
    key = _MAPPING_KEY.match(line, lead)
    if key is None:
        return line[:lead] + REDACTED if line[lead:] else line
    name = key.group(1)
    bare_name = name[1:-1] if name[0] in "\"'" else name
    value_start = key.end()
    while value_start < len(line) and is_blank(line[value_start]):
        value_start += 1
    kept_key = line[lead : key.end()] if is_field_name(bare_name) else f"{REDACTED}:"
    value = line[value_start:]
    if not value:
        return line[:lead] + kept_key
    return f"{line[:lead]}{kept_key}{line[key.end() : value_start]}{REDACTED}"


def redact_block(text: str, start: int, key_indent: int, scalar: bool) -> tuple[int, str]:
    """Redact the YAML block under a key, which starts on the line at `start`.

    A block scalar (`password: |`) is every following line indented at least as far as its
    first, which must be indented further than the key. A mapping or a list is every line
    indented further than the key, and list items at the key's own indentation. Blank lines
    inside either are kept as they are. Returns where the block ends and what replaces it.
    """
    pieces: list[str] = []
    position, block_indent, in_block = start, key_indent + 1, False
    while position < len(text):
        indent_end = end_of(_INDENT, text, position)
        line_end = end_of(TO_LINE_END, text, indent_end)
        indent = indent_end - position
        if indent_end < line_end:
            item = indent == key_indent and not scalar and text.startswith("- ", indent_end)
            if indent < block_indent and not item:
                break
            if scalar and not in_block:
                block_indent = indent
            in_block = True
            line = _block_line(text[indent_end:line_end], scalar)
            pieces.append(text[position:indent_end] + line)
        else:
            pieces.append(text[position:line_end])
        if line_end >= len(text):
            return line_end, "\n".join(pieces)
        position = line_end + 1
    # The line that ended the block is not part of it, and neither is the break before it.
    return max(position - 1, start), "\n".join(pieces)


# --- cookies -------------------------------------------------------------------------------------

# A cookie's name. `&` is allowed in a token but never seen in a name, and keeping it out stops
# `cookie=abc&x=1` in a query string being read as a cookie named `abc&x`.
_COOKIE_NAME = re.compile(r"[!#$%'*+.^_`|~0-9A-Za-z-]+", re.ASCII)
# How a value starts, as opposed to what follows a bare value that ended in `=`.
_COOKIE_VALUE = re.compile(r"[A-Za-z0-9]", re.ASCII)
_COOKIE_ATTRIBUTES = frozenset(
    {"path", "domain", "expires", "max-age", "samesite", "priority", "version", "comment"}
)
_COOKIE_FLAGS = frozenset({"secure", "httponly", "partitioned"})
# What an attribute's value is made of: a path, a host, a number, a date. With a quote, an
# equals sign or a colon that is not in a time of day, it may hold a pair, and goes.
_ATTRIBUTE_VALUE = re.compile(r"(?:[^=:\"'`]|(?<=[0-9]):(?=[0-9]))*+", re.ASCII)


def redact_cookies(value: str, attributes: bool = True) -> str:
    """Redact each cookie's value in a `Cookie` or `Set-Cookie` header's value.

    Only a `Set-Cookie` header has attributes (`Path=/`): in a request's `Cookie` header a
    cookie called `path` is a cookie.

    A name is kept only where a value follows it directly. Base64 ends in `=`, so a segment
    whose `=` is followed by nothing, by more padding or by punctuation is a bare value that
    was taken for a name, and goes whole.
    """
    segments = []
    for segment in value.split(";"):
        body = segment.strip(" \t")
        if not body or is_marked(body) or lower_ascii(body) in _COOKIE_FLAGS:
            segments.append(segment)
            continue
        lead = segment[: len(segment) - len(segment.lstrip(" \t"))]
        trail = segment[len(segment.rstrip(" \t")) :]
        name, _, cookie = body.partition("=")
        if is_marked(cookie) or (
            attributes
            and lower_ascii(name) in _COOKIE_ATTRIBUTES
            and cookie
            and _ATTRIBUTE_VALUE.fullmatch(cookie)
        ):
            segments.append(segment)
        elif _COOKIE_NAME.fullmatch(name) and _COOKIE_VALUE.match(cookie):
            segments.append(f"{lead}{name}={REDACTED}{trail}")
        else:
            segments.append(f"{lead}{REDACTED}{trail}")
    return ";".join(segments)
