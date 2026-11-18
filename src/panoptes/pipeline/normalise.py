"""Turn raw log lines into events: clean the text, join multi-line entries, detect the level.

Everything here runs on every line the product reads, so it has to be linear in the size of a
line. No pattern nests one unbounded repetition in another; the ones that scan a whole line
(cleaning, and the logfmt pairs of a line that starts with one) pass over it once, and a level
found by any text rule lies within the first 120 characters. A change that adds a pattern needs a
pathological-line test beside the others in the tests for this module.
"""

import heapq
import json
import re
from collections.abc import Iterable, Iterator, Sequence

from panoptes.pipeline.types import Level, LogEvent, RawLine

DEFAULT_MAX_LINES = 50
TRUNCATED = "…[truncated]"
# Level words are looked for near the start of a line, where a logger puts its own.
_LEVEL_WINDOW = 120

# --- cleaning ----------------------------------------------------------------------------------

# Escape sequences: CSI (colours, cursor movement), OSC (window titles, hyperlinks), and the
# short forms such as charset selection. A sequence that never finishes costs one scan to its
# end, because none of the bodies can cross another escape character.
_ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[ -/]*[0-~]"
)
# Every control character but tab, which separates fields. That includes newline and carriage
# return: a line is one line, and a progress bar redrawn with \r would otherwise leak through.
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")
# A lone surrogate cannot be encoded, so it could not be stored or sent on.
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def clean_text(raw: bytes | str, max_bytes: int) -> str:
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    text = _SURROGATE.sub("�", text)
    text = _CONTROL.sub("", _ANSI.sub("", text))
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    # Cut on bytes, since that is what is stored, and drop a character the cut split.
    return encoded[: max(max_bytes, 0)].decode("utf-8", errors="ignore") + TRUNCATED


# --- joining -----------------------------------------------------------------------------------

_TRACEBACK = "Traceback (most recent call last):"
_CAUSED_BY = "Caused by:"
_CHAIN_MARKERS = (
    "During handling of the above exception",
    "The above exception was the direct cause",
)
# A Java or Node stack frame. The tail has to look like a source location, so that an indented
# sentence starting with "at" is not taken for one. Every part is bounded by the next
# parenthesis, which is what keeps the match linear.
_FRAME = re.compile(r"[ \t]+at [^\n(]+\((?:[^\n()]*:\d+(?::\d+)?|Native Method|Unknown Source)\)$")

# The unindented line that Logback writes after a log line when the call carried an exception:
# a qualified class name ending in what such a class is called, and its message if it has one.
# Each package name ends at its dot, so the repetition is read once.
_EXCEPTION_LINE = re.compile(
    r"(?:[a-z_][\w$]*\.)+[\w$]*(?:Exception|Error|Throwable)(?::[ \t]|$)", re.ASCII
)

# A Go panic or fatal error, and the dump of goroutines that follows it.
_GO_START = ("panic: ", "fatal error: ")
_GO_SIGNAL = "[signal "
_GOROUTINE = re.compile(r"goroutine \d+ \[[^\]\n]*\]:$")
# A function in a goroutine's stack: `main.main()`, `main.(*Worker).run(0xc000012345, {…})`. The
# name is read up to its argument list; that the line ends the list is checked apart, since a
# pattern that also read the arguments would read them again from every parenthesis.
_GO_CALL = re.compile(r"(?:[\w$.*/\[\]-]|\(\*[\w$.\[\]-]+\))+\(", re.ASCII)
_GO_CREATED = "created by "
# The runtime's own stack, which a `fatal error:` prints before the goroutines.
_GO_RUNTIME_STACK = "runtime stack:"
_GO_EXIT = re.compile(r"exit status \d+$")

# The banner Node prints when an exception is not caught: where it was thrown, that line of
# source, a caret under it, a blank, the error and its frames, and the version of Node.
_NODE_LOCATION = re.compile(r"(?:node:\S+|\S+\.(?:[cm]?js|jsx|ts|tsx)):\d+$")
_NODE_CARET = re.compile(r"[ \t]*\^+[ \t]*$")
_NODE_EMITTED = ("Emitted '", " at:")
_NODE_VERSION = re.compile(r"Node\.js v\d+[.\d]*$")

