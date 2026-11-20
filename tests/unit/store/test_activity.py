from panoptes.store.activity import HOURS, hour_series, presence
from panoptes.store.lanes import HOUR_MS, Span

FIRST = 100 * HOUR_MS


def test_hour_series_places_counts_by_hour() -> None:
    counts = {FIRST: 2, FIRST + 23 * HOUR_MS: 5, FIRST - HOUR_MS: 9}
    series = hour_series(FIRST, counts)
    assert len(series) == HOURS == 24
    assert (series[0], series[23], sum(series)) == (2, 5, 7)


def test_presence_marks_each_hour_a_span_touches() -> None:
    within = Span(FIRST + 10 * HOUR_MS + 1, FIRST + 10 * HOUR_MS + 5, "now")
    across = Span(FIRST + 20 * HOUR_MS + 1, FIRST + 22 * HOUR_MS + 1, "now")
    assert presence(FIRST, []) == [False] * 24
    marked = presence(FIRST, [within, across])
    assert [i for i, held in enumerate(marked) if held] == [10, 20, 21, 22]
