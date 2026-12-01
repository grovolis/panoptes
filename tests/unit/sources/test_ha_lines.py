from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from panoptes.pipeline.types import RawLine
from panoptes.sources.home_assistant import line_time, parse_lines

LONDON = ZoneInfo("Europe/London")
TOKYO = ZoneInfo("Asia/Tokyo")


def ns(year: int, month: int, day: int, hour: int, minute: int, second: int, nanos: int = 0) -> int:
    moment = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    return int(moment.timestamp()) * 1_000_000_000 + nanos


# The pass's start: after the lines' times, and within a day of them.
START_NS = ns(2026, 11, 17, 0, 0, 0)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # The host's journal, with microseconds and an offset.
        (
            "2026-11-16T08:00:01.250000+00:00 ha-example systemd[1]: started",
            ns(2026, 11, 16, 8, 0, 1, nanos=250_000_000),
        ),
        # Home Assistant's own format, behind a colour code, with milliseconds and no zone.
        (
            "\x1b[31m2026-11-16 08:00:01.500 ERROR (MainThread) [example] failed\x1b[0m",
            ns(2026, 11, 16, 8, 0, 1, nanos=500_000_000),
        ),
        ("2026-11-16T08:00:01Z add-on line", ns(2026, 11, 16, 8, 0, 1)),
        ("2026-11-16T10:00:01+02:00 add-on line", ns(2026, 11, 16, 8, 0, 1)),
        ("2026-11-16T10:00:01+0200 add-on line", ns(2026, 11, 16, 8, 0, 1)),
        (
            "2026-11-16 08:00:01,123456789 python logging",
            ns(2026, 11, 16, 8, 0, 1, nanos=123_456_789),
        ),
    ],
)
def test_a_line_takes_the_time_it_starts_with(line: str, expected: int) -> None:
    assert line_time(line, LONDON) == expected


def test_a_time_without_a_zone_is_in_the_sources_zone() -> None:
    # British Summer Time, an hour ahead of UTC.
    assert line_time("2026-07-01 12:00:00 INFO summer", LONDON) == ns(2026, 7, 1, 11, 0, 0)
    assert line_time("2026-07-01 12:00:00 INFO summer", TOKYO) == ns(2026, 7, 1, 3, 0, 0)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "[08:00:01] INFO: an add-on's own clock, without a date",
        "Traceback (most recent call last):",
        "  2026-11-16 08:00:01 indented, so not where the line starts",
        "2026-13-16 08:00:01 no thirteenth month",
        "2026-11-16 25:00:01 no twenty-fifth hour",
        "s6-rc: info: service example successfully started",
        "2026-11-16 08:00:01+24:00 an offset of a whole day",
        "2026-11-16 08:00:01+99:99 an offset no clock has",
        "2026-11-16 08:00:01-25 another",
        "2026-02-30 08:00:01 a day February lacks",
    ],
)
def test_a_line_without_a_leading_date_and_time_has_none(line: str) -> None:
    assert line_time(line, LONDON) is None


def test_a_line_without_a_time_takes_the_time_of_the_line_before() -> None:
    text = (
        "Synthetic warning before any time\n"
        "\x1b[31m2026-11-16 08:00:01.000 ERROR (MainThread) [example] failed\x1b[0m\n"
        "Traceback (most recent call last):\n"
        '  File "/usr/src/example/component.py", line 10, in update\n'
        "2026-11-16T08:00:05Z next\n"
        "  continued\n"
    )
    lines, cut = parse_lines(text, LONDON, start_ns=START_NS, max_line_bytes=1024)
    error, later = ns(2026, 11, 16, 8, 0, 1), ns(2026, 11, 16, 8, 0, 5)
    assert lines == [
        RawLine(START_NS, "Synthetic warning before any time"),
        RawLine(error, "2026-11-16 08:00:01.000 ERROR (MainThread) [example] failed"),
        RawLine(error, "Traceback (most recent call last):"),
        RawLine(error, '  File "/usr/src/example/component.py", line 10, in update'),
        RawLine(later, "2026-11-16T08:00:05Z next"),
        RawLine(later, "  continued"),
    ]
    assert not cut


def test_an_empty_line_inside_the_body_is_kept_and_the_final_newline_is_not_a_line() -> None:
    lines, _ = parse_lines("one\n\ntwo\n", UTC, start_ns=START_NS, max_line_bytes=1024)
    assert [line.text for line in lines] == ["one", "", "two"]
    assert parse_lines("", UTC, start_ns=START_NS, max_line_bytes=1024) == ([], False)


