from hypothesis import given
from hypothesis import strategies as st

from panoptes.store.lanes import (
    CELL_VALUES,
    MARKS,
    MAX_LANE_HOURS,
    Lane,
    Span,
    lane_cells,
    mark_hours,
    outage_spans,
    shades,
)

H = 3_600_000
START = 1_800_000_000_000


def test_the_window_is_three_days_at_most() -> None:
    assert MAX_LANE_HOURS == 72


def test_an_hour_is_marked_when_a_span_overlaps_it() -> None:
    marks = mark_hours(START, 4, [Span(START + H + 1, START + 2 * H + 1, "now")])
    assert marks == [None, "now", "now", None]


def test_a_span_ending_on_an_hours_start_leaves_that_hour() -> None:
    assert mark_hours(START, 3, [Span(START, START + H, "earlier")]) == ["earlier", None, None]
    # One starting on an hour's end does not reach back into it either.
    assert mark_hours(START, 3, [Span(START + H, START + 3 * H, "down")]) == [None, "down", "down"]


def test_the_strongest_mark_wins_whatever_the_order() -> None:
    spans = [
        Span(START, START + 4 * H, "alerted"),
        Span(START + H, START + 3 * H, "earlier"),
        Span(START + 2 * H, START + 4 * H, "now"),
        Span(START + 3 * H, START + 3 * H + 1, "down"),
    ]
    expected = ["alerted", "earlier", "now", "down"]
    assert mark_hours(START, 4, spans) == expected
    assert mark_hours(START, 4, list(reversed(spans))) == expected


def test_spans_are_clipped_to_the_window() -> None:
    spans = [
        Span(START - 10 * H, START + H // 2, "now"),
        Span(START + 2 * H, START + 50 * H, "down"),
        Span(START - 5 * H, START - H, "alerted"),
        Span(START + 9 * H, START + 10 * H, "alerted"),
    ]
    assert mark_hours(START, 3, spans) == ["now", None, "down"]


def test_no_spans_mark_nothing() -> None:
    assert mark_hours(START, 2, []) == [None, None]


def test_an_outage_opened_and_closed() -> None:
    events = [(START, "created"), (START + H, "resolved")]
    assert outage_spans(events, START + 5 * H) == [Span(START, START + H, "down")]


def test_an_outage_still_open_ends_now() -> None:
    assert outage_spans([(START, "created")], START + 5 * H) == [Span(START, START + 5 * H, "down")]


def test_an_outage_that_returned_is_two_spans() -> None:
    events = [
        (START, "created"),
        (START + H, "resolved"),
        (START + 3 * H, "returned"),
        (START + 4 * H, "escalated"),
    ]
    assert outage_spans(events, START + 5 * H) == [
        Span(START, START + H, "down"),
        Span(START + 3 * H, START + 5 * H, "down"),
    ]


def test_a_resolution_with_nothing_open_closes_nothing() -> None:
    # The window can begin after the outage opened, with its resolution the first event read.
    assert outage_spans([(START, "resolved")], START + H) == []


def test_no_events_are_no_outage() -> None:
    assert outage_spans([], START) == []


def test_shades_match_the_web_apps_thirds() -> None:
    assert shades([None, 0, 1, 2, 3, 6]) == [None, 0, 1, 1, 2, 3]
    assert shades([0, 0]) == [0, 0]
    # The web app's own rows, so that a third of the busiest lands in the same shade in both.
    assert shades([1, 3, 4, 6, 7, 9]) == [1, 1, 2, 2, 3, 3]
    assert shades([2, 1, 3, 300, 0, 2]) == [1, 1, 1, 3, 0, 1]


def test_a_mark_wins_over_the_shade() -> None:
    lane = Lane(source_id=1, events=[5, 5, None], marks=["now", None, None], need=None, can_wait=0)
    assert lane_cells(lane) == ("now", "3", None)


@given(
    hours=st.lists(
        st.tuples(
            st.one_of(st.none(), st.integers(min_value=-5, max_value=10_000)),
            st.one_of(st.none(), st.sampled_from(MARKS)),
        ),
        max_size=MAX_LANE_HOURS,
    )
)
def test_every_cell_is_a_known_value(hours: list[tuple[int | None, str | None]]) -> None:
    lane = Lane(
        source_id=1,
        events=[events for events, _ in hours],
        marks=[mark for _, mark in hours],
        need=None,
        can_wait=0,
    )
    cells = lane_cells(lane)
    assert len(cells) == len(hours)
    assert all(cell is None or cell in CELL_VALUES for cell in cells)
