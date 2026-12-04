from panoptes.pipeline.bursts import GAP_MS, Burst, Gather, settle

MIN = 60_000


def test_lines_less_than_the_gap_apart_make_one_burst() -> None:
    gather = Gather()
    for at in (0, 5 * MIN, 24 * MIN):
        gather.add("a", at)
    assert gather.found == {"a": [Burst(0, 24 * MIN, 3)]}


def test_a_gap_of_twenty_minutes_begins_a_new_burst() -> None:
    gather = Gather()
    for at in (0, GAP_MS, GAP_MS + GAP_MS - 1):
        gather.add("a", at)
    assert gather.found["a"] == [Burst(0, 0, 1), Burst(GAP_MS, 2 * GAP_MS - 1, 2)]


def test_a_line_out_of_order_joins_the_last_burst() -> None:
    gather = Gather()
    for at in (0, 60 * MIN, 30 * MIN):
        gather.add("a", at)
    assert gather.found["a"] == [Burst(0, 0, 1), Burst(30 * MIN, 60 * MIN, 2)]


def test_keys_are_gathered_apart() -> None:
    gather = Gather()
    gather.add("", 0)
    gather.add("b", 0)
    gather.add("", 30 * MIN)
    assert gather.found == {
        "": [Burst(0, 0, 1), Burst(30 * MIN, 30 * MIN, 1)],
        "b": [Burst(0, 0, 1)],
    }


def test_settle_carries_the_open_burst_on_and_closes_it_after_a_gap() -> None:
    present = Burst(0, 10 * MIN, 5)
    closed, open_ = settle(present, [Burst(15 * MIN, 20 * MIN, 2)])
    assert closed == []
    assert open_ == Burst(0, 20 * MIN, 7)
    closed, open_ = settle(open_, [Burst(40 * MIN, 41 * MIN, 1), Burst(90 * MIN, 95 * MIN, 3)])
    assert closed == [Burst(0, 20 * MIN, 7), Burst(40 * MIN, 41 * MIN, 1)]
    assert open_ == Burst(90 * MIN, 95 * MIN, 3)


def test_settle_with_nothing_open_begins_at_the_first_line() -> None:
    assert settle(None, [Burst(5, 6, 2)]) == ([], Burst(5, 6, 2))
    assert settle(Burst(1, 2, 1), []) == ([], Burst(1, 2, 1))
