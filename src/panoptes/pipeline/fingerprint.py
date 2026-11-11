"""Reduce an event to a template, the shape of its text with the parts that vary masked, and a
fingerprint, the identity of a problem on one stream.

The text is already redacted. Too loose a template merges different problems and too strict a
one splits a problem into many, so the masks are listed in order and each has a test in the
corpus. Only the first and the last line of an event take part, each cut to a fixed length
before anything is matched, so the cost of an event does not depend on its size. Every pattern
is linear in the text it reads: no repetition is nested in another, and a pattern that scans a
run of characters can start only at the beginning of that run.
"""

import hashlib
import ipaddress
import re
from collections.abc import Callable

from panoptes.pipeline.redact import REDACTED

_MAX_LENGTH = 300
_LINE_LIMIT = 4096
# Masking can make a new match of what it leaves (`'a'5` is not a string, but `'a'<n>` is), so a
# template is masked until it stops changing. It does within a few passes; the limit is
# only a guarantee that the loop ends.
_MAX_PASSES = 8
_SEPARATOR = " | "

_ASCII = re.ASCII
_ASCII_I = re.ASCII | re.IGNORECASE

# --- timestamps --------------------------------------------------------------------------------

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_WEEKDAY = r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+)?"
_CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d:[0-5]\d(?:[.,]\d+)?(?:\s?[ap]m\b)?"
_ISO_CLOCK = r"\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?"
_ZONE = r"(?:z\b|\s?(?:utc|gmt)\b|\s?[+-]\d{2}:?\d{2}\b)?"
_TIMESTAMP = re.compile(
    r"(?<![\w:.])(?:"
    # 2026-01-02, 2026-01-02T03:04:05.123Z, 2026/01/02 03:04:05 (a date alone is one too)
    rf"\d{{4}}[-/]\d{{2}}[-/]\d{{2}}(?:[t ]{_ISO_CLOCK}{_ZONE})?"
    # 20260102T030405Z
    r"|\d{8}t\d{6}(?:[.,]\d+)?z?"
    # 02/Jan/2026:03:04:05 +0000
    rf"|\d{{1,2}}/{_MONTH}/\d{{4}}:{_CLOCK}{_ZONE}"
    # Fri, 02 Jan 2026 03:04:05 GMT
    rf"|{_WEEKDAY}\d{{1,2}}[ ,-]+{_MONTH}[ ,-]+\d{{4}}(?:[t ,]+{_CLOCK}{_ZONE})?"
    # Jan  2 03:04:05, Fri Jan  2 03:04:05 2026, Jan 2, 2026; a month and a day alone is a word
    rf"|{_WEEKDAY}{_MONTH}\.?\s+\d{{1,2}}(?:,?\s+\d{{4}}|\s+{_CLOCK}{_ZONE}(?:\s+\d{{4}})?)"
    # 12/31/2026, 31-12-2026
    rf"|\d{{2}}[/-]\d{{2}}[/-]\d{{4}}(?:[t ,]+{_CLOCK})?"
    # 03:04:05.123, a clock time with no date
    rf"|{_CLOCK}{_ZONE}"
    r")(?!\w|:\d)",
    _ASCII_I,
)

# --- identifiers -------------------------------------------------------------------------------

_UUID = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    _ASCII_I,
)
# The look-behind lets a match start only at the beginning of a run of address characters, so a
# long run with no `@` in it is read once rather than from every position.
_EMAIL = re.compile(
    r"(?<![\w.+%-])[\w.+%-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+",
    _ASCII_I,
)
# Six bytes, or eight for the identifier of a Zigbee device.
_MAC = re.compile(
    r"(?<![\w:-])(?:[0-9a-f]{2}[:-]){5,7}[0-9a-f]{2}(?![\w-]|:[0-9a-f])",
    _ASCII_I,
)

_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4_ADDRESS = rf"{_OCTET}(?:\.{_OCTET}){{3}}"
_IPV4 = re.compile(
    rf"(?<![\w.]){_IPV4_ADDRESS}(?:/\d{{1,2}})?(?::\d{{1,5}})?(?!\w|\.\d)",
    _ASCII,
)
# What can be an IPv6 address; `ipaddress` decides whether it is one. A bare address may end in
# a colon, because `fe80::1: refused` is common, and the replacement hands it back. A bracketed
# one may carry a port, and is closed by its bracket, so what follows it is free.
_IPV6_ADDRESS = (
    rf"(?:[0-9a-f]{{0,4}}:){{2,7}}(?:{_IPV4_ADDRESS}|[0-9a-f]{{1,4}})?(?:%[\w.-]{{1,32}})?"
)
_IPV6 = re.compile(
    rf"(?<![\w:.])(?:\[({_IPV6_ADDRESS})\](?::\d{{1,5}})?(?!\w)|({_IPV6_ADDRESS})(?![\w:]|\.\d))",
    _ASCII_I,
)

# A hexadecimal number, or a run of eight or more that has a digit, so that it is not a word
# (`deadbeef`), and a letter, so that it is not a decimal number: a size of seven digits and
# one of eight are the same shape.
_HEX = re.compile(
    r"(?<!\w)(?:0x[0-9a-f]+|(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,})(?!\w)",
    _ASCII_I,
)

# --- strings, queries and numbers --------------------------------------------------------------