# A private key's armour lines. A logger that prefixes every line it writes makes each line of a
# key its own event, and redaction only sees a key whole inside one event, so the lines from a
# BEGIN to its END stay together, beyond the usual cap: a 4096-bit RSA key has 51 lines of body.
# Only lines that look like the inside of a key join, so that text quoting a BEGIN line does not
# swallow the lines after it.
_KEY_ARMOUR = re.compile(
    r"-{5}(BEGIN|END)[ A-Z0-9]{0,40}PRIVATE KEY(?: BLOCK)?-{5}", re.IGNORECASE | re.ASCII
)
_KEY_BODY = re.compile(
    r"(?:^|[ \t])"
    r"(?:[A-Za-z0-9+/]{16,}={0,2}|[A-Za-z0-9+/]*={1,2}|(?:Proc-Type|DEK-Info|Comment):.*)"
    r"[ \t]*$",
    re.ASCII,
)
KEY_BLOCK_LINES = 128


def _opens_key(text: str, inside: bool) -> bool:
    """Whether a private key block is still open after this line, given whether it was before."""
    if "-----" not in text:
        return inside
    for armour in _KEY_ARMOUR.finditer(text):
        inside = armour.group(1).upper() == "BEGIN"
    return inside


def _continues_key(text: str) -> bool:
    return not text.strip() or "-----" in text or _KEY_BODY.search(text) is not None


def may_be_inside_key(text: str) -> bool:
    """Whether every line of an event could be inside a private key block, for a reader that
    starts in the middle of a log and so cannot see whether a block was opened."""
    return all(_continues_key(line) for line in text.split("\n"))


# What a line is, for deciding whether it continues the event before it.
_BLANK, _INDENTED, _TRACEBACK_START, _CAUSED, _CHAIN, _OTHER = range(6)
# Where a Python traceback has got to. A traceback is closed by its exception line, and a chain
# of them can follow, which is why the closed state remembers what came before. A Go panic and
# a Node banner have states of their own, entered only from their first line.
_OUTSIDE, _HEADER_SEEN, _IN_FRAMES, _CLOSED, _CHAINED = range(5)
_GO_HEADER, _GO_STACKS = 5, 6
_NODE_SOURCE, _NODE_CARET_DUE, _NODE_ERROR_DUE, _NODE_FRAMES = 7, 8, 9, 10
_GO = (_GO_HEADER, _GO_STACKS)
_NODE = (_NODE_SOURCE, _NODE_CARET_DUE, _NODE_ERROR_DUE, _NODE_FRAMES)
# The states in which a blank line may be followed by more of the event.
_HOLDS_BLANKS = (_CLOSED, _GO_HEADER, _GO_STACKS, _NODE_ERROR_DUE, _NODE_FRAMES)


def _kind(text: str) -> int:
    if not text:
        return _BLANK
    # Only a space or a tab is indentation: other kinds of space start real lines.
    if text[0] in " \t":
        return _INDENTED
    if text.startswith(_TRACEBACK) and not text[len(_TRACEBACK) :].strip():
        return _TRACEBACK_START
    if text.startswith(_CAUSED_BY):
        return _CAUSED
    if text.startswith(_CHAIN_MARKERS):
        return _CHAIN
    return _OTHER


def _go_joins(state: int, text: str) -> bool:
    if _GOROUTINE.match(text) or text == _GO_RUNTIME_STACK:
        return True
    if state == _GO_HEADER:
        return text.startswith(_GO_SIGNAL)
    return (
        text.startswith(_GO_CREATED)
        or (text.endswith(")") and _GO_CALL.match(text) is not None)
        or _GO_EXIT.match(text) is not None
    )


