import random
import time
from collections.abc import Iterator

import pytest

from corpus.levels import CASES
from panoptes.pipeline.normalise import (
    batch_events,
    clean_text,
    detect_level,
    join_lines,
    may_be_inside_key,
    to_events,
)
from panoptes.pipeline.types import Level, LogEvent, RawLine

TRUNCATED = "…[truncated]"


def raw(*texts: str, ts_ns: int = 1_000, stderr: bool = False) -> list[RawLine]:
    """Lines one nanosecond apart, so that an event's time can be told from its neighbours'."""
    return [RawLine(ts_ns + position, text, stderr) for position, text in enumerate(texts)]


def texts_of(events: list[RawLine]) -> list[str]:
    return [line for event in events for line in event.text.split("\n")]


def line_counts(lines: list[RawLine], max_lines: int = 50) -> list[int]:
    return [event.text.count("\n") + 1 for event in join_lines(lines, max_lines)]


# --- clean_text ------------------------------------------------------------------------------


def test_ansi_and_control_characters_are_stripped() -> None:
    assert clean_text(b"\x1b[31mERROR\x1b[0m bad\x00 thing\r\n", 100) == "ERROR bad thing"


def test_invalid_utf8_is_replaced_not_raised() -> None:
    assert "�" in clean_text(b"ok \xff\xfe", 100)


def test_long_line_is_truncated() -> None:
    assert clean_text(b"a" * 100, 10) == "a" * 10 + TRUNCATED


def test_a_line_of_exactly_the_limit_is_not_truncated() -> None:
    assert clean_text(b"a" * 10, 10) == "a" * 10
    assert clean_text("a" * 10, 10) == "a" * 10


def test_the_limit_is_in_bytes_and_never_splits_a_character() -> None:
    # Each é is two bytes: five bytes hold two of them and half of a third.
    assert clean_text("é" * 10, 5) == "éé" + TRUNCATED
    assert clean_text("é" * 10, 4) == "éé" + TRUNCATED
    assert clean_text("😀" * 10, 6) == "😀" + TRUNCATED


def test_a_limit_of_zero_keeps_nothing_but_says_so() -> None:
    assert clean_text("abc", 0) == TRUNCATED


def test_escape_sequences_do_not_count_towards_the_limit() -> None:
    assert clean_text(b"\x1b[1;31m" + b"a" * 10 + b"\x1b[0m", 10) == "a" * 10


def test_a_string_is_cleaned_like_bytes() -> None:
    assert clean_text("\x1b[32mINFO\x1b[0m ok\n", 100) == "INFO ok"


def test_a_lone_surrogate_in_a_string_is_replaced_so_that_the_text_can_be_stored() -> None:
    cleaned = clean_text("ok \udcff", 100)
    assert cleaned == "ok \ufffd"
    cleaned.encode("utf-8")


def test_empty_input_is_an_empty_line() -> None:
    assert clean_text(b"", 10) == ""
    assert clean_text("\r\n", 10) == ""


def test_tab_is_kept_and_every_other_control_character_goes() -> None:
    controls = "".join(chr(c) for c in [*range(0x20), 0x7F, *range(0x80, 0xA0)] if c != 0x09)
    assert clean_text(f"a\tb{controls}c", 100) == "a\tbc"


@pytest.mark.parametrize(
    ("dirty", "clean"),
    [
        (b"\x1b[2K\x1b[1Gprogress 50%", "progress 50%"),  # erase line, cursor to column 1
        (b"\x1b[38;5;196mred\x1b[0m", "red"),
        (b"\x1b[38;2;255;0;0mred\x1b[0m", "red"),
        (b"\x1b[?25lhidden cursor\x1b[?25h", "hidden cursor"),
        (b"\x1b]0;window title\x07shell prompt", "shell prompt"),
        (b"\x1b]8;;http://example.invalid\x1b\\link\x1b]8;;\x1b\\", "link"),
        (b"\x1b(Bplain\x1b)0", "plain"),
        ("\x9b31mred\x9b0m".encode(), "red"),  # the single-character form of the sequence start
        (b"before\x1b", "before"),  # a lone escape at the end
        (b"before\x1b[", "before"),  # a sequence cut short
        (b"50%\r100%\r", "50%100%"),  # a progress bar drawn with carriage returns
        (b"nul\x00\x00bytes", "nulbytes"),
        (b"first\nsecond", "firstsecond"),  # a line has no newline inside it
    ],
)
def test_terminal_noise_is_removed(dirty: bytes, clean: str) -> None:
    assert clean_text(dirty, 1000) == clean


def test_cleaning_happens_before_level_detection() -> None:
    cleaned = clean_text(b"\x1b[1;31mERROR\x1b[0m \x1b[2mconnection lost\x1b[0m", 100)
    assert detect_level(cleaned) == Level.ERROR
    # The colour codes alone would have hidden the word: the escape byte is not a boundary.
    assert detect_level("\x1b[31mERROR\x1b[0m") is None


# --- detect_level ----------------------------------------------------------------------------


def test_the_corpus_is_big_and_covers_every_outcome() -> None:
    assert len(CASES) >= 40
    assert {expected for _, expected in CASES} == {None, *Level}
    assert len({line for line, _ in CASES}) == len(CASES), "a duplicate line adds nothing"


@pytest.mark.parametrize(("line", "expected"), CASES)
def test_detect_level(line: str, expected: Level | None) -> None:
    assert detect_level(line) == expected


def test_a_detected_level_is_a_level() -> None:
    result = detect_level('{"level":50,"msg":"boom"}')
    assert result is Level.ERROR
    assert isinstance(result, Level)


