from panoptes.api.logs import _sampled, _spread


def test_a_read_within_the_limit_is_kept_whole() -> None:
    assert _sampled([0, 1, 2], ["a", "a", "b"], 3) == [0, 1, 2]


def test_rounding_up_the_rare_is_given_back_by_the_common() -> None:
    shapes = ["rare1", "rare2", "rare3"] + ["noise"] * 7
    # Each rare pattern rounds up to one, so the noise keeps only what is left, spread back from
    # its newest.
    assert _sampled(list(range(10)), shapes, 5) == [0, 1, 2, 6, 9]


def test_more_patterns_than_room_keeps_the_rarest_and_newest() -> None:
    shapes = ["a", "b", "b", "c", "c", "c"]
    assert _sampled(list(range(6)), shapes, 2) == [0, 2]


def test_a_patterns_share_is_spread_over_the_period() -> None:
    assert _sampled(list(range(12)), ["noise"] * 12, 4) == [3, 5, 8, 11]


def test_a_share_as_large_as_its_pattern_keeps_each_line_once() -> None:
    assert _spread([4, 7], 2) == [4, 7]
    assert _spread([1, 2, 3], 3) == [1, 2, 3]
    assert _spread([1, 2, 3], 5) == [1, 2, 3]


def test_a_sample_never_shows_a_line_twice() -> None:
    # The rare pattern's share rounds up to both its lines.
    kept = _sampled(list(range(6)), ["a", "a", "b", "b", "b", "b"], 5)
    assert kept == [0, 1, 3, 4, 5]
    assert len(set(kept)) == len(kept)
