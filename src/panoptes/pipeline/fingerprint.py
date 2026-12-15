"""Reduce an event to a template, the shape of its text with the parts that vary masked, and a
fingerprint, the identity of a problem on one stream.

The text is already redacted. Too loose a template merges different problems and too strict a
one splits a problem into many, so the masks are listed in order and each has a test in the
corpus. Only the first and the last line of an event take part (the last being the last that is
not a stack frame, so that a trace is told by its cause), each cut to a fixed length
before anything is matched, so the cost of an event does not depend on its size. Every pattern
is linear in the text it reads: no repetition is nested in another, a pattern that scans a run
of characters can start only at the beginning of that run, and a quote that follows a backslash
is an escape, which never opens a string, so that no opening quote scans to the end of the line
for a closing one that is not there. `test_a_hostile_event_costs_no_more_than_an_ordinary_one`
holds each pattern to that.
"""

import hashlib
import ipaddress
import json
import re
from collections.abc import Callable
from itertools import pairwise

from panoptes.pipeline.redact import REDACTED

_MAX_LENGTH = 300
_LINE_LIMIT = 4096
# Masking can make a new match of what it leaves (`'a'5` is not a string, but `'a'<n>` is), so a
# template is masked until it stops changing. Ordinary text settles in one or two passes and
# hostile text in up to seven; the limit only ends the loop and is well above that.
_MAX_PASSES = 16
_SEPARATOR = " | "
_LOGGER_LIMIT = 60
_ERROR_LIMIT = 300
_LEVEL_LIMIT = 20

_ASCII = re.ASCII
_ASCII_I = re.ASCII | re.IGNORECASE

# --- timestamps --------------------------------------------------------------------------------