# Text from outside is untrusted, and these run on every line, so none may raise. Under Unicode
# case folding \u0130 (dotted capital I) and the long s or the Kelvin sign look like ASCII letters.
LOOK_ALIKES = [
    ("[\u0130NFO] x", None),
    ("\u0130nfo: x", None),
    ("[\u0130nfo] x", None),
    ("WARN\u0130NG: x", None),
    ("[WARN\u0130NG] x", None),
    ("[warn\u0131ng] x", None),
    ("\u0130NFO: x", None),
    ("[\u017ferious] x", None),
    ("\u212aelvin: x", None),
    ("[\u212aelvin] x", None),
    ("error\u0307: x", None),
    ("[err\u00f2r] x", None),
    ("\u0130\u0130\u0130: x", None),
    ("[ERROR] \u0130 x", Level.ERROR),
    ("Error: \u0130nfo", Level.ERROR),
    ('{"level":"\u0130NFO"}', None),
    ('{"level":"\u212aERROR"}', None),
    ('{"\u017feverity":"error"}', None),
    ('{"severity":"\u017f"}', None),
    ('{"level":"error\u0307"}', None),
    ("level=\u0130NFO", None),
    ("level=\u212a", None),
    ("\u212aevel=error", None),
    ("lvl=warn\u0130ng", None),
    # A level value that is not a string, or is a string no level could be read from.
    ('{"level":123456789012345678901234567890}', None),
    ('{"level":1e400}', None),
    ('{"level":-1e400}', None),
    ('{"level":[]}', None),
    ('{"level":["error"]}', None),
    ('{"level":{"level":"error"}}', None),
    ('{"level":{}}', None),
    ('{"level":"' + "x" * 10_000 + '"}', None),
    ('{"level":"' + "\u0130" * 10_000 + '"}', None),
    ('{"log":"error"}', None),
    ('{"log":[1]}', None),
    ('{"log":{"level":{"x":1}}}', None),
    ('{"log":{"level":"\u0130NFO"}}', None),
    ('{"log.level":null}', None),
    ('{"level":NaN}', None),
    ('{"level":Infinity}', None),
    ("level=" + "9" * 10_000, None),
    ('level="' + "\u0130" * 100 + '"', None),
]


@pytest.mark.parametrize(("line", "expected"), LOOK_ALIKES)
def test_look_alike_characters_and_odd_values_never_raise(
    line: str, expected: Level | None
) -> None:
    assert detect_level(line) == expected
    assert [e.level for e in to_events(raw(line), 1_000_000)] == [expected]


ALPHABETS = [
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 []():;,=|<>{}\"'\\/._-",
    "\u00c0\u00e9\u00df\u00ff\u00a0\u00b5\u0152\u0153",  # Latin-1 and its neighbours
    "\u0130\u0131\u017f\u212a\u212b\u1e9e\ufb01\ufb02\u03a3\u03c2",  # dotted i, long s, Kelvin
    "\u0300\u0301\u0307\u0323\u200b\u200d\ufeff\u202e",  # combining marks, invisible and bidi
    "\udc80\udcff\ud800\udfff",  # bytes smuggled through surrogates
    "".join(chr(c) for c in [*range(0x20), 0x7F, *range(0x80, 0xA0)]),  # controls
    "\x1b[\x9b]",
]
PIECES = [
    "INFO",
    "info",
    "Info",
    "ERROR",
    "Error",
    "error",
    "WARNING",
    "Warning",
    "[warning]",
    "[Error]",
    "level=",
    "lvl=",
    "error:",
    "Error:",
    "<3>",
    '{"level":"',
    '{"severity":"error"',
    "Traceback (most recent call last):",
    "Caused by:",
    "\tat a.b(C.java:1)",
    "  ",
    "ERROR/MainProcess",
    "PHP Fatal error:  ",
    "Deprecated:",
    "[a][",
    "x[",
    "]",
]


def _generated(rng: random.Random) -> str:
    parts: list[str] = []
    for _ in range(rng.randint(0, 12)):
        if rng.random() < 0.5:
            word = rng.choice(PIECES)
            # Swap some letters for look-alikes, which is where case folding goes wrong.
            word = "".join(
                rng.choice("\u0130\u0131\u017f\u212a")
                if c in "iIsSkK" and rng.random() < 0.4
                else c
                for c in word
            )
            parts.append(word)
        else:
            alphabet = rng.choice(ALPHABETS)
            parts.append("".join(rng.choice(alphabet) for _ in range(rng.randint(1, 8))))
    return "".join(parts)


def test_nothing_raises_for_any_text() -> None:
    rng = random.Random(20261110)  # noqa: S311 -- reproducible test data, not security
    texts = [_generated(rng) for _ in range(4000)]
    for text in texts:
        assert detect_level(text) in {None, *Level}
        assert isinstance(clean_text(text, 64), str)
    events = list(to_events(raw(*texts), 128))
    assert all(e.level in {None, *Level} for e in events)
    assert sum(e.lines for e in events) == len(texts)
    # A line has no newline once it is cleaned, so joining those loses nothing.
    cleaned = [clean_text(text, 10**6) for text in texts]
    assert texts_of(list(join_lines(raw(*cleaned), 7))) == cleaned
    assert [clean_text(text, 10**6) for text in cleaned] == cleaned


# --- join_lines ------------------------------------------------------------------------------

PYTHON_TRACEBACK = [
    "2026-01-02 03:04:05.123 ERROR (MainThread) [app.sync] Sync failed",
    "Traceback (most recent call last):",
    '  File "/app/sync.py", line 10, in fetch',
    "    return client.get(url)",
    '  File "/app/client.py", line 4, in get',
    "    raise KeyError(url)",
    "KeyError: 'https://api.example.invalid/v1/items'",
]

JAVA_TRACE = [
    "2026-01-02 03:04:05.123 [http-nio-8080-exec-3] ERROR c.e.api.ItemController - lookup failed",
    "\tat com.example.db.Pool.acquire(Pool.java:88)",
    "\tat com.example.api.ItemController.get(ItemController.java:41)",
    "Caused by: java.net.ConnectException: Connection refused",
    "\tat java.base/sun.nio.ch.Net.connect0(Native Method)",
    "\t... 12 more",
]


def test_python_traceback_is_one_error_event() -> None:
    lines = raw(
        "2026-01-02 03:04:05.123 ERROR (MainThread) [homeassistant.core] Error doing job",
        "Traceback (most recent call last):",
        '  File "a.py", line 3, in f',
        "    x()",
        "ValueError: bad value 17",
        "2026-01-02 03:04:06.000 INFO (MainThread) [homeassistant.core] next",
    )
    events = list(to_events(lines, 16384))
    assert [e.lines for e in events] == [5, 1]
    assert events[0].level == Level.ERROR
    assert events[0].text.endswith("ValueError: bad value 17")
    assert events[1].level == Level.INFO