def _node_joins(kind: int, state: int, text: str) -> bool:
    if state == _NODE_SOURCE:
        return True  # the line of source, whatever it holds
    if state == _NODE_CARET_DUE:
        return kind == _INDENTED or _NODE_CARET.match(text) is not None
    if state == _NODE_ERROR_DUE:
        return True  # the error, after the blank that follows the caret
    return (
        kind == _INDENTED
        or text == "}"
        or (text.startswith(_NODE_EMITTED[0]) and text.endswith(_NODE_EMITTED[1]))
        or _NODE_VERSION.match(text) is not None
    )


def _joins(kind: int, state: int, text: str) -> bool:
    if kind == _BLANK:
        return state in (_HEADER_SEEN, _IN_FRAMES, _CHAINED)
    if state in _NODE:
        return _node_joins(kind, state, text)
    if kind == _INDENTED:
        return True
    if state in _GO:
        return _go_joins(state, text)
    if kind == _OTHER:
        # The first unindented line after the frames is the exception line.
        return state == _IN_FRAMES
    return True


def _advance(kind: int, state: int, traceback: bool, text: str) -> tuple[int, bool]:
    if state in _GO:
        if _GOROUTINE.match(text) or text == _GO_RUNTIME_STACK:
            return _GO_STACKS, True
        return (_OUTSIDE if _GO_EXIT.match(text) else state), traceback
    if state in _NODE:
        traceback = traceback or (kind == _INDENTED and _FRAME.match(text) is not None)
        if state == _NODE_SOURCE:
            return _NODE_CARET_DUE, traceback
        if state == _NODE_CARET_DUE:
            # Without its caret the banner is something else, and joins no further.
            return (_NODE_ERROR_DUE if _NODE_CARET.match(text) else _OUTSIDE), traceback
        if state == _NODE_ERROR_DUE:
            return (state if kind == _BLANK else _NODE_FRAMES), traceback
        return (_OUTSIDE if _NODE_VERSION.match(text) else state), traceback
    if kind == _TRACEBACK_START:
        return _HEADER_SEEN, True
    if kind == _CHAIN:
        return _CHAINED, traceback
    if kind == _CAUSED:
        return state, True
    if kind == _INDENTED:
        if state == _HEADER_SEEN:
            state = _IN_FRAMES
        return state, traceback or _FRAME.match(text) is not None
    if kind == _BLANK:
        return state, traceback
    if state == _IN_FRAMES:
        return _CLOSED, traceback
    if state == _OUTSIDE and text.startswith(_GO_START):
        return _GO_HEADER, traceback
    if state == _OUTSIDE and _NODE_LOCATION.match(text):
        return _NODE_SOURCE, traceback
    return _OUTSIDE, traceback


