"""The marker, and how every rule reads blanks, bare values and quoted strings."""

import re
from collections.abc import Callable
from typing import NamedTuple

REDACTED = "[redacted]"

# Space inside a line: every character `str.isspace` accepts but the line break. Spelt out so
# that patterns compiled ASCII-only, as anything that folds case must be, still see a no-break
# space as a blank.
_ASCII_BLANKS = r" \t\x0b\x0c\r\x1c-\x1f"
BLANKS = _ASCII_BLANKS + r"\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
BLANK = f"[{BLANKS}]"
QUOTES = "\"'`"

# Unicode's Default_Ignorable_Code_Point, which `unicodedata` does not expose: characters drawn as
# nothing, many of them not format characters (fillers, variation selectors, unassigned ones). Not
# used by the rules here, which read text as it was logged; kept here for every stage that must
# read text as it would be seen.
IGNORABLE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)

# What a key is written in: `db.password`, `X-Api-Key`, `config[password]`.
KEY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-[]")

MARKER = re.escape(REDACTED)
# A bare value ends at white space or at the punctuation that ends a value in a query string, a
# list, a call or an object, and before an escaped quote, which closes the string it is in. A
# marker from an earlier rule is part of the value it sits in, so that `postgres://[redacted]@db`
# and `x[redacted]` are read whole, not cut at the marker's `]`.
BARE_VALUE = re.compile(rf"(?:{MARKER}|\\(?![\"'])|[^{BLANKS}\n&,;)}}\]\"'`\\])*+")
# A bare value after a sensitive key, and a credential after a scheme word, run to the next
# white space whatever punctuation they hold: a password may start with `)` or hold a comma,
# and losing the readable neighbour in `password=x,user=y` costs less than half a password.
WORD = re.compile(rf"[^{BLANKS}\n]*+")
# What may end a word of a sentence, or close what the word stands in, without being part of it.
_WORD_END = ".,;:!?)]}\"'`"
BLANK_RUN = re.compile(rf"{BLANK}*+")
TO_LINE_END = re.compile(r"[^\n]*+")
_MARKERS = re.compile(rf"(?:{MARKER})++")

_QUOTED = {
    '"': re.compile(r'"((?:[^"\\\n]|\\.)*+)("?)'),
    "'": re.compile(r"'((?:[^'\\\n]|\\.)*+)('?)"),
    "`": re.compile(r"`([^`\n]*+)(`?)"),
    # Inside a string that holds a structure: `{\"password\":\"x\"}`, `{\'password\': \'x\'}`.
    '\\"': re.compile(r'\\"((?:[^"\\\n]|\\\\\\"|\\[^"\n])*+)(\\"|)'),
    "\\'": re.compile(r"\\'((?:[^'\\\n]|\\\\\\'|\\[^'\n])*+)(\\'|)"),
}


class Edit(NamedTuple):
    """Replace `text[start:end]` with `replacement`."""

    start: int
    end: int
    replacement: str


class Quoted(NamedTuple):
    """A quoted string: where it and its content start and end, and its quotes."""

    start: int
    end: int
    content_start: int
    content_end: int
    opening: str
    closing: str


def end_of(pattern: re.Pattern[str], text: str, start: int) -> int:
    """Where a pattern that can match nothing stops, from `start`."""
    found = pattern.match(text, start)
    return start if found is None else found.end()


def skip_blanks(text: str, start: int) -> int:
    return end_of(BLANK_RUN, text, start)


def is_blank(character: str) -> bool:
    return character != "\n" and character.isspace()


def lower_ascii(word: str) -> str:
    """The word in lower case if it is ASCII, and otherwise nothing.

    Unicode case folding turns the Kelvin sign into `k` and a long s into `s`, which would let
    a look-alike pass for a word on one of the lists.
    """
    return word.lower() if word.isascii() else ""


def is_marked(value: str) -> bool:
    """Whether a value is nothing but markers, and so has been redacted already."""
    return _MARKERS.fullmatch(value) is not None


def plain(word: str) -> str:
    """A word of a sentence without the punctuation and closing marks after it."""
    return word.rstrip(_WORD_END)


def quote_at(text: str, start: int) -> str:
    """The quote that opens at `start`, which may be an escaped one, or nothing."""
    if text.startswith(('\\"', "\\'"), start):
        return text[start : start + 2]
    first = text[start : start + 1]
    return first if first and first in QUOTES else ""


def read_quoted(text: str, start: int) -> Quoted | None:
    """Read the quoted string that opens at `start`.

    A triple quote runs to the next one, across lines, or to the end of the text. Otherwise
    the string ends at its closing quote or at the end of the line, and a string that directly
    follows the closing quote is part of the same value: `'it''s'` is one SQL string and
    `"a""b"` one CSV field, and reading them as two would leave half of a secret behind.
    """
    quote = quote_at(text, start)
    if not quote:
        return None
    if len(quote) == 1 and quote != "`" and text.startswith(quote * 3, start):
        close = text.find(quote * 3, start + 3)
        if close < 0:
            return Quoted(start, len(text), start + 3, len(text), quote * 3, "")
        return Quoted(start, close + 3, start + 3, close, quote * 3, quote * 3)
    pattern = _QUOTED[quote]
    end, closing = start, quote
    while closing and text.startswith(quote, end):
        found = pattern.match(text, end)
        if found is None:  # pragma: no cover -- the pattern matches wherever its quote opens
            break
        end, closing = found.end(), found.group(2)
    return Quoted(start, end, start + len(quote), end - len(closing), quote, closing)


def apply(text: str, edits: list[Edit]) -> str:
    """The text with each edit made; the edits are in order and do not overlap."""
    if not edits:
        return text
    pieces: list[str] = []
    copied = 0
    for start, end, replacement in edits:
        pieces.append(text[copied:start])
        pieces.append(replacement)
        copied = end
    pieces.append(text[copied:])
    return "".join(pieces)


def sub_declining(
    pattern: re.Pattern[str], text: str, replace: Callable[[re.Match[str]], str | None]
) -> str:
    """Like `pattern.sub`, but a match that is declined gives back all but its first group.

    In `--verbose -password x` the value of the first flag is the second flag, which a plain
    `sub` would already have stepped over.
    """
    pieces: list[str] = []
    copied = position = 0
    while (found := pattern.search(text, position)) is not None:
        replacement = replace(found)
        if replacement is None:
            position = found.end(1)
            continue
        pieces.append(text[copied : found.start()])
        pieces.append(replacement)
        copied = position = found.end()
    pieces.append(text[copied:])
    return "".join(pieces)