def test_java_stack_trace_joins() -> None:
    lines = raw(*JAVA_TRACE, "2026-01-02 03:04:06.000 [main] INFO c.e.Main - next")
    events = list(to_events(lines, 16384))
    assert [e.lines for e in events] == [6, 1]
    assert events[0].text.splitlines()[-1] == "\t... 12 more"
    assert events[0].level == Level.ERROR
    assert events[1].level == Level.INFO


LOGBACK_TRACE = [
    "2026-01-02 03:04:05.123 [main] WARN c.e.api.ItemController - lookup failed",
    "java.lang.IllegalStateException: no connection available",
    "\tat com.example.db.Pool.acquire(Pool.java:88)",
    "\tat com.example.api.ItemController.get(ItemController.java:41)",
]


def test_an_exception_class_line_before_frames_joins_the_log_line_before_it() -> None:
    # Logback writes the exception of a log call on the next line, unindented, with its frames
    # below it. The frames make the whole entry an error.
    events = list(to_events(raw(*LOGBACK_TRACE, "2026-01-02 03:04:06 INFO next"), 16384))
    assert [e.lines for e in events] == [4, 1]
    assert levels_of(events) == [Level.ERROR, Level.INFO]


@pytest.mark.parametrize(
    "exception",
    [
        "java.lang.IllegalStateException: no connection available",
        "java.lang.OutOfMemoryError",
        "org.example.db.Pool$ExhaustedException: 20 of 20 in use",
        "kotlin.KotlinNullPointerException",
    ],
)
def test_an_exception_class_line_in_any_style_joins(exception: str) -> None:
    lines = raw("2026-01-02 03:04:05 ERROR failed", exception, "\tat a.B.c(B.java:1)")
    assert line_counts(lines) == [3]


@pytest.mark.parametrize(
    "after",
    [
        ["2026-01-02 03:04:06 INFO next"],
        ["  an indented line that is no frame"],
        [""],
        [],
    ],
)
def test_an_exception_class_line_without_frames_is_an_event_of_its_own(after: list[str]) -> None:
    lines = raw("2026-01-02 03:04:05 WARN retrying", "java.io.IOException: reset", *after)
    events = list(join_lines(lines))
    assert texts_of(events) == [line.text for line in lines]
    assert events[0].text == "2026-01-02 03:04:05 WARN retrying"
    assert events[1].text.startswith("java.io.IOException: reset")


@pytest.mark.parametrize(
    "text",
    [
        "IllegalStateException: no package",
        "java.lang.IllegalState: no suffix",
        "see java.lang.IllegalStateException: not at the start",
        "Java.Lang.IllegalStateException: capitalised packages",
    ],
)
def test_a_line_that_is_no_exception_class_line_does_not_join(text: str) -> None:
    lines = raw("2026-01-02 03:04:05 ERROR failed", text, "\tat a.B.c(B.java:1)")
    assert line_counts(lines) == [1, 2]


def test_an_exception_class_line_after_a_blank_or_another_exception_does_not_join() -> None:
    # A blank line is an event of its own, and so is an exception line with no frames.
    frame = "\tat a.B.c(B.java:1)"
    assert line_counts(raw("INFO a", "", "some.pkg.FooError: bad", frame)) == [1, 1, 2]
    lines = raw("ERROR x", "java.io.IOException: a", "java.io.IOException: b", frame)
    assert line_counts(lines) == [1, 1, 2]


def test_an_exception_class_line_after_a_trace_starts_a_new_event() -> None:
    lines = raw(*LOGBACK_TRACE, *LOGBACK_TRACE[1:])
    assert line_counts(lines) == [4, 3]


def test_a_cap_leaves_no_room_to_join_an_exception_class_line() -> None:
    assert line_counts(raw(*LOGBACK_TRACE), 2) == [1, 2, 1]
    assert line_counts(raw(*LOGBACK_TRACE), 3) == [3, 1]


GO_PANIC = [
    "panic: runtime error: invalid memory address or nil pointer dereference",
    "[signal SIGSEGV: segmentation violation code=0x1 addr=0x0 pc=0x4a2b3c]",
    "",
    "goroutine 1 [running]:",
    "main.main()",
    "\t/app/main.go:12 +0x1d",
    "exit status 2",
]

GO_PANIC_GOROUTINES = [
    "panic: send on closed channel",
    "",
    "goroutine 7 [running]:",
    "main.(*Worker).run(0xc000012345, {0x4a2b3c?, 0x5c1a20?})",
    "\t/app/worker.go:31 +0x65",
    "created by main.main in goroutine 1",
    "\t/app/main.go:18 +0x8f",
    "",
    "goroutine 1 [chan receive]:",
    "main.main()",
    "\t/app/main.go:22 +0xa5",
]

GO_DEADLOCK = [
    "fatal error: all goroutines are asleep - deadlock!",
    "",
    "goroutine 1 [chan receive]:",
    "main.main()",
    "\t/app/main.go:9 +0x2c",
]

GO_RUNTIME = [
    "fatal error: runtime: out of memory",
    "",
    "runtime stack:",
    "runtime.throw({0x4a2b3c?, 0x5c1a20?})",
    "\t/usr/local/go/src/runtime/panic.go:1023 +0x5c",
    "runtime.sysMap(0xc000400000, 0x4000000, 0x5c1a20?)",
    "\t/usr/local/go/src/runtime/mem_linux.go:187 +0x11b",
    "",
    "goroutine 1 [running]:",
    "main.main()",
    "\t/app/main.go:9 +0x2c",
]

NODE_CRASH = [
    "/app/server.js:12",
    "    throw new Error('boom');",
    "    ^",
    "",
    "Error: boom",
    "    at Object.<anonymous> (/app/server.js:12:11)",
    "    at Module._compile (node:internal/modules/cjs/loader:1256:14)",
    "    at node:internal/main/run_main_module:28:49",
    "",
    "Node.js v20.11.0",
]