def _group(lines: Iterable[RawLine], max_lines: int) -> Iterator[tuple[RawLine, list[str], bool]]:
    """Yield each event as its first line, the text of all its lines, and whether it has a trace.

    Memory is one event, which the line cap bounds. Two kinds of line are held back until the
    next line shows where they belong. A blank line where more of a trace may follow (after a
    finished traceback, inside a Go panic or a Node banner) comes out as the event of its own
    that it would have been if nothing joins after it. An exception class line after a log line
    joins it only if a frame follows; otherwise it starts the next event.
    """
    first: RawLine | None = None
    texts: list[str] = []
    held: list[RawLine] = []
    exception: RawLine | None = None
    state = _OUTSIDE
    traceback = False
    in_key = False
    # An event that the cap cut off from its beginning is not marked as a trace again: the first
    # part carries that, and a long stack would otherwise raise one error per fifty frames.
    markable = True

    for line in lines:
        if in_key:
            room = len(texts) + len(held) < max(max_lines, KEY_BLOCK_LINES)
            in_key = first is not None and room and _continues_key(line.text)
            if in_key:
                texts.extend(blank.text for blank in held)
                held.clear()
                texts.append(line.text)
                in_key = _opens_key(line.text, in_key)
                continue
        kind = _kind(line.text)
        if exception is not None and first is not None:
            if kind == _INDENTED and _FRAME.match(line.text):
                texts.append(exception.text)
            else:
                yield first, texts, traceback and markable
                first, texts, traceback, markable = exception, [exception.text], False, True
                state = _OUTSIDE
                in_key = _opens_key(exception.text, False)
            exception = None
        if (
            first is not None
            and kind == _BLANK
            and state in _HOLDS_BLANKS
            # Room for this blank and at least one line that could follow it.
            and len(texts) + len(held) + 2 <= max_lines
        ):
            held.append(line)
            continue
        if (
            first is not None
            and kind == _OTHER
            and state == _OUTSIDE
            and not traceback
            and not held
            # After a log line: not after a blank, nor after an exception line that had no frames.
            and texts[-1]
            and _EXCEPTION_LINE.match(texts[0]) is None
            # Room for this line and the frame that has to follow it.
            and len(texts) + 2 <= max_lines
            and _EXCEPTION_LINE.match(line.text)
        ):
            exception = line
            continue

        joins = first is not None and _joins(kind, state, line.text)
        capped = joins and len(texts) + len(held) + 1 > max_lines
        if joins and not capped:
            texts.extend(blank.text for blank in held)
            held.clear()
            texts.append(line.text)
        else:
            if first is not None:
                yield first, texts, traceback and markable
                for blank in held:
                    yield blank, [blank.text], False
                held.clear()
            first, texts = line, [line.text]
            if not capped:
                state = _OUTSIDE
            traceback = False
            markable = not capped
            in_key = False
        state, traceback = _advance(kind, state, traceback, line.text)
        in_key = _opens_key(line.text, in_key)

    if exception is not None and first is not None:
        yield first, texts, traceback and markable
        first, texts, traceback, markable = exception, [exception.text], False, True
    if first is not None:
        yield first, texts, traceback and markable
        for blank in held:
            yield blank, [blank.text], False


def join_lines(lines: Iterable[RawLine], max_lines: int = DEFAULT_MAX_LINES) -> Iterator[RawLine]:
    if max_lines < 1:
        raise ValueError("max_lines must be at least 1")
    return _join(lines, max_lines)


def _join(lines: Iterable[RawLine], max_lines: int) -> Iterator[RawLine]:
    for first, texts, _ in _group(lines, max_lines):
        yield RawLine(first.ts_ns, "\n".join(texts), first.stderr)


# --- levels ------------------------------------------------------------------------------------

_BY_NAME = {
    "trace": Level.DEBUG,
    "debug": Level.DEBUG,
    "info": Level.INFO,
    "notice": Level.INFO,
    "warn": Level.WARNING,
    "warning": Level.WARNING,
    "err": Level.ERROR,
    "error": Level.ERROR,
    "crit": Level.CRITICAL,
    "critical": Level.CRITICAL,
    "fatal": Level.CRITICAL,
    "panic": Level.CRITICAL,
    "emerg": Level.CRITICAL,
    "emergency": Level.CRITICAL,
    "alert": Level.CRITICAL,
    # zap's development panic, which in production logs at error level and carries on.
    "dpanic": Level.ERROR,
}
# The abbreviations of single formats, read only by the text rule for that format: Traefik's and
# zerolog's three letters, logrus's four and the .NET console logger's own.
_BY_ABBREVIATION = {
    "trc": Level.DEBUG,
    "dbg": Level.DEBUG,
    "inf": Level.INFO,
    "wrn": Level.WARNING,
    "ftl": Level.CRITICAL,
    "pnc": Level.CRITICAL,
    "trac": Level.DEBUG,
    "debu": Level.DEBUG,
    "erro": Level.ERROR,
    "fata": Level.CRITICAL,
    "pani": Level.CRITICAL,
    "trce": Level.DEBUG,
    "dbug": Level.DEBUG,
    "fail": Level.ERROR,
}
# The numbering of pino and bunyan, in tens from trace to fatal. Python's own numbers overlap
# it, so a number is only read where a JSON log put it, and only if it is one of these.
_BY_NUMBER = {
    10: Level.DEBUG,
    20: Level.DEBUG,
    30: Level.INFO,
    40: Level.WARNING,
    50: Level.ERROR,
    60: Level.CRITICAL,
}
# Indexed by the severity in the low three bits of a syslog priority.
_BY_SEVERITY = (
    Level.CRITICAL,
    Level.CRITICAL,
    Level.CRITICAL,
    Level.ERROR,
    Level.WARNING,
    Level.INFO,
    Level.INFO,
    Level.DEBUG,
)
_MAX_PRIORITY = 191  # facility 23, severity 7

