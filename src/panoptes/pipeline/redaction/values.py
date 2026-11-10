"""A value that its own syntax delimits: a quoted string, with or without a prefix, or a container.

Shared by every rule that has found where a secret value starts and has to say where it ends.
"""

import re
from collections.abc import Callable

from panoptes.pipeline.redaction.containers import redact_container
from panoptes.pipeline.redaction.text import (
    BARE_VALUE,
    QUOTES,
    REDACTED,
    WORD,
    Edit,
    end_of,
    is_blank,
    is_marked,
    quote_at,
    read_quoted,
)
from panoptes.pipeline.redaction.words import is_null

# Where a value ended, and the edits that redact it.
Redaction = tuple[int, list[Edit]]

# What stands before a quoted value without being part of it: a string prefix (`b'x'`) or the
# name of a wrapper (`Some("x")`, `SecretStr('x')`).
_PREFIX = re.compile(r"(?:[bBrRuUfF]{1,2}|[A-Za-z_][\w.:]{0,63}\()(?=[\"'])", re.ASCII)


def after_quoted(text: str, end: int) -> Redaction:
    """Redact what runs on from a closing quote with no break: `"abc"def` is one value."""
    if text.startswith((">", "/>"), end):
        return end, []  # the end of a tag that the string is an attribute of
    bare_end = end_of(BARE_VALUE, text, end)
    if bare_end == end or is_marked(text[end:bare_end]):
        return bare_end, []
    return bare_end, [Edit(end, bare_end, REDACTED)]


def quoted_value(text: str, start: int) -> Redaction:
    """Redact the inside of the quoted string at `start`, unless it is empty or says `null`."""
    quoted = read_quoted(text, start)
    if quoted is None:  # pragma: no cover -- only called where a quote opens
        return start, []
    end, trailing = after_quoted(text, quoted.end)
    content = text[quoted.content_start : quoted.content_end]
    if not content or is_marked(content) or is_null(content):
        return end, trailing
    return end, [Edit(quoted.content_start, quoted.content_end, REDACTED), *trailing]


def _prefixed_value(
    text: str, start: int, prefix_end: int, read: Callable[[str, int], Redaction]
) -> Redaction:
    """A quoted value with a prefix before it: `b'x'`, `Some("x")`.

    The prefix is kept where the string closes and the value ends there. Anywhere else the
    prefix may be the start of a bare value that only happens to touch a quote, so it goes too.
    """
    end, edits = read(text, prefix_end)
    after = text[end : end + 1]
    closed = end > prefix_end + 1 and text[end - 1] in QUOTES
    if text[prefix_end - 1] == "(":
        ends = after == ")"
    else:
        ends = not after or after in ",;)}]\n" or is_blank(after)
    if closed and ends:
        return end, edits
    return end, [Edit(start, prefix_end, REDACTED), *edits]


def delimited_value(
    text: str, start: int, read: Callable[[str, int], Redaction] = quoted_value
) -> Redaction | None:
    """Redact the value at `start` if its own syntax delimits it; nothing if it is bare.

    `read` redacts a quoted string, for the rules that keep part of one.
    """
    if quote_at(text, start):
        return read(text, start)
    prefix = _PREFIX.match(text, start)
    if prefix is not None:
        return _prefixed_value(text, start, prefix.end(), read)
    if text[start : start + 1] in ("{", "[") and not text.startswith(REDACTED, start):
        end, replacement = redact_container(text, start)
        return end, [Edit(start, end, replacement)]
    return None


def one_value(text: str, start: int) -> Redaction:
    """Redact the one value at `start`: a delimited one, or a bare one, to the next blank."""
    delimited = delimited_value(text, start)
    if delimited is not None:
        return delimited
    end = end_of(WORD, text, start)
    if end == start or is_marked(text[start:end]):
        return end, []
    return end, [Edit(start, end, REDACTED)]