NODE_UNHANDLED = [
    "node:events:497",
    "      throw er; // Unhandled 'error' event",
    "      ^",
    "",
    "Error: connect ECONNREFUSED 192.0.2.10:5432",
    "    at TCPConnectWrap.afterConnect [as oncomplete] (node:net:1595:16)",
    "Emitted 'error' event on Socket instance at:",
    "    at emitErrorNT (node:internal/streams/destroy:169:8) {",
    "  errno: -111,",
    "  code: 'ECONNREFUSED',",
    "  port: 5432",
    "}",
    "",
    "Node.js v20.11.0",
]


@pytest.mark.parametrize(
    ("banner", "level"),
    [
        (GO_PANIC, Level.CRITICAL),
        (GO_PANIC_GOROUTINES, Level.CRITICAL),
        (GO_PANIC[:-1], Level.CRITICAL),
        (NODE_CRASH, Level.ERROR),
        (NODE_UNHANDLED, Level.ERROR),
        (NODE_CRASH[:-2], Level.ERROR),
        (GO_DEADLOCK, Level.CRITICAL),
        (GO_RUNTIME, Level.CRITICAL),
    ],
)
def test_a_crash_banner_is_one_event(banner: list[str], level: Level) -> None:
    events = list(to_events(raw(*banner, "2026-01-02 03:04:06 INFO restarted"), 16384))
    assert [e.lines for e in events] == [len(banner), 1]
    assert events[0].level == level


def test_a_crash_banner_after_a_log_line_starts_its_own_event() -> None:
    for banner in (GO_PANIC, NODE_CRASH):
        assert line_counts(raw("2026-01-02 03:04:05 INFO started", *banner)) == [1, len(banner)]


@pytest.mark.parametrize(
    ("lines", "counts"),
    [
        (["panic: boom", "next"], [1, 1]),
        (["panic: boom", "", "next"], [1, 1, 1]),
        (["panic: boom", "main.main()"], [1, 1]),
        (["fatal: not a Go panic", "", "goroutine 1 [running]:"], [1, 1, 1]),
        (["/app/server.js:12", ""], [1, 1]),
        (["/app/server.js:12", "    throw x;", "next"], [2, 1]),
        (["/app/server.js:12", "    throw x;", "    ^", "", "", "Error: x", "next"], [6, 1]),
        # Not a location on a line of its own, so the indented lines join as any would.
        (["see /app/server.js:12", "    throw x;", "    ^", "", "Error: x"], [3, 1, 1]),
    ],
)
def test_a_banner_cut_short_joins_only_what_belongs_to_it(
    lines: list[str], counts: list[int]
) -> None:
    events = list(join_lines(raw(*lines)))
    assert texts_of(events) == lines
    assert [e.text.count("\n") + 1 for e in events] == counts


def test_a_banner_longer_than_the_cap_keeps_every_line() -> None:
    lines = raw(*GO_PANIC_GOROUTINES, *NODE_UNHANDLED)
    for cap in range(1, 30):
        events = list(join_lines(lines, cap))
        assert texts_of(events) == [line.text for line in lines]
        assert all(e.text.count("\n") + 1 <= cap for e in events), cap


def test_a_java_trace_without_a_level_word_is_still_an_error() -> None:
    lines = raw(
        'Exception in thread "main" java.lang.IllegalStateException: no config',
        "\tat com.example.Main.run(Main.java:42)",
        "\tat com.example.Main.main(Main.java:12)",
    )
    [event] = to_events(lines, 16384)
    assert event.level == Level.ERROR


CHAINED = [
    "2026-01-02 03:04:05.123 ERROR (MainThread) [app.sync] Sync failed",
    "Traceback (most recent call last):",
    '  File "/app/sync.py", line 10, in fetch',
    "    return client.get(url)",
    "KeyError: 'item'",
    "",
    "During handling of the above exception, another exception occurred:",
    "",
    "Traceback (most recent call last):",
    '  File "/app/sync.py", line 12, in fetch',
    '    raise RuntimeError("fetch failed")',
    "RuntimeError: fetch failed",
]


def test_chained_python_exceptions_join() -> None:
    events = list(to_events(raw(*CHAINED, "2026-01-02 03:04:06.000 INFO next"), 16384))
    assert [e.lines for e in events] == [12, 1]
    assert events[0].text.endswith("RuntimeError: fetch failed")
    assert events[0].level == Level.ERROR


def test_a_direct_cause_chain_joins() -> None:
    chained = [
        "Traceback (most recent call last):",
        '  File "a.py", line 1, in f',
        "OSError: [Errno 111] Connection refused",
        "",
        "The above exception was the direct cause of the following exception:",
        "",
        "Traceback (most recent call last):",
        '  File "a.py", line 5, in g',
        "RuntimeError: sync failed",
    ]
    assert line_counts(raw(*chained, "next")) == [9, 1]


def test_a_blank_after_a_finished_traceback_is_its_own_event_unless_a_chain_follows() -> None:
    lines = raw(*PYTHON_TRACEBACK, "", "2026-01-02 03:04:06 INFO next")
    assert line_counts(lines) == [7, 1, 1]
    # And a blank at the very end of the stream is not lost.
    assert line_counts(raw(*PYTHON_TRACEBACK, "", "")) == [7, 1, 1]


def test_blank_lines_inside_an_open_traceback_join() -> None:
    lines = raw(
        "Traceback (most recent call last):",
        '  File "a.py", line 1, in f',
        "",
        '  File "a.py", line 2, in g',
        "ValueError: x",
        "next",
    )
    assert line_counts(lines) == [5, 1]


def test_the_exception_line_closes_the_traceback() -> None:
    lines = raw(*PYTHON_TRACEBACK, "KeyError: not part of it", "next")
    assert line_counts(lines) == [7, 1, 1]


def test_a_traceback_header_followed_by_an_unindented_line_is_cut_short() -> None:
    # There were no frames, so the next line is not the exception line the rule describes.
    assert line_counts(raw("Traceback (most recent call last):", "next")) == [1, 1]


def test_lines_after_the_exception_that_are_indented_still_join() -> None:
    lines = raw(*PYTHON_TRACEBACK, "  [notes]", "next")
    assert line_counts(lines) == [8, 1]