_JSON_KEYS = ("level", "lvl", "severity", "levelname")

# One logfmt pair. The key has to start a token, so that `?level=` in a URL is not a key, and a
# quoted value is read whole, so that `level=` inside a message is not one either. A pair of
# this shape at the very start is what makes a line logfmt.
_LOGFMT_PAIR = re.compile(r'(?<!\S)([^\s="]+)=(?:"((?:[^"\\]|\\.)*)"|(\S*))')
_SYSLOG_PRIORITY = re.compile(r"<(\d{1,3})>")

_WORDS = "TRACE|DEBUG|INFO|NOTICE|WARNING|WARN|ERROR|ERR|CRITICAL|CRIT|FATAL|PANIC|EMERG|ALERT"
# Three letters, as Traefik and zerolog write them: in brackets, or in the place those loggers
# give them (`_SHORT_AT_START`). Anywhere else `INF` or `PNC` is as likely a word, and as the
# earliest match it would hide a later `ERROR`.
_SHORT_WORDS = "TRC|DBG|INF|WRN|FTL|PNC"
# A level word stands alone: after the start, a space or an opening bracket or bar, and before
# the end, a space, a closing bracket, a bar, a slash (Celery writes `ERROR/MainProcess`) or a
# punctuation mark. That keeps out `ERRORS`, `ERROR_CODE`, `status=ERROR`, `/var/log/ERROR.log`
# and a word inside quotes.
_UPPER_WORD = re.compile(rf"(?<![^\s\[(<|])({_WORDS})(?![^\s\])>|:,;/])")
# What comes before an upper-case word that names a setting's value, as in `Log level is set to
# ERROR`, `log level: WARNING`, `LOG_LEVEL: WARNING` or `set to DEBUG`: the word is configuration,
# not the line's level. `level` after an underscore counts, which `\b` would not allow.
_SETTING_PHRASE = re.compile(
    r"(?i:(?<![A-Za-z0-9])level(?:\s*[:=]|\s+is)?(?:\s+set)?(?:\s+to)?\s*|\bset\s+to\s+)$"
)
# A word at the start of the line, in lower case or capitalised (`error:`, `Error:`), directly
# before a colon. After one short bracketed prefix, such as a timestamp, still counts as the
# start. An upper-case word is left to the rule above, and anything else, such as `eRROR:`, is
# not a level. ASCII only: under Unicode case folding a dotted capital I would match `i`.
_WORD_AT_START = re.compile(rf"(?:\[[^\]\n]{{0,40}}\][ \t]*)?({_WORDS}):", re.IGNORECASE | re.ASCII)
# PHP's own prefixes, with or without the `PHP ` its error log adds. Exact case.
_PHP_AT_START = re.compile(
    r"(?:\[[^\]\n]{0,40}\][ \t]*)?(?:PHP )?(Fatal error|Parse error|Warning|Notice|Deprecated):"
)
_PHP_LEVELS = {
    "Fatal error": Level.CRITICAL,
    "Parse error": Level.ERROR,
    "Warning": Level.WARNING,
    "Notice": Level.INFO,
    "Deprecated": Level.INFO,
}
# A bracketed word at the start of a token, or directly after bracketed groups that are, as in
# `[7][ERROR]`, or directly after a syslog tag (`app[123]:[ERROR]`). A stranger controls much of
# an access log line, and `GET /[alert]` must not raise it, so a bracket after any other
# character (`/`, `?`, `=`, a name) is not a level, and a tag starts with a letter. A no-break
# space separates tokens as a space does.
_BRACKETED = re.compile(
    r"(?<![^\s\xa0])(?:[A-Za-z][\w.-]{0,63}\[\d{1,10}\]:[ \t]{0,8})?"
    rf"(?:\[[^\[\]\n]*\])*\[({_WORDS}|{_SHORT_WORDS})\]",
    re.IGNORECASE | re.ASCII,
)
# The formats that put their level in a place of their own, each at the start of the line unless
# it says otherwise. Exact case throughout.
# logrus with a terminal: `ERRO[0005]`, or `ERRO[2026-01-02T03:04:05Z]` with full timestamps.
_LOGRUS = re.compile(
    r"(TRAC|DEBU|INFO|WARN|ERRO|FATA|PANI)\[(?:\d{1,10}|\d{4}-\d\d-\d\d[^\]\n]{0,30})\]"
)
# Laravel: `[2026-01-02 03:04:05] production.ERROR:`, the environment before the level.
_LARAVEL = re.compile(
    r"(?:\[[^\]\n]{0,40}\][ \t]{0,8})?[A-Za-z][\w-]{0,31}\."
    r"(DEBUG|INFO|NOTICE|WARNING|ERROR|CRITICAL|ALERT|EMERGENCY):",
    re.ASCII,
)
# Zigbee2MQTT before version 1.17: `Zigbee2MQTT:error 2026-01-02 03:04:05: …`.
_ZIGBEE2MQTT = re.compile(r"Zigbee2MQTT:(debug|info|warn|error)(?=[ \t])")
# klog, Kubernetes' logger: the level letter, then the month and day, then the time.
_KLOG = re.compile(
    r"([IWEF])(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]) (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d"
    r"(?:\.\d{1,9})?(?=[ \t])"
)
_KLOG_LEVELS = {"I": Level.INFO, "W": Level.WARNING, "E": Level.ERROR, "F": Level.CRITICAL}
# Traefik and zerolog: the first token, or the token after a leading time: an ISO date with or
# without its clock, a clock time, or a syslog date (`2026-01-02T03:04:05Z WRN`, `3:04PM INF`).
# `FTL` and `PNC` are also names (`PNC Bank`), so they count only after a time.
_ZONE_AT_END = r"(?:Z|[+-]\d\d:?\d\d)?"
_CLOCK_TOKEN = rf"\d{{1,2}}:\d\d(?::\d\d(?:[.,]\d{{1,9}})?)?(?:[AaPp][Mm])?{_ZONE_AT_END}"
_DATE_TOKEN = rf"\d{{4}}[-/]\d\d[-/]\d\d(?:T{_CLOCK_TOKEN})?{_ZONE_AT_END}"
_SYSLOG_DATE = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) {1,2}\d{1,2} \d\d:\d\d:\d\d"
_LEADING_TIME = (
    rf"(?:{_SYSLOG_DATE}|{_DATE_TOKEN}(?:[ \t]{{1,4}}{_CLOCK_TOKEN})?|{_CLOCK_TOKEN})[ \t]{{1,4}}"
)
_SHORT_AT_START = re.compile(
    rf"(?:{_LEADING_TIME}({_SHORT_WORDS})|(TRC|DBG|INF|WRN))(?=[ \t]|$)", re.ASCII
)
# Go's runtime, for a failure that no program can recover from. Exact case.
_GO_FATAL = "fatal error: "
# The .NET console logger's words that no other rule reads (`warn:`, `info:` and `crit:` are
# ordinary level words at the start).
_DOTNET = re.compile(r"(fail|dbug|trce):[ \t]")
# zap's console encoder: fields separated by tabs, the level a lower-case field of its own.
_ZAP = re.compile(r"(?<=\t)(debug|info|warn|error|dpanic|panic|fatal)\t")


