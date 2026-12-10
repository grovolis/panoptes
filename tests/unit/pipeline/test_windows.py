from panoptes.pipeline.normalise import TRUNCATED
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.types import Level, LogEvent
from panoptes.pipeline.windows import (
    AFTER_BYTES,
    BEFORE,
    BEFORE_BYTES,
    LINE_BYTES,
    Tails,
    cut,
    more,
)

MS = 1_000_000
REDACTOR = Redactor()
# Split, so that the source holds no key block for a scanner to find.
KEY_START = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
KEY_BODY = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW"
KEY_END = "-----END OPENSSH PRIVATE KEY-----"


def event(at_ms: int, text: str, level: Level | None = Level.INFO) -> LogEvent:
    return LogEvent(at_ms * MS, text, level, text.count("\n") + 1)


def test_a_window_holds_the_lines_around_its_trigger_in_order() -> None:
    before = [event(1, "starting"), event(2, "connected")]
    trigger = event(3, "ERROR lost the database", Level.ERROR)
    after = [event(4, "retrying"), event(5, "gave up")]

    kept = cut(REDACTOR, before, trigger, after)

    assert kept.lines == [
        (1, "starting"),
        (2, "connected"),
        (3, "ERROR lost the database"),
        (4, "retrying"),
        (5, "gave up"),
    ]
    assert (kept.before, kept.after) == (2, 2)
    assert kept.last_ms == 5


def test_every_line_is_redacted() -> None:
    kept = cut(REDACTOR, [event(1, "login password=hunter2secret")], event(2, "ERROR x"), [])

    assert kept.lines[0] == (1, "login password=[redacted]")


def test_lines_before_the_first_with_a_level_are_left_out() -> None:
    # The start of a block logged a line at a time is what redaction needs to see it whole.
    before = [event(1, KEY_BODY, None), event(2, KEY_END, None), event(3, "next")]

    kept = cut(REDACTOR, before, event(4, "ERROR x"), [])

    assert kept.lines == [(3, "next"), (4, "ERROR x")]
    assert kept.before == 1


def test_a_secret_that_spans_lines_leaves_only_the_trigger() -> None:
    before = [event(1, KEY_START), event(2, KEY_BODY, None), event(3, KEY_END, None)]

    kept = cut(REDACTOR, before, event(4, "ERROR x"), [event(5, "after")])

    assert kept.lines == [(4, "ERROR x")]
    assert (kept.before, kept.after) == (0, 0)
    assert all(KEY_BODY not in text for _, text in kept.lines)


def test_lines_later_than_the_trigger_from_the_tail_are_left_out() -> None:
    # A batch read again after a failed pass finds the tail it left holding its own later lines.
    before = [event(1, "older"), event(9, "from the batch read before")]

    kept = cut(REDACTOR, before, event(5, "ERROR x"), [])

    assert kept.lines == [(1, "older"), (5, "ERROR x")]


def test_each_line_is_cut_to_a_kibibyte() -> None:
    kept = cut(REDACTOR, [event(1, "a" * 5_000)], event(2, "ERROR x"), [])

    text = kept.lines[0][1]
    assert len(text.encode()) <= LINE_BYTES
    assert text.endswith(TRUNCATED)


def test_the_oldest_lines_before_go_first_past_their_budget() -> None:
    lines = [event(i, f"{i:04d} " + "b" * 1_000) for i in range(BEFORE)]

    kept = cut(REDACTOR, lines, event(100, "ERROR x"), [])

    assert sum(len(t.encode()) for _, t in kept.lines[:-1]) <= BEFORE_BYTES
    assert kept.lines[-2][0] == BEFORE - 1
    assert kept.lines[0][0] > 0
    assert kept.before == len(kept.lines) - 1


def test_lines_after_stop_at_their_budget() -> None:
    after = [event(10 + i, "c" * 1_000) for i in range(20)]

    kept = cut(REDACTOR, [], event(1, "ERROR x"), after)

    assert sum(len(t.encode()) for _, t in kept.lines[1:]) <= AFTER_BYTES
    assert kept.after == len(kept.lines) - 1
    assert kept.full


def test_a_window_with_fewer_lines_after_than_it_may_hold_is_not_full() -> None:
    kept = cut(REDACTOR, [], event(1, "ERROR x"), [event(2, "one")])

    assert not kept.full


def test_more_adds_lines_after_the_last_until_the_window_closes() -> None:
    head = [event(4, "already kept"), event(6, "new"), event(8, "newer"), event(30, "too late")]

    added = more(REDACTOR, head, after_ms=5, until_ms=20, room=5, room_bytes=AFTER_BYTES)

    assert added.lines == [(6, "new"), (8, "newer")]
    assert added.last_ms == 8


def test_more_takes_no_more_than_the_room_left() -> None:
    head = [event(i, f"line {i}") for i in range(10, 20)]

    added = more(REDACTOR, head, after_ms=0, until_ms=100, room=3, room_bytes=AFTER_BYTES)

    assert [at for at, _ in added.lines] == [10, 11, 12]


def test_more_redacts_and_leaves_a_spanning_secret_out() -> None:
    head = [event(10, "password=hunter2secret"), event(11, KEY_START)]
    head += [event(12, KEY_BODY, None), event(13, KEY_END, None)]

    added = more(REDACTOR, head, after_ms=0, until_ms=100, room=20, room_bytes=AFTER_BYTES)

    assert added.lines == []


def test_more_skips_a_head_that_starts_without_a_level() -> None:
    head = [event(10, KEY_BODY, None), event(11, "fine")]

    added = more(REDACTOR, head, after_ms=0, until_ms=100, room=20, room_bytes=AFTER_BYTES)

    assert added.lines == [(11, "fine")]


def test_tails_keep_the_last_events_of_each_stream() -> None:
    tails = Tails()
    tails.keep((1, "app"), [event(i, str(i)) for i in range(BEFORE + 5)])

    held = tails.of((1, "app"))

    assert len(held) == BEFORE
    assert held[0].ts_ns == 5 * MS
    assert tails.of((1, "db")) == ()