def test_two_tracebacks_in_a_row_are_two_events_when_something_separates_them() -> None:
    lines = raw(*PYTHON_TRACEBACK, "2026-01-02 03:04:06 ERROR again", *PYTHON_TRACEBACK[1:])
    assert line_counts(lines) == [7, 7]


@pytest.mark.parametrize(
    "marker",
    [
        "Caused by: java.io.IOException: disk full",
        "During handling of the above exception, another exception occurred:",
        "The above exception was the direct cause of the following exception:",
        "Traceback (most recent call last):",
    ],
)
def test_a_continuation_marker_joins_the_previous_event(marker: str) -> None:
    assert line_counts(raw("2026-01-02 03:04:05 ERROR failed", marker)) == [2]


@pytest.mark.parametrize(
    "text",
    [
        "Caused by",  # no colon
        "caused by: lower case",
        "Traceback (most recent call last): and more",
        "traceback (most recent call last):",
        "During handling",
        "The above exception",
        "2026-01-02 03:04:06 INFO Caused by: something",
    ],
)
def test_a_near_miss_of_a_marker_starts_a_new_event(text: str) -> None:
    assert line_counts(raw("2026-01-02 03:04:05 ERROR failed", text)) == [1, 1]


@pytest.mark.parametrize("prefix", [" ", "\t", "    ", "  \t"])
def test_an_indented_line_continues_the_event(prefix: str) -> None:
    assert line_counts(raw("head", prefix + "more", prefix + "and more", "next")) == [3, 1]


@pytest.mark.parametrize("space", ["\u00a0", "\u2003", "\u3000"])
def test_other_kinds_of_space_are_not_indentation(space: str) -> None:
    assert line_counts(raw("head", space + "text")) == [1, 1]


def test_a_line_of_only_whitespace_continues_the_event() -> None:
    assert line_counts(raw("head", "   ", "next")) == [2, 1]


def test_a_blank_line_outside_a_traceback_is_its_own_event() -> None:
    assert line_counts(raw("one", "", "two")) == [1, 1, 1]


def test_an_indented_first_line_starts_an_event() -> None:
    assert line_counts(raw("  orphan", "  second", "third")) == [2, 1]


def test_event_is_capped_at_max_lines() -> None:
    lines = raw(*[f"  frame {n}" for n in range(200)])
    events = list(join_lines(lines, 50))
    assert [e.text.count("\n") + 1 for e in events] == [50, 50, 50, 50]
    assert texts_of(events) == [line.text for line in lines]


def test_a_cap_that_does_not_divide_the_input_leaves_a_short_last_event() -> None:
    lines = raw("head", *[f"  frame {n}" for n in range(9)])
    assert line_counts(lines, 4) == [4, 4, 2]


def test_a_cap_of_one_joins_nothing() -> None:
    assert line_counts(raw("head", "  a", "  b", "Caused by: x"), 1) == [1, 1, 1, 1]


@pytest.mark.parametrize("cap", [0, -1])
def test_a_cap_below_one_is_refused(cap: int) -> None:
    with pytest.raises(ValueError, match="max_lines"):
        list(join_lines(raw("a"), cap))


def test_a_cap_splitting_a_traceback_keeps_every_line_and_the_exception_line() -> None:
    lines = raw(*PYTHON_TRACEBACK)
    events = list(join_lines(lines, 3))
    assert texts_of(events) == PYTHON_TRACEBACK
    assert [e.text.count("\n") + 1 for e in events] == [3, 3, 1]


def test_a_cap_never_lets_a_held_blank_line_push_an_event_over_it() -> None:
    lines = raw(*CHAINED)
    for cap in range(1, len(CHAINED) + 2):
        events = list(join_lines(lines, cap))
        assert texts_of(events) == CHAINED
        assert all(e.text.count("\n") + 1 <= cap for e in events), cap


DASHES = "-" * 5
KEY_LINE = "FakeKeyBody0" * 5 + "Fake"


def _key(prefix: str, body_lines: int, *, end: bool = True) -> list[str]:
    lines = [f"{prefix}{DASHES}BEGIN RSA PRIVATE KEY{DASHES}"]
    lines += [f"{prefix}{KEY_LINE}"] * body_lines + [f"{prefix}QUJD=="]
    if end:
        lines.append(f"{prefix}{DASHES}END RSA PRIVATE KEY{DASHES}")
    return lines


@pytest.mark.parametrize("prefix", ["", "ERROR ", "2026-11-10 10:00:00 ERROR [app] "])
def test_a_private_key_block_is_one_event_whatever_prefix_its_lines_carry(prefix: str) -> None:
    lines = [*_key(prefix, 3), "INFO after"]
    assert line_counts(raw(*lines)) == [6, 1]


def test_a_private_key_block_longer_than_the_cap_stays_whole() -> None:
    lines = [*_key("ERROR ", 51), "INFO after"]
    assert line_counts(raw(*lines)) == [54, 1]


def test_a_private_key_block_is_bounded_and_ends_at_a_line_that_is_no_part_of_a_key() -> None:
    endless = _key("ERROR ", 400, end=False)
    assert line_counts(raw(*endless))[0] == 128
    quoted = ["WARN expected -----BEGIN PRIVATE KEY----- at the start", "INFO next", "INFO done"]
    assert line_counts(raw(*quoted)) == [1, 1, 1]
    encrypted = [
        f"{DASHES}BEGIN RSA PRIVATE KEY{DASHES}",
        "Proc-Type: 4,ENCRYPTED",
        "DEK-Info: AES-128-CBC,00FF00FF",
        "",
        KEY_LINE,
        f"{DASHES}END RSA PRIVATE KEY{DASHES}",
    ]
    assert line_counts(raw(*encrypted, "next")) == [6, 1]


def test_a_private_key_block_on_one_line_joins_nothing() -> None:
    pem = f"{DASHES}BEGIN PRIVATE KEY{DASHES}\\n{KEY_LINE}\\n{DASHES}END PRIVATE KEY{DASHES}"
    one = f'{{"pem":"{pem}"}}'
    assert line_counts(raw(one, KEY_LINE)) == [1, 1]