def _from_value(value: object) -> Level | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return _BY_NUMBER.get(value)
    if isinstance(value, str):
        # Only an ASCII name is a level, whatever lower-casing would make of other characters.
        name = value.strip()
        return _BY_NAME.get(name.lower()) if name.isascii() else None
    return None


def _from_json(text: str) -> Level | None:
    stripped = text.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return None
    try:
        document = json.loads(stripped)
    except ValueError, RecursionError:
        # Deeply nested input is not a log record, whatever it claims to be.
        return None
    # It starts with a brace and parsed, so it is an object.
    log = document.get("log")
    candidates = [document.get(key) for key in _JSON_KEYS]
    candidates.append(document.get("log.level"))
    candidates.append(log.get("level") if isinstance(log, dict) else None)
    for candidate in candidates:
        level = _from_value(candidate)
        if level is not None:
            return level
    return None


# A level key and its value in a JSON line the length limit cut, which no longer parses. Bounded
# on both sides, and found by a search that only a quote can start.
_CUT_JSON_LEVEL = re.compile(
    r'"(?:level|lvl|severity|levelname|log\.level)"[ \t]{0,8}:[ \t]{0,8}'
    r'(?:"([A-Za-z]{1,12})"|([0-9]{1,3})(?![0-9]))',
    re.ASCII,
)


