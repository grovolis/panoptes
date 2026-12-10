from panoptes.pipeline.spikes import (
    MIN_HOURS,
    MIN_LINES,
    Grew,
    grew,
    judge,
)

QUIET = [100] * MIN_HOURS


def test_a_stream_logging_far_beyond_its_usual_hours_is_spiking() -> None:
    found = judge(5_000, QUIET)

    assert found is not None
    assert (found.usual, found.times_usual) == (100, 50)


def test_it_must_pass_ten_times_the_median() -> None:
    assert judge(999, QUIET) is None
    assert judge(1_000, QUIET) is not None


def test_it_must_pass_three_times_its_busiest_hour() -> None:
    # A nightly job's own burst is the busiest hour of the week, so its usual run is no spike.
    nightly = [10] * (MIN_HOURS - 7) + [900] * 7

    assert judge(2_000, nightly) is None
    assert judge(2_700, nightly) is not None


def test_a_quiet_stream_needs_a_floor_of_lines() -> None:
    almost_silent = [1] * MIN_HOURS

    assert judge(MIN_LINES - 1, almost_silent) is None
    assert judge(MIN_LINES, almost_silent) is not None


def test_too_few_hours_known_judge_nothing() -> None:
    assert judge(1_000_000, [100] * (MIN_HOURS - 1)) is None


def test_a_silent_usual_is_told_as_one_line_an_hour() -> None:
    found = judge(MIN_LINES, [0] * MIN_HOURS)

    assert found is not None
    assert (found.usual, found.times_usual) == (0, MIN_LINES)


def test_the_patterns_that_grew_most_come_first_with_how_far_beyond_their_rate() -> None:
    found = grew(
        {"a": 4_000, "b": 50, "c": 900, "d": 10},
        usual_per_hour={"a": 40.0, "c": 0.0, "d": 10.0},
        examples={"a": "ERROR retry", "c": "WARN slow", "b": "INFO ok", "d": "x"},
    )

    assert found == [
        Grew("a", 4_000, 100, "ERROR retry"),
        Grew("c", 900, None, "WARN slow"),
        Grew("b", 50, None, "INFO ok"),
    ]