def test_a_joined_event_takes_the_time_and_stream_of_its_first_line() -> None:
    lines = [
        RawLine(500, "head", stderr=True),
        RawLine(501, "  a", stderr=False),
        RawLine(502, "  b", stderr=True),
        RawLine(503, "next", stderr=False),
    ]
    first, second = join_lines(lines)
    assert first == RawLine(500, "head\n  a\n  b", True)
    assert second == RawLine(503, "next", False)


def test_a_continuation_line_keeps_its_own_text() -> None:
    lines = raw("head", "\t at  spaced   text ", "  ")
    [event] = join_lines(lines)
    assert event.text == "head\n\t at  spaced   text \n  "


def test_an_empty_stream_gives_no_events() -> None:
    assert list(join_lines([])) == []
    assert list(to_events([], 100)) == []


def test_join_lines_is_lazy_and_reads_one_event_ahead_at_most() -> None:
    pulled = 0

    def endless() -> Iterator[RawLine]:
        nonlocal pulled
        for n in range(10**9):
            pulled += 1
            yield RawLine(n, f"line {n}")

    events = join_lines(endless())
    assert next(events).text == "line 0"
    assert next(events).text == "line 1"
    assert pulled <= 4


def test_a_sequence_is_not_consumed_twice_or_modified() -> None:
    lines = raw("head", "  a", "next")
    snapshot = list(lines)
    list(join_lines(lines))
    assert lines == snapshot


FRAGMENTS = [
    "java.lang.IllegalStateException: no connection",
    "panic: boom",
    "goroutine 1 [running]:",
    "main.main()",
    "\t/app/main.go:12 +0x1d",
    "exit status 2",
    "/app/server.js:12",
    "    ^",
    "Error: boom",
    "Node.js v20.11.0",
    "}",
    "2026-01-02 03:04:05 INFO started",
    "2026-01-02 03:04:05 ERROR failed",
    "Traceback (most recent call last):",
    '  File "a.py", line 3, in f',
    "    x()",
    "ValueError: bad value",
    "Caused by: java.io.IOException",
    "\tat com.example.Main.run(Main.java:42)",
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
    "",
    "",
    "   ",
    "plain",
]


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("cap", [1, 2, 3, 7, 50])
def test_join_lines_never_drops_reorders_or_overfills(seed: int, cap: int) -> None:
    rng = random.Random(seed)  # noqa: S311 -- reproducible test data, not security
    lines = raw(*(rng.choice(FRAGMENTS) for _ in range(rng.randint(0, 120))))
    events = list(join_lines(lines, cap))
    assert texts_of(events) == [line.text for line in lines]
    assert all(e.text.count("\n") + 1 <= cap for e in events)
    assert [e.ts_ns for e in events] == sorted(e.ts_ns for e in events)
    assert {e.ts_ns for e in events} <= {line.ts_ns for line in lines}


@pytest.mark.parametrize("cap", [1, 2, 5, 50])
def test_the_corpus_survives_joining_whole(cap: int) -> None:
    lines = raw(*(line for line, _ in CASES))
    events = list(join_lines(lines, cap))
    assert texts_of(events) == [line.text for line in lines]
    assert all(e.text.count("\n") + 1 <= cap for e in events)


# --- to_events -------------------------------------------------------------------------------


def levels_of(events: list[LogEvent]) -> list[Level | None]:
    return [event.level for event in events]


def test_a_line_on_the_other_output_stream_does_not_split_an_event() -> None:
    lines = [
        RawLine(1, "ERROR request failed", True),
        RawLine(2, "Traceback (most recent call last):", True),
        RawLine(3, "INFO served /healthz", False),
        RawLine(4, '  File "app.py", line 3, in handle', True),
        RawLine(5, "ValueError: bad", True),
        RawLine(6, "  indented on stdout", False),
    ]
    events = list(batch_events(lines, 100))
    assert [(e.ts_ns, e.lines) for e in events] == [(1, 4), (3, 2)]
    assert events[0].text.endswith("ValueError: bad") and events[0].level == Level.ERROR


@pytest.mark.parametrize(
    ("head", "level"),
    [
        ('{"level":"error","msg":"', Level.ERROR),
        ('{"time":"2026-01-02T03:04:05Z", "severity": "WARNING", "msg": "', Level.WARNING),
        ('{"lvl":50,"msg":"', Level.ERROR),
        ('{"log":{"level":"critical"},"msg":"', Level.CRITICAL),
        ('{"msg":"', None),
    ],
)
def test_a_json_line_cut_by_the_limit_keeps_a_level_given_before_the_cut(
    head: str, level: Level | None
) -> None:
    line = head + "lorem ipsum " * 3_000 + '", "level": "debug"}'
    [event] = to_events(raw(line), 16_384)
    assert event.text.endswith(TRUNCATED) and event.level == level


def test_each_event_carries_the_time_text_and_line_count() -> None:
    events = list(to_events(raw("INFO one", "  more", "WARN two", ts_ns=77), 100))
    assert events == [
        LogEvent(ts_ns=77, text="INFO one\n  more", level=Level.INFO, lines=2),
        LogEvent(ts_ns=79, text="WARN two", level=Level.WARNING, lines=1),
    ]


def test_to_events_is_lazy() -> None:
    events = to_events((RawLine(n, f"INFO {n}") for n in range(10**9)), 100)
    assert next(events).text == "INFO 0"


def test_lines_are_cleaned_before_they_are_joined() -> None:
    lines = [
        RawLine(1, "\x1b[31mERROR\x1b[0m failed\r\n"),
        RawLine(2, "\x1b[2m  \x1b[0mdetail\x00"),
        RawLine(3, "INFO next"),
    ]
    events = list(to_events(lines, 100))
    assert [e.text for e in events] == ["ERROR failed\n  detail", "INFO next"]
    assert levels_of(events) == [Level.ERROR, Level.INFO]


def test_a_line_that_is_only_escape_sequences_becomes_a_blank_line() -> None:
    events = list(to_events(raw("INFO a", "\x1b[0m", "INFO b"), 100))
    assert [e.text for e in events] == ["INFO a", "", "INFO b"]