# An apostrophe inside a word is not a quote, so a single quote opens only where a word could
# start and closes only where one could end. A backslash escapes the next character; the two
# alternatives of the repetition start with different characters, so it is read once.
_QUOTED = re.compile(
    r"\"(?:[^\"\\]|\\.)*\"|(?<!\w)'(?:[^'\\]|\\.)*'(?!\w)",
    _ASCII,
)
# A question mark followed by a name and an equals sign, which is what makes it a query string
# and not the end of a question. The key class has no `<`, so `?<q>` is not one.
_QUERY = re.compile(r"\?(?=[\w%.\[\]-]+=)[^\s\"')]*", _ASCII)
# A number with the unit glued to it (`12ms`, `3.5GB`, `91%`), and whatever else makes up the
# word it starts: taking `1a000` whole, not `1a` and then a `000` after a letter, is what lets
# one pass reach the same result as two. Digits after a letter belong to a name (`sda1`, `utf8`,
# `zigbee2mqtt`, `http2`), so they stay, all of them: the look-behind also refuses a digit, or
# `sda12` would lose its `2`. After an underscore a number is a number (`SyncWorker_3`).
_NUMBER = re.compile(r"(?<![A-Za-z\d])\d[\w%]*(?:\.\d[\w%]*)*", _ASCII)


def _ipv6(found: re.Match[str]) -> str:
    bracketed = found.group(1) is not None
    candidate = (found.group(1) if bracketed else found.group(2)).partition("%")[0]
    trailing = ""
    if not bracketed and candidate.endswith(":") and not candidate.endswith("::"):
        candidate = candidate[:-1]
        trailing = ":"
    try:
        ipaddress.IPv6Address(candidate)
    except ValueError:
        return found.group(0)
    # A bare `::` is punctuation in prose; only in brackets, where Go prints the wildcard, is it
    # an address.
    if not bracketed and candidate.strip(":") == "":
        return found.group(0)
    return "<ip>" + trailing


# What a log says about itself is worth keeping: the message of a JSON or logfmt line, and the
# argument of an exception that was printed. Any other quoted string is a value.
_MESSAGE_KEYS = frozenset(
    [
        "msg",
        "message",
        "error",
        "err",
        "level",
        "lvl",
        "severity",
        "event",
        "reason",
        "status",
        "description",
        "detail",
    ]
)
_CONTEXT = 64
_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_EXCEPTIONS = ("Error", "Exception", "Warning")
# Quotes inside a kept string are values again. In JSON they are escaped, in a repr they are the
# other kind of quote.
_NESTED = re.compile(
    r"\\\"(?:[^\"\\]|\\[^\"])*\\\"|\"(?:[^\"\\]|\\.)*\"|(?<!\w)'(?:[^'\\]|\\.)*'(?!\w)",
    _ASCII,
)


def _follows_message_key(text: str, start: int) -> bool:
    head = text[max(0, start - _CONTEXT) : start].rstrip()
    if not head or head[-1] not in ":=":
        return False
    head = head[:-1].rstrip().removesuffix('"')
    word = len(head)
    while word and head[word - 1] in _LETTERS:
        word -= 1
    # `error_message` and `x.msg` are other keys.
    if word and (head[word - 1].isalnum() or head[word - 1] in "_.-"):
        return False
    return head[word:].lower() in _MESSAGE_KEYS


def _is_message_key(found: re.Match[str]) -> bool:
    # A key stays as it is, or the next pass would no longer see what its value follows.
    inner = found.group(0)[1:-1]
    rest = found.string[found.end() : found.end() + _CONTEXT].lstrip()
    return inner.lower() in _MESSAGE_KEYS and rest.startswith(":")


def _exception_argument(text: str, start: int) -> bool:
    head = text[max(0, start - _CONTEXT) : start]
    opening = head.rfind("(")
    if opening < 0 or any(character in head[opening + 1 :] for character in "\"')"):
        return False
    return head[:opening].endswith(_EXCEPTIONS)


def _quoted(found: re.Match[str]) -> str:
    whole = found.group(0)
    inner = whole[1:-1]
    # Redaction has said all there is to say about what it replaced.
    if inner == REDACTED or _is_message_key(found):
        return whole
    if _follows_message_key(found.string, found.start()) or _exception_argument(
        found.string, found.start()
    ):
        return whole[0] + _NESTED.sub("<str>", inner) + whole[-1]
    return "<str>"


# The order is part of the behaviour: a time is taken before the numbers in it, an address
# before its port, and so on down to a bare number.
_MASKS: tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = (
    (_TIMESTAMP, "<ts>"),
    (_UUID, "<uuid>"),
    (_EMAIL, "<email>"),
    (_MAC, "<mac>"),
    (_IPV6, _ipv6),
    (_IPV4, "<ip>"),
    (_HEX, "<hex>"),
    (_QUOTED, _quoted),
    (_QUERY, "?<q>"),
    (_NUMBER, "<n>"),
)


def _mask(line: str) -> str:
    for pattern, replacement in _MASKS:
        line = pattern.sub(replacement, line)
    return line


def _reduce(shape: str) -> str:
    return " ".join(_mask(shape).split())[:_MAX_LENGTH].rstrip()


def template(text: str) -> str:
    body = text.strip()
    first, newline, rest = body.partition("\n")
    shape = first[:_LINE_LIMIT]
    if newline:
        shape += _SEPARATOR + rest.rpartition("\n")[2][:_LINE_LIMIT]
    for _ in range(_MAX_PASSES):
        reduced = _reduce(shape)
        if reduced == shape:
            return shape
        shape = reduced
    return shape


def fingerprint(source_id: int, stream_key: str, template: str) -> str:
    joined = "\x1f".join((str(source_id), stream_key, template))
    # A lone surrogate cannot be encoded; it should still have a fingerprint.
    return hashlib.sha256(joined.encode("utf-8", errors="replace")).hexdigest()[:32]