def _from_cut_json(text: str) -> Level | None:
    stripped = text.strip()
    if not (stripped.startswith("{") and stripped.endswith(TRUNCATED)):
        return None
    found = _CUT_JSON_LEVEL.search(stripped)
    if found is None:
        return None
    name, number = found.groups()
    return _from_value(name if name is not None else int(number))


def _level_pairs(text: str, end: int) -> Iterator[re.Match[str]]:
    if "level=" not in text and "lvl=" not in text:
        return
    for pair in _LOGFMT_PAIR.finditer(text, 0, end):
        if pair.group(1) in ("level", "lvl"):
            yield pair
            return


def _pair_level(pair: re.Match[str]) -> Level | None:
    quoted = pair.group(2)
    return _from_value(pair.group(3) if quoted is None else quoted)


def _from_logfmt(text: str) -> Level | None:
    # Only a line that starts with a pair is logfmt, and then the level key counts wherever it
    # is. Elsewhere `level=` is prose, and the text rules weigh it like any other word.
    if _LOGFMT_PAIR.match(text) is None:
        return None
    for pair in _level_pairs(text, len(text)):
        return _pair_level(pair)
    return None


def _logfmt_candidate(text: str) -> tuple[int, Level] | None:
    for pair in _level_pairs(text, _LEVEL_WINDOW + 1):
        level = _pair_level(pair)
        if level is not None and pair.end() <= _LEVEL_WINDOW:
            return pair.start(1), level
    return None


def _from_syslog(text: str) -> Level | None:
    found = _SYSLOG_PRIORITY.match(text)
    if found is None or int(found.group(1)) > _MAX_PRIORITY:
        return None
    return _BY_SEVERITY[int(found.group(1)) & 7]


def _word_at_start(text: str) -> tuple[int, Level] | None:
    found = _WORD_AT_START.match(text, 0, _LEVEL_WINDOW)
    if found is None:
        return None
    word = found.group(1)
    level = _BY_NAME.get(word.lower())
    if level is None or (word != word.lower() and word != word.capitalize()):
        return None
    return found.start(1), level


def _php_at_start(text: str) -> tuple[int, Level] | None:
    found = _PHP_AT_START.match(text, 0, _LEVEL_WINDOW)
    return None if found is None else (found.start(1), _PHP_LEVELS[found.group(1)])


def _format_at_start(text: str) -> tuple[int, Level] | None:
    """The level in the place a single format gives it, at the start of the line."""
    for pattern in (_LOGRUS, _DOTNET, _LARAVEL, _ZIGBEE2MQTT):
        found = pattern.match(text, 0, _LEVEL_WINDOW)
        level = None if found is None else _level_word(found.group(1))
        if found is not None and level is not None:
            return found.start(1), level
    found = _SHORT_AT_START.match(text, 0, _LEVEL_WINDOW)
    if found is not None:
        group = 1 if found.group(1) else 2
        return found.start(group), _BY_ABBREVIATION[found.group(group).lower()]
    if text.startswith(_GO_FATAL):
        return 0, Level.CRITICAL
    found = _KLOG.match(text, 0, _LEVEL_WINDOW)
    return None if found is None else (0, _KLOG_LEVELS[found.group(1)])