def test_text_that_is_not_valid_does_not_raise() -> None:
    lines = [RawLine(1, "ok \udcff\udcfe"), RawLine(2, "\x00\x00\x00")]
    assert [e.text for e in to_events(lines, 100)] == ["ok \ufffd\ufffd", ""]


def test_max_bytes_applies_to_each_line_before_joining() -> None:
    long_line = "a" * 50
    events = list(to_events(raw("ERROR head", " " + long_line, " " + long_line), 12))
    [event] = events
    assert event.text.split("\n") == [
        "ERROR head",
        " " + "a" * 11 + TRUNCATED,
        " " + "a" * 11 + TRUNCATED,
    ]
    assert event.lines == 3


def test_the_level_comes_from_the_first_line_of_the_event() -> None:
    lines = raw("2026-01-02 03:04:05 INFO started", "  ERROR: indented, so a detail")
    [event] = to_events(lines, 100)
    assert event.level == Level.INFO


def test_a_first_line_without_a_level_stays_without_one() -> None:
    [event] = to_events(raw("started", "  ERROR: indented, so a detail"), 100)
    assert event.level is None


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ("2026-01-02 03:04:05 DEBUG x", Level.ERROR),
        ("2026-01-02 03:04:05 INFO x", Level.ERROR),
        ("2026-01-02 03:04:05 WARNING x", Level.ERROR),
        ("2026-01-02 03:04:05 ERROR x", Level.ERROR),
        ("2026-01-02 03:04:05 CRITICAL x", Level.CRITICAL),
        ("2026-01-02 03:04:05 FATAL x", Level.CRITICAL),
        ("something happened", Level.ERROR),
    ],
)
def test_a_traceback_raises_the_event_to_at_least_error(first: str, expected: Level) -> None:
    [event] = to_events(raw(first, *PYTHON_TRACEBACK[1:]), 16384)
    assert event.level == expected


def test_a_traceback_that_starts_the_event_is_an_error() -> None:
    [event] = to_events(raw(*PYTHON_TRACEBACK[1:]), 16384)
    assert event.level == Level.ERROR


def test_a_warning_with_a_java_stack_trace_is_an_error() -> None:
    lines = raw("2026-01-02 03:04:05 [main] WARN c.e.Retry - giving up", *JAVA_TRACE[1:])
    [event] = to_events(lines, 16384)
    assert event.level == Level.ERROR


def test_a_long_event_split_by_the_cap_keeps_the_level_of_its_first_chunk() -> None:
    lines = raw("2026-01-02 03:04:05 INFO big dump", *[f"  value {n}" for n in range(60)])
    events = list(to_events(lines, 16384))
    assert [e.lines for e in events] == [50, 11]
    assert levels_of(events) == [Level.INFO, None]


@pytest.mark.parametrize(
    "indented",
    [
        "  at the end of the day",
        "  at 10:30:15",
        "  at com.example (not a frame)",
        "    a(b.java:12)",
        "    at async Promise.all (index 0)",
    ],
)
def test_an_indented_line_that_only_looks_like_a_frame_does_not_raise_the_level(
    indented: str,
) -> None:
    [event] = to_events(raw("2026-01-02 03:04:05 INFO job scheduled", indented), 100)
    assert event.level == Level.INFO


@pytest.mark.parametrize(
    "frame",
    [
        "\tat com.example.Main.run(Main.java:42)",
        "    at com.example.Main$Inner.<init>(Main.java:7)",
        "\tat java.base/sun.nio.ch.Net.connect0(Native Method)",
        "\tat jdk.internal.reflect.NativeMethodAccessorImpl.invoke(Unknown Source)",
        "    at Object.<anonymous> (/srv/app/index.js:10:15)",
        "    at processTicksAndRejections (node:internal/process/task_queues:95:5)",
    ],
)
def test_stack_frames_in_the_styles_of_java_and_node(frame: str) -> None:
    [event] = to_events(raw("2026-01-02 03:04:05 INFO failure follows", frame), 100)
    assert event.level == Level.ERROR


def test_standard_error_alone_says_nothing_about_level() -> None:
    [plain] = to_events(raw("connection refused", stderr=True), 100)
    assert plain.level is None
    [labelled] = to_events(raw("INFO listening", stderr=True), 100)
    assert labelled.level == Level.INFO
    [from_stdout] = to_events(raw("ERROR boom", stderr=False), 100)
    assert from_stdout.level == Level.ERROR


# --- time bounds -----------------------------------------------------------------------------

SIZE = 200_000