# A month, whole or abbreviated, and nothing that merely starts like one (`decoders`).
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
)
_WEEKDAY = r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+)?"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d:[0-5]\d(?:[.,]\d+)?(?:\s?[ap]m\b)?"
# A space may stand for a leading zero of the hour (MariaDB writes `2026-01-02  3:04:05`).
_ISO_CLOCK = r"\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?"
_ZONE = r"(?:z\b|\s?(?:utc|gmt)\b|\s?[+-]\d{2}:?\d{2}\b)?"
_THEN_CLOCK = rf"(?:[t ,]+{_CLOCK}{_ZONE})?"
_YEAR = r"\d{4}"
_TIMESTAMP = re.compile(
    r"(?<![\w:.])(?:"
    # 2026-01-02, 2026-01-02T03:04:05.123Z, 2026/01/02 03:04:05, 2026-01-02  3:04:05 (a date
    # alone is one too)
    rf"\d{{4}}[-/]\d{{2}}[-/]\d{{2}}(?:(?:t|\s+){_ISO_CLOCK}{_ZONE})?"
    # 20260102T030405Z
    r"|\d{8}t\d{6}(?:[.,]\d+)?z?"
    # 02/Jan/2026:03:04:05 +0000
    rf"|\d{{1,2}}/{_MONTH}/\d{{4}}:{_CLOCK}{_ZONE}"
    # Fri, 02 Jan 2026 03:04:05 GMT, 2 January 2026, and Node-RED's 2 Jan 03:04:05 with no year
    rf"|{_WEEKDAY}{_DAY}[ ,-]+{_MONTH}(?:[ ,-]+{_YEAR}{_THEN_CLOCK}|\s+{_CLOCK}{_ZONE})"
    # Jan  2 03:04:05, Fri Jan  2 03:04:05 2026, Jan 2, 2026, January 2nd 2026; a month and a day
    # alone is a word
    rf"|{_WEEKDAY}{_MONTH}\.?\s+{_DAY}(?:,?\s+{_YEAR}{_THEN_CLOCK}|\s+{_CLOCK}{_ZONE}(?:\s+{_YEAR})?)"
    # 12/31/2026, 31-12-2026
    rf"|\d{{2}}[/-]\d{{2}}[/-]\d{{4}}(?:[t ,]+{_CLOCK})?"
    # klog: E0102 13:04:05.123456, the level and the day in one
    rf"|(?-i:[IWEF])[01]\d[0-3]\d\s+{_CLOCK}"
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

# A hexadecimal number, or a run of four or more that has a digit, so that it is not a word
# (`deadbeef`, `cafe`), and a letter, so that it is not a decimal number: a size of seven digits
# and one of eight are the same shape. Four, because controllers name an exchange by runs that
# short (`a1b2`), and one that starts with a letter would otherwise stay while one that starts
# with a digit became a number, so that every exchange made an issue of its own. An underscore
# bounds a run (`mqttjs_a1b2c3d4`), as it does a number.
_HEX = re.compile(
    r"(?<![A-Za-z0-9])(?:0x[0-9a-f]+|(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{4,})(?![A-Za-z0-9])",
    _ASCII_I,
)
# A run of hex letters alone is a word, unless it touches a mark that is neither ASCII nor part
# of a word: controllers write `@3:2•bcca⇵fade` for an exchange, and a word is not written so.
# Without the ASCII flag `\w` takes every letter, so `café` is still a word. The second
# alternative steps back through a run at most once, and starts only at the beginning of one.
_MARKED_HEX = re.compile(
    r"(?<=[^\w\s\x00-\x7f])[0-9a-f]{4,}(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])[0-9a-f]{4,}(?=[^\w\s\x00-\x7f])",
    re.IGNORECASE,
)
# A counter after a `#` (`#b8e`, `#eaca`), from three characters, as long as it has a hex letter:
# `#31` is a number, which `_NUMBER` takes.
_TAGGED_HEX = re.compile(r"(?<=#)(?=\d*[a-f])[0-9a-f]{3,}(?![A-Za-z0-9])", _ASCII_I)
# A run of letters and digits that is not hex but is made up, a session's or a client's
# identifier (`x7Kq9zP2`): its letters and digits change places at least `_ID_CHANGES` times. A
# name changes once or twice (`zigbee2mqtt`, `sha256sum`, `aarch64`) and stays. A run that starts
# with a digit is left to `_NUMBER`, which takes it whole. The look-aheads start only at the
# beginning of a run, so a run is read a bounded number of times.
_MIXED = re.compile(
    r"(?<![A-Za-z0-9])(?=[A-Za-z]+\d)[A-Za-z0-9]{6,}(?![A-Za-z0-9])",
    _ASCII,
)
_ID_CHANGES = 3


def _mixed(found: re.Match[str]) -> str:
    run = found.group(0)
    changes = sum(1 for a, b in pairwise(run) if a.isdigit() != b.isdigit())
    return "<id>" if changes >= _ID_CHANGES else run


# --- strings, queries and numbers --------------------------------------------------------------

# An apostrophe inside a word is not a quote, so a single quote opens only where a word could
# start and closes only where one could end. A backslash escapes the next character, and an
# escaped quote does not open a string: it is the quotes after a backslash that a string with no
# end would otherwise scan to the end of the line for, one after another.
_QUOTED = re.compile(
    r"(?<!\\)\"(?:[^\"\\]|\\.)*\"|(?<![\w\\])'(?:[^'\\]|\\.)*'(?!\w)",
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
_NUMBER = re.compile(r"(?<![A-Za-z\d])(?:v(?=\d+\.\d))?\d[A-Za-z\d%]*(?:\.\d[A-Za-z\d%]*)*", _ASCII)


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
    (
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
        "exception",
        "errormessage",
        "error_message",
        "error_msg",
        "@m",
        "@mt",
    )
)
_CONTEXT = 64
_KEY_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_@")
_EXCEPTIONS = ("Error", "Exception", "Warning")
# Quotes inside a kept string are values again. In JSON they are escaped, in a repr they are the
# other kind of quote.
_NESTED = re.compile(
    r"\\\"(?:[^\"\\]|\\[^\"])*\\\"|(?<!\\)\"(?:[^\"\\]|\\.)*\"|(?<![\w\\])'(?:[^'\\]|\\.)*'(?!\w)",
    _ASCII,
)


def _follows_message_key(text: str, start: int) -> bool:
    head = text[max(0, start - _CONTEXT) : start].rstrip()
    if not head or head[-1] not in ":=":
        return False
    head = head[:-1].rstrip().removesuffix('"')
    word = len(head)
    while word and head[word - 1] in _KEY_CHARACTERS:
        word -= 1
    # `x.msg` and `x1msg` belong to some other key.
    if word and (head[word - 1].isalnum() or head[word - 1] in ".-"):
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
    (_MARKED_HEX, "<hex>"),
    (_TAGGED_HEX, "<hex>"),
    (_MIXED, _mixed),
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


# The lines of a trace that say where, not what: a Java frame, a JavaScript frame, the count that
# ends a cause (Java's and Logback's), a Python frame and its carets, a Go frame, the line that
# says where a goroutine began, and Go's goroutine header; and the lines that end a crash
# banner, the status `go run` exits with, Node's version and where Node says an unhandled error
# was emitted. Telling traces apart by their last line only works if the last line is not one of
# these. A frame has to have a frame's shape, not only its first word: an `at` is a frame only
# before a qualified name and its parenthesis, or a source location, so that `at least 3 files`
# and `at noon (local time)` are sentences, and a Go function is qualified by its package, so
# that `retry(3)` is not one. The pattern is matched only at the start of a line and no
# alternative nests one repetition in another, so a line is read a bounded number of times.
_FRAME = re.compile(
    r"\s+at [\w$.<>/@-]++\("
    r"|\s+at (?:async |new )?[^\s(\[]++(?: \[as [^\]\n]++\])? "
    r"\((?:[^()\n]*:\d+(?::\d+)?|<anonymous>|native|index \d++)\)"
    r"|\s+at <anonymous>\s*$"
    r"|\s+at (?:async )?(?=[^\s(]*?[/.])[^\s(]*:\d+:\d+\s*$"
    r"|\s*\.\.\. \d+ (?:more|common frames omitted)"
    r"|\s+File \"[^\"]*\", line"
    r"|\s+[~^]+\s*$"
    r"|\s+\S+\.go:\d+"
    r"|\t?(?=[\w$*/\[\]().-]*?\.)(?:[\w$.*/\[\]-]|\(\*[\w$.\[\]-]++\))++\([^\n]*\)$"
    r"|panic\([^\n]*\)$"
    r"|created by (?=[^\s]*?\.)[\w$.*/\[\]()-]++(?: in goroutine \d++)?$"
    r"|goroutine \d+ \["
    r"|exit status \d+$"
    r"|Node\.js v\d"
    r"|Emitted '[^'\n]*+' event on ",
    _ASCII,
)
# How far back to look for a line that is not a frame.
_FRAME_LOOKBACK = 64


def _last_line(body: str, first_end: int) -> str | None:
    """The last line after the first, which ends at `first_end`, that is not a frame.

    None if there is no such line within the look-back. A pipeline event has at most 50 lines, so
    the look-back only matters to text that did not come from one. An object that Node prints
    after an error's frames, from the line that opens it to the `}` that closes it, is stepped
    over whole: its properties belong to the error the frames came from. A `}` that nothing
    opens is a line like any other.
    """
    end = len(body)
    closing: str | None = None
    for _ in range(_FRAME_LOOKBACK):
        newline = body.rfind("\n", first_end, end)
        line = body[newline + 1 : end]
        if closing is not None:
            if line.endswith("{"):
                closing = None
        elif line == "}":
            closing = line
        if closing is None and line and not line.isspace() and _FRAME.match(line) is None:
            return line[:_LINE_LIMIT]
        if newline == first_end:
            break
        end = newline
    return closing


# A structured line is told by what it says about itself, in these keys and in this order of
# preference. Every other key, nested objects above all, differs from one line to the next
# without being a different problem: a proxy's request and headers made one issue per variant.
_STRUCTURED_MESSAGE = ("msg", "message", "@m", "@mt", "event")
_STRUCTURED_LEVEL = ("level", "lvl", "severity", "@l")
_STRUCTURED_LOGGER = ("logger", "name", "component", "module")
_STRUCTURED_ERROR = ("error", "err", "exception")


# The redactor read the line as JSON text, escapes and all, and `json.loads` decodes them again:
# `\u003d` is `=`, `\/` is `/`, so a secret it could not recognise would come out whole in the
# title. Only `\"` and `\\` leave the text the redactor saw as it is, so a line with any other
# escape is not read decoded. Decoded fields must also hold nothing that cleaning removes from
# text: controls, surrogates and bidirectional controls.
_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\ud800-\udfff\u200e\u200f\u202a-\u202e\u2066-\u2069]")