def _zap_field(text: str) -> tuple[int, Level] | None:
    found = _ZAP.search(text, 0, _LEVEL_WINDOW)
    return None if found is None else (found.start(1), _BY_NAME[found.group(1)])


def _token_start(text: str, index: int) -> bool:
    """Whether a bracket opens a token: at the start, after a space, or after such a group."""
    while True:
        if index == 0 or text[index - 1] in " \t\xa0":
            return True
        if text[index - 1] != "]":
            return False
        opener = text.rfind("[", 0, index - 1)
        if opener < 0 or "]" in text[opener + 1 : index - 1]:
            return False
        index = opener


def _inside_foreign_bracket(text: str, end: int) -> bool:
    """Whether the text before `end` is inside a bracket that is part of some other token.

    `values[ERROR]` and Go's `map[ERROR:0 INFO:12]` are data, not a level.
    """
    opened: list[int] = []
    for index in range(end):
        if text[index] == "[":
            opened.append(index)
        elif text[index] == "]" and opened:
            opened.pop()
    return any(not _token_start(text, index) for index in opened)


def _level_word(word: str) -> Level | None:
    lowered = word.lower()
    return _BY_NAME.get(lowered) or _BY_ABBREVIATION.get(lowered)


def _upper_word(text: str) -> tuple[int, Level] | None:
    # The search stops a little past the window so that a lookahead can see what follows a word
    # that ends at its edge; a word that ends beyond the edge does not count.
    for found in _UPPER_WORD.finditer(text, 0, _LEVEL_WINDOW + 1):
        if found.end() > _LEVEL_WINDOW:
            return None
        level = _level_word(found.group(1))
        if (
            level is not None
            and not _inside_foreign_bracket(text, found.start())
            and _SETTING_PHRASE.search(text, 0, found.start()) is None
        ):
            return found.start(), level
    return None


def _bracketed_word(text: str) -> tuple[int, Level] | None:
    found = _BRACKETED.search(text, 0, _LEVEL_WINDOW + 1)
    if found is None or found.end() > _LEVEL_WINDOW:
        return None
    level = _level_word(found.group(1))
    return None if level is None else (found.start(1) - 1, level)


def _from_text(text: str) -> Level | None:
    # Each rule finds its first word; the one that starts earliest in the line is the line's
    # own level, where a later one is more likely part of the message.
    candidates = [
        _upper_word(text),
        _word_at_start(text),
        _php_at_start(text),
        _bracketed_word(text),
        _logfmt_candidate(text),
        _format_at_start(text),
        _zap_field(text),
    ]
    found = [candidate for candidate in candidates if candidate is not None]
    return min(found, key=lambda candidate: candidate[0])[1] if found else None


def detect_level(text: str) -> Level | None:
    for detect in (_from_json, _from_cut_json, _from_logfmt, _from_syslog):
        level = detect(text)
        if level is not None:
            return level
    return _from_text(text)


# --- events ------------------------------------------------------------------------------------


def to_events(lines: Iterable[RawLine], max_bytes: int) -> Iterator[LogEvent]:
    cleaned = (RawLine(line.ts_ns, clean_text(line.text, max_bytes), line.stderr) for line in lines)
    for first, texts, traceback in _group(cleaned, DEFAULT_MAX_LINES):
        level = detect_level(texts[0])
        if traceback and (level is None or level < Level.ERROR):
            level = Level.ERROR
        yield LogEvent(first.ts_ns, "\n".join(texts), level, len(texts))


def batch_events(lines: Sequence[RawLine], max_bytes: int) -> Iterator[LogEvent]:
    """The events of a batch read from both output streams, in time order.

    Each stream is joined on its own and the two are merged afterwards: a line written to stdout
    while a trace went to stderr lands inside the trace by time, and would cut it in two.
    """
    out = to_events((line for line in lines if not line.stderr), max_bytes)
    err = to_events((line for line in lines if line.stderr), max_bytes)
    # Stable, so that where the two share a time stdout's event comes first, as its line did.
    return heapq.merge(out, err, key=lambda event: event.ts_ns)