def _repeat(unit: str) -> str:
    return (unit * (SIZE // len(unit) + 1))[:SIZE]


PATHOLOGICAL = {
    "brackets": "[" * SIZE,
    "closing brackets": "]" * SIZE,
    "colons": ":" * SIZE,
    "digits": "1" * SIZE,
    "the word": _repeat("ERROR"),
    "the word spaced": _repeat("ERROR "),
    "mixed": _repeat("[[[[:::::1111111ERROR"),
    "mixed with words": _repeat("[ERROR]:123 ERROR: [warning] "),
    "equals": "=" * SIZE,
    "pairs": _repeat("a="),
    "level keys": _repeat("level=level="),
    "level pairs": _repeat("level=x "),
    "words after an open bracket": _repeat("a[ ERROR "),
    "words inside foreign brackets": _repeat("x[1][ERROR:0 INFO:1] "),
    "bracket groups": _repeat("[a]"),
    "bracket groups and spaces": _repeat("[x] [y][z]ERROR "),
    "closing brackets and words": _repeat("]]ERROR]["),
    "php prefixes": _repeat("PHP Fatal error "),
    "slashes after words": _repeat("ERROR/"),
    "a long token before a level key": "[" * (SIZE - 8) + " level=x",
    "a long token before a quoted key": "a" * (SIZE - 12) + ' x="y" lvl=x',
    "open quotes": _repeat('msg="'),
    "quote pairs": _repeat('a="'),
    "escaped quotes": 'msg="' + "\\" * SIZE,
    "angle brackets": "<" + "1" * SIZE,
    "priority prefixes": _repeat("<3>"),
    "braces": "{" * SIZE,
    "deep json": "{" + "[" * SIZE + "}",
    "deep objects": _repeat('{"a":') + "}",
    "json with a long number": '{"level":"info","n":' + "9" * SIZE + "}",
    "slashes": "/" * SIZE,
    "dots": "." * SIZE,
    "spaces": " " * SIZE,
    "tabs": "\t" * SIZE,
    "escapes": _repeat("\x1b["),
    "operating system commands": _repeat("\x1b]"),
    "unfinished escape": "\x1b[" + "1" * SIZE,
    "unfinished command": "\x1b]" + "x" * SIZE,
    "intermediate bytes": "\x1b" + " " * SIZE,
    "controls": "\x00" * SIZE,
    "invalid utf-8": "\udcff" * SIZE,
    "syslog tags": _repeat("a[1]:["),
    "syslog tags and levels": _repeat("a[1]:[x]"),
    "no-break spaces and brackets": _repeat("\u00a0[x]"),
    "logrus prefixes": _repeat("ERRO[0"),
    "laravel prefixes": _repeat("a.ERROR"),
    "zigbee2mqtt prefixes": _repeat("Zigbee2MQTT:"),
    "klog prefixes": _repeat("E0102 "),
    "dotnet prefixes": _repeat("fail:"),
    "zap fields": _repeat("\terror"),
    "three-letter words": _repeat("WRN"),
}


@pytest.mark.alone
@pytest.mark.parametrize("name", PATHOLOGICAL)
def test_a_pathological_line_is_cleaned_and_levelled_well_inside_a_second(name: str) -> None:
    text = PATHOLOGICAL[name]
    started = time.perf_counter()
    cleaned = clean_text(text, 10 * SIZE)
    detect_level(cleaned)
    [event, *rest] = to_events(raw(text), 10 * SIZE)
    assert time.perf_counter() - started < 1.0
    assert rest == [] and event.lines == 1


@pytest.mark.parametrize(
    "unit", ["at x:", "at a/", "at 1:1:", "at (", "at x(a:1)", "at (a:1:", "(x:1:1"]
)
@pytest.mark.alone
def test_a_pathological_stack_frame_is_levelled_well_inside_a_second(unit: str) -> None:
    frame = "    " + _repeat(unit)
    started = time.perf_counter()
    events = list(to_events(raw("INFO head", frame, frame, "INFO next"), 10 * SIZE))
    assert time.perf_counter() - started < 1.0
    assert [e.lines for e in events] == [3, 1]


@pytest.mark.parametrize(
    ("head", "unit"),
    [
        (["panic: x", "goroutine 1 [running]:"], "(*a)"),
        (["panic: x", "goroutine 1 [running]:"], "a("),
        (["panic: x", "goroutine 1 [running]:"], "(("),
        (["panic: x"], "goroutine 1 ["),
        (["/a.js:1", "x"], "^ "),
        (["/a.js:1", "x", "^", "", "Error: x"], "Node.js v1."),
        ([], "a.js:1"),
        ([], "node:"),
        ([], "a."),
        ([], "a.Exception"),
        (["INFO head"], "a.b"),
        (["INFO head"], "a.Error:"),
    ],
)
@pytest.mark.alone
def test_a_pathological_banner_line_is_joined_well_inside_a_second(
    head: list[str], unit: str
) -> None:
    line = _repeat(unit)
    started = time.perf_counter()
    events = list(to_events(raw(*head, line, line + "x", "\tat a.B.c(B.java:1)"), 10 * SIZE))
    assert time.perf_counter() - started < 1.0
    assert sum(e.lines for e in events) == len(head) + 3


@pytest.mark.parametrize(
    "unit", ["-----", "-----BEGIN PRIVATE KEY-----", "a ", "a= ", "A" * 15 + " ", "Proc-Type:"]
)
@pytest.mark.alone
def test_a_pathological_line_inside_a_key_block_is_joined_well_inside_a_second(unit: str) -> None:
    line = _repeat(unit)
    started = time.perf_counter()
    events = list(to_events(raw(f"{DASHES}BEGIN PRIVATE KEY{DASHES}", line, line + "x"), 10 * SIZE))
    assert time.perf_counter() - started < 1.0
    assert sum(e.lines for e in events) == 3


@pytest.mark.alone
def test_a_cut_json_line_full_of_quotes_is_read_well_inside_a_second() -> None:
    for unit in ('"level":', '"level": "', '"', '{"lvl": 1'):
        line = "{" + _repeat(unit) + TRUNCATED
        started = time.perf_counter()
        list(to_events(raw(line), 10 * SIZE))
        assert time.perf_counter() - started < 1.0


def test_a_flood_of_short_lines_is_joined_in_linear_time() -> None:
    def seconds_for(repeats: int) -> float:
        lines = raw(*(["INFO a", "  b", "", "Caused by: c"] * repeats))
        best = float("inf")
        for _ in range(3):
            started = time.perf_counter()
            events = list(to_events(lines, 100))
            best = min(best, time.perf_counter() - started)
        assert sum(e.lines for e in events) == len(lines)
        return best

    small, large = seconds_for(5_000), seconds_for(20_000)
    # Four times the lines: linear is about four times the time and quadratic sixteen times.
    assert large < 8 * small


def test_the_cleaned_text_of_a_large_line_keeps_its_bound() -> None:
    cleaned = clean_text(b"\x1b[31m" + b"x" * 5_000_000, 16_384)
    assert len(cleaned.encode()) == 16_384 + len(TRUNCATED.encode())


@pytest.mark.parametrize(
    ("text", "inside"),
    [
        ("MIIEowIBAAKCAQEA" + "x7" * 12, True),
        ("ab12==", True),
        ("", True),
        ("-" * 5 + "END RSA " + "PRIVATE KEY" + "-" * 5, True),
        ("MIIEowIBAAKCAQEA" + "x7" * 12 + "\n" + "Ab+/" * 8, True),
        ("a request took 20 ms", False),
        ("MIIEowIBAAKCAQEA" + "x7" * 12 + "\nGET /health 200", False),
    ],
)
def test_may_be_inside_key(text: str, inside: bool) -> None:
    assert may_be_inside_key(text) is inside