def test_a_long_line_is_cut_to_the_line_cap() -> None:
    [line], _ = parse_lines("x" * 100 + "\n", UTC, start_ns=START_NS, max_line_bytes=10)
    assert line.text == "x" * 10 + "…[truncated]"


def test_the_byte_cap_keeps_whole_lines_and_always_the_first() -> None:
    text = "".join(f"line {n}\n" for n in range(10))
    lines, cut = parse_lines(text, UTC, start_ns=START_NS, max_line_bytes=1024, max_bytes=20)
    assert [line.text for line in lines] == ["line 0", "line 1", "line 2"]
    assert cut
    lines, cut = parse_lines("a long first line\n", UTC, start_ns=0, max_line_bytes=99, max_bytes=1)
    assert [line.text for line in lines] == ["a long first line"]
    assert not cut


@pytest.mark.parametrize(
    "line",
    [
        "1999-12-31T23:59:59Z before 2000",
        "2026-11-18T00:00:01Z more than a day after the pass",
        "9999-12-31T23:59:59Z the far future",
        "0001-01-01T00:00:00+14:00 before the first year begins anywhere",
    ],
)
def test_a_time_out_of_bounds_is_taken_for_no_time(line: str) -> None:
    start = ns(2026, 11, 17, 0, 0, 0)
    text = f"2026-11-16T08:00:00Z before\n{line}\n"
    lines, _ = parse_lines(text, UTC, start_ns=start, max_line_bytes=1024)
    assert [entry.ts_ns for entry in lines] == [ns(2026, 11, 16, 8, 0, 0)] * 2
    assert line_time(line, UTC) is not None


def local_ns(moment: datetime) -> int:
    return int(moment.timestamp()) * 1_000_000_000


# The dates below are in July, when London is an hour ahead of UTC, so that a local time
# is told apart from UTC.
def test_go_style_date_is_read() -> None:
    expected = local_ns(datetime(2026, 7, 17, 2, 23, 26, tzinfo=LONDON))
    assert line_time("2026/07/17 02:23:26 something", LONDON) == expected


def test_go_style_date_takes_a_fraction_and_a_zone() -> None:
    assert line_time("2026/07/17 02:23:26.5 x", UTC) == ns(
        2026, 7, 17, 2, 23, 26, nanos=500_000_000
    )
    assert line_time("2026/07/17 02:23:26Z x", LONDON) == ns(2026, 7, 17, 2, 23, 26)


def test_iso_date_after_a_bracket_is_read() -> None:
    assert line_time("[2026-07-18T06:04:02Z INFO x] y", LONDON) == ns(2026, 7, 18, 6, 4, 2)
    assert line_time("[2026-07-18 06:04:02 INFO x]", LONDON) == local_ns(
        datetime(2026, 7, 18, 6, 4, 2, tzinfo=LONDON)
    )


def test_go_style_date_after_a_bracket_is_read() -> None:
    expected = local_ns(datetime(2026, 7, 17, 2, 23, 26, tzinfo=LONDON))
    assert line_time("[2026/07/17 02:23:26] x", LONDON) == expected


def test_a_bracket_after_a_colour_code_is_read() -> None:
    assert line_time("\x1b[32m[2026-07-18T06:04:02Z] x", LONDON) == ns(2026, 7, 18, 6, 4, 2)


@pytest.mark.parametrize(
    "line",
    [
        "[[2026-07-18T06:04:02Z] x",
        "[2026-13-45T06:04:02 x",
        "26/11/17 02:23:26 x",
        "2026/07/17T02:23:26 the Go form has no T",
        "2026/11-17 02:23:26 mixed separators",
        "2026-11/17 02:23:26 mixed separators",
        "2026/13/17 02:23:26 no thirteenth month",
    ],
)
def test_forms_that_are_not_a_date_have_none(line: str) -> None:
    assert line_time(line, LONDON) is None


def test_parse_lines_dates_go_style_history() -> None:
    text = "2026/11/16 08:00:01 first\n2026/11/16 08:00:02 second\n2026/11/16 08:00:03 third\n"
    lines, cut = parse_lines(
        text, UTC, start_ns=START_NS, max_line_bytes=1024, lead_from_first=True
    )
    assert not cut
    assert [line.ts_ns for line in lines] == [
        ns(2026, 11, 16, 8, 0, 1),
        ns(2026, 11, 16, 8, 0, 2),
        ns(2026, 11, 16, 8, 0, 3),
    ]
