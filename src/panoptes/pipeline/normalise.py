"""Turn raw log lines into events: clean the text, join multi-line entries, detect the level.

Everything here runs on every line the product reads, so it has to be linear in the size of a
line. No pattern nests one unbounded repetition in another; the ones that scan a whole line
(cleaning, and the logfmt pairs of a line that starts with one) pass over it once, and the text
rules look only at the first 120 characters. A change that adds a pattern needs a
pathological-line test beside the others in the tests for this module.
"""

import json
import re
from collections.abc import Iterable, Iterator

from panoptes.pipeline.types import Level, LogEvent, RawLine

DEFAULT_MAX_LINES = 50
_TRUNCATED = "…[truncated]"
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
    return encoded[: max(max_bytes, 0)].decode("utf-8", errors="ignore") + _TRUNCATED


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

# What a line is, for deciding whether it continues the event before it.
_BLANK, _INDENTED, _TRACEBACK_START, _CAUSED, _CHAIN, _OTHER = range(6)
# Where a Python traceback has got to. A traceback is closed by its exception line, and a chain
# of them can follow, which is why the closed state remembers what came before.
_OUTSIDE, _HEADER_SEEN, _IN_FRAMES, _CLOSED, _CHAINED = range(5)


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


def _joins(kind: int, state: int) -> bool:
    if kind == _BLANK:
        return state in (_HEADER_SEEN, _IN_FRAMES, _CHAINED)
    if kind == _OTHER:
        # The first unindented line after the frames is the exception line.
        return state == _IN_FRAMES
    return True


def _advance(kind: int, state: int, traceback: bool, text: str) -> tuple[int, bool]:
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
    return (_CLOSED if state == _IN_FRAMES else _OUTSIDE), traceback


def _group(lines: Iterable[RawLine], max_lines: int) -> Iterator[tuple[RawLine, list[str], bool]]:
    """Yield each event as its first line, the text of all its lines, and whether it has a trace.

    Memory is one event, which the line cap bounds. A blank line after a finished traceback is
    held back until the next line shows whether it belongs to a chain; if it does not, it
    comes out as the event of its own that it would have been.
    """
    first: RawLine | None = None
    texts: list[str] = []
    held: list[RawLine] = []
    state = _OUTSIDE
    traceback = False
    # An event that the cap cut off from its beginning is not marked as a trace again: the first
    # part carries that, and a long stack would otherwise raise one error per fifty frames.
    markable = True

    for line in lines:
        kind = _kind(line.text)
        if (
            first is not None
            and kind == _BLANK
            and state == _CLOSED
            # Room for this blank and at least one line that could follow it.
            and len(texts) + len(held) + 2 <= max_lines
        ):
            held.append(line)
            continue

        joins = first is not None and _joins(kind, state)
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
        state, traceback = _advance(kind, state, traceback, line.text)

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
    "alert": Level.CRITICAL,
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
# A level word stands alone: after the start, a space or an opening bracket or bar, and before
# the end, a space, a closing bracket, a bar, a slash (Celery writes `ERROR/MainProcess`) or a
# punctuation mark. That keeps out `ERRORS`, `ERROR_CODE`, `status=ERROR`, `/var/log/ERROR.log`
# and a word inside quotes.
_UPPER_WORD = re.compile(rf"(?<![^\s\[(<|])({_WORDS})(?![^\s\])>|:,;/])")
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
# `[7][ERROR]`. A stranger controls much of an access log line, and `GET /[alert]` must not
# raise it, so a bracket after any other character (`/`, `?`, `=`, a name) is not a level.
_BRACKETED = re.compile(rf"(?<!\S)(?:\[[^\[\]\n]*\])*\[({_WORDS})\]", re.IGNORECASE | re.ASCII)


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
    found = _WORD_AT_START.match(text)
    if found is None:
        return None
    word = found.group(1)
    level = _BY_NAME.get(word.lower())
    if level is None or (word != word.lower() and word != word.capitalize()):
        return None
    return found.start(1), level


def _php_at_start(text: str) -> tuple[int, Level] | None:
    found = _PHP_AT_START.match(text)
    return None if found is None else (found.start(1), _PHP_LEVELS[found.group(1)])


def _token_start(text: str, index: int) -> bool:
    """Whether a bracket opens a token: at the start, after a space, or after such a group."""
    while True:
        if index == 0 or text[index - 1] in " \t":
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


def _upper_word(text: str) -> tuple[int, Level] | None:
    # The search stops a little past the window so that a lookahead can see what follows a word
    # that ends at its edge; a word that ends beyond the edge does not count.
    for found in _UPPER_WORD.finditer(text, 0, _LEVEL_WINDOW + 1):
        if found.end() > _LEVEL_WINDOW:
            return None
        level = _BY_NAME.get(found.group(1).lower())
        if level is not None and not _inside_foreign_bracket(text, found.start()):
            return found.start(), level
    return None


def _bracketed_word(text: str) -> tuple[int, Level] | None:
    found = _BRACKETED.search(text, 0, _LEVEL_WINDOW + 1)
    if found is None or found.end() > _LEVEL_WINDOW:
        return None
    level = _BY_NAME.get(found.group(1).lower())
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
    ]
    found = [candidate for candidate in candidates if candidate is not None]
    return min(found, key=lambda candidate: candidate[0])[1] if found else None


def detect_level(text: str) -> Level | None:
    for detect in (_from_json, _from_logfmt, _from_syslog):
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
