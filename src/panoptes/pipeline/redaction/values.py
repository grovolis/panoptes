"""A value that its own syntax delimits: a quoted string, with or without a prefix, or a container.

Shared by every rule that has found where a secret value starts and has to say where it ends.
"""

import re
from collections.abc import Callable

from panoptes.pipeline.redaction.containers import redact_container
from panoptes.pipeline.redaction.text import (
    BARE_VALUE,
    BLANK,
    KEY_CHARS,
    QUOTES,
    REDACTED,
    WORD,
    Edit,
    end_of,
    is_blank,
    is_marked,
    lower_ascii,
    plain,
    quote_at,
    read_quoted,
    skip_blanks,
)
from panoptes.pipeline.redaction.words import NOT_SENSITIVE, classify, is_null, is_ordinary

# Where a value ended, and the edits that redact it.
Redaction = tuple[int, list[Edit]]

# What stands before a quoted value without being part of it: a string prefix (`b'x'`) or the
# name of a wrapper (`Some("x")`, `SecretStr('x')`).
# The quote that closes a key, and the separator after it.
_AFTER_QUOTED_KEY = re.compile(rf"\\?[\"'`]{BLANK}*+(?:=>|:=|=(?!=)|:(?![:/])){BLANK}*+")
# A separator with a blank before it, after a key that ends a value: `x,password = y`.
_SPACED_SEPARATOR = re.compile(rf"{BLANK}++(?:=>|:=|=(?!=)|:(?![:/])){BLANK}*+")
# The words after which the next word is a credential, glued to a value as in `x,Bearer y`.
_SCHEMES = ("bearer", "basic")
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


def separator_at_end(text: str, start: int, end: int) -> int:
    """Where the separator that `text[start:end]` ends in starts, or `end` if there is none."""
    if end - start >= 2 and text[end - 2 : end] in ("=>", ":="):
        return end - 2
    return end - 1 if end > start and text[end - 1] in "=:" else end


def _key_before(text: str, start: int, key_end: int) -> str:
    """The key characters that end at `key_end`, none before `start`."""
    key_start = key_end
    while key_start > start and text[key_start - 1] in KEY_CHARS:
        key_start -= 1
    return text[key_start:key_end]


def _is_sensitive_key(text: str, start: int, key_end: int) -> bool:
    """Whether the key characters that end at `key_end`, none before `start`, name a secret."""
    return classify(_key_before(text, start, key_end)).kind != NOT_SENSITIVE


def _announces_a_value(text: str, start: int, end: int) -> bool:
    """Whether `text[start:end]` ends in a word whose value is the next word, after a blank.

    A scheme word (`x,Bearer y`) or a sensitive flag (`x --password y`): the rule that would
    have read them never sees them, since they are part of a value it has already redacted.
    """
    if not is_blank(text[end : end + 1]):
        return False
    key = _key_before(text, start, end)
    return _ends_in_scheme(key) or (key.startswith("-") and classify(key).kind != NOT_SENSITIVE)


def _ends_in_scheme(key: str) -> bool:
    return lower_ascii(key[-6:]).endswith(_SCHEMES)


def _named_value(text: str, start: int, end: int) -> int | None:
    """Where the value starts of a sensitive key that `text[start:end]` ends in, if it does.

    Either the separator is in it too (`x,token:`), or the key is all that runs on from a
    closing quote and its own quote and separator follow: in `"x, "token":"y"` the first
    string was never closed, and the quote that opens the key closes it. Or the separator
    follows after a blank (`x,token = y`), or what it ends in announces a value of its own.
    """
    key_end = separator_at_end(text, start, end)
    if key_end < end:
        if key_end > start and text[key_end - 1] in QUOTES:
            key_end -= 1
        return skip_blanks(text, end) if _is_sensitive_key(text, start, key_end) else None
    separator = _AFTER_QUOTED_KEY.match(text, end)
    if separator is not None and _is_sensitive_key(text, start, end):
        return separator.end()
    separator = _SPACED_SEPARATOR.match(text, end)
    if separator is not None:
        # The key may be quoted: `x,"password" = y`.
        key_end = end - 1 if end > start and text[end - 1] in QUOTES else end
        key = _key_before(text, start, key_end)
        if classify(key).kind != NOT_SENSITIVE or _ends_in_scheme(key):
            return separator.end()
    return skip_blanks(text, end) if _announces_a_value(text, start, end) else None


def and_what_it_names(text: str, start: int, redaction: Redaction) -> Redaction:
    """Add to the redaction of the value at `start` the value of a key that it ends in.

    A value that runs to the next blank may end in the key and separator of another pair
    (`-px,token: y`). They go with it, so no later rule can tell that `y` is a value: it goes
    here, with the ordinary words before it, as after any key that is not in a sentence. The
    pair rule does not use this: it reads such a separator again, as a pair.
    """
    end, edits = redaction[0], list(redaction[1])
    while (named := _named_value(text, start, end)) is not None:
        end = named
        while True:
            start = skip_blanks(text, end)
            delimited = delimited_value(text, start)
            if delimited is not None:
                end = delimited[0]
                edits += delimited[1]
                break
            end = end_of(WORD, text, start)
            if end == start or is_marked(text[start:end]):
                return end, edits
            edits.append(Edit(start, end, REDACTED))
            if not is_ordinary(plain(text[start:end])):
                break
    return end, edits


def one_value(text: str, start: int) -> Redaction:
    """Redact the one value at `start`: a delimited one, or a bare one, to the next blank."""
    delimited = delimited_value(text, start)
    if delimited is not None:
        return and_what_it_names(text, start, delimited)
    end = end_of(WORD, text, start)
    if end == start or is_marked(text[start:end]):
        return end, []
    return and_what_it_names(text, start, (end, [Edit(start, end, REDACTED)]))