class _Disguised(Exception):
    pass


def _clean(value: str) -> str:
    if _UNSAFE.search(value):
        raise _Disguised
    return value


def _text_of(fields: dict[str, object], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = fields.get(key)
        if isinstance(value, str) and value.strip():
            return _clean(value)
    return None


def _level_of(fields: dict[str, object]) -> str | None:
    for key in _STRUCTURED_LEVEL:
        value = fields.get(key)
        # A number (pino's `50`) is left out: masked, it would be `<n>` in every title.
        if isinstance(value, str) and value.strip():
            # `Error` and `error` are one problem.
            return _clean(value).lower()[:_LEVEL_LIMIT]
    return None


_DECODER = json.JSONDecoder()
_WHITESPACE = " \t\n\r"


def _skip_space(line: str, index: int) -> int:
    while index < len(line) and line[index] in _WHITESPACE:
        index += 1
    return index


def _leading_members(line: str) -> dict[str, object]:
    """The top-level members of a broken JSON object up to the first that cannot be read.

    Redaction runs on the raw line, and a secret in a nested string (`"uri":"/x?token=…"`) takes
    the redacted value to the next space, quote and all, so the line is no longer JSON. Loggers
    write the level, logger and message first and the request after them, so what comes before
    the damage is still the line's shape. Each value is decoded once from where the last ended.
    """
    fields: dict[str, object] = {}
    index = 1
    while True:
        index = _skip_space(line, index)
        if not line.startswith('"', index):
            return fields
        try:
            key, index = _DECODER.raw_decode(line, index)
            index = _skip_space(line, index)
            if not line.startswith(":", index):
                return fields
            value, index = _DECODER.raw_decode(line, _skip_space(line, index + 1))
        except ValueError, RecursionError:
            return fields
        index = _skip_space(line, index)
        if index >= len(line) or line[index] not in ",}":
            return fields
        fields[key] = value
        if line[index] == "}":
            return fields
        index += 1


def _structured(line: str) -> str | None:
    """The shape of a JSON log line before masking, or None if the line is not one.

    A line is structured when it is a JSON object of at most `_LINE_LIMIT` characters with a
    message in one of the message keys. The shape is the level and logger, a colon, the message,
    and the error if the line has one at its top level; whichever of level and logger is missing
    is left out, and the colon with them when there are neither. A line that is not whole JSON is
    read for its leading members (`_leading_members`). A line whose level, logger, message or
    error is not safe to read decoded is not structured.
    """
    line = line.strip()
    if not line.startswith("{") or len(line) > _LINE_LIMIT:
        return None
    if "\\" in line.replace("\\\\", "").replace('\\"', ""):
        return None
    try:
        fields = json.loads(line)
    except ValueError, RecursionError:
        fields = _leading_members(line)
    if not isinstance(fields, dict):
        return None
    try:
        message = _text_of(fields, _STRUCTURED_MESSAGE)
        if message is None:
            return None
        logger = _text_of(fields, _STRUCTURED_LOGGER)
        head = " ".join(
            part
            for part in (_level_of(fields), logger[:_LOGGER_LIMIT] if logger else None)
            if part is not None
        )
        shape = f"{head}: {message}" if head else message
        error = _text_of(fields, _STRUCTURED_ERROR)
    except _Disguised:
        return None
    if error is not None:
        shape += _SEPARATOR + error[:_ERROR_LIMIT]
    return shape


def template(text: str) -> str:
    body = text.rstrip().lstrip("\r\n")
    first, newline, _ = body.partition("\n")
    shape = _structured(first) or first[:_LINE_LIMIT]
    if newline:
        last = _last_line(body, len(first))
        if last is not None:
            shape += _SEPARATOR + last
        elif _FRAME.match(first) is not None:
            # An event of frames alone: they are all there is to tell it by.
            shape += _SEPARATOR + body[body.rfind("\n") + 1 :][:_LINE_LIMIT]
    for _ in range(_MAX_PASSES):
        reduced = _reduce(shape)
        if reduced == shape:
            return shape
        shape = reduced
    return shape


# A log's own time at the head of a line says when, not what: an issue is named without it. The
# bracket that opens with a time and goes on (`[<ts> INFO target] message`, as Rust's env_logger
# writes it) keeps the rest of its bracket.
_LEADING_TIMESTAMP = re.compile(r"(?:\[<ts>\]|\(<ts>\)|<ts>)[\s:,|\-]*")
_OPENING_TIMESTAMP = re.compile(r"\[<ts>[ \t]+(?=[^\]\s])")


def title_of(shape: str) -> str:
    """The template as an issue's title; the fingerprint is still made from the whole template."""
    title = shape
    while True:
        if (found := _LEADING_TIMESTAMP.match(title)) is not None:
            title = title[found.end() :]
        elif (found := _OPENING_TIMESTAMP.match(title)) is not None:
            title = "[" + title[found.end() :]
        else:
            return title or shape


def fingerprint(source_id: int, stream_key: str, template: str) -> str:
    joined = "\x1f".join((str(source_id), stream_key, template))
    # A lone surrogate cannot be encoded; it should still have a fingerprint.
    return hashlib.sha256(joined.encode("utf-8", errors="replace")).hexdigest()[:32]
