from datetime import UTC
from zoneinfo import ZoneInfo

from panoptes.pipeline.drops import (
    HOLD_MS,
    SETTLE_MS,
    DropHost,
    drop_title,
    drop_words,
    shared,
    since,
    until,
)

MIN = 60_000
# 2 March 2026, 09:05 UTC.
START = 1_772_442_300_000


def test_one_host_is_no_drop() -> None:
    assert not shared({1}, set())
    assert shared({1, 2}, set())


def test_a_host_all_the_others_depend_on_is_what_to_look_at() -> None:
    assert not shared({1, 2, 3}, {(2, 1), (3, 1)})
    # One that only some depend on does not explain the rest.
    assert shared({1, 2, 3}, {(2, 1)})
    assert shared({1, 2, 3}, {(2, 9), (3, 9)})


def test_it_settles_after_the_last_host_is_back_and_never_past_the_hold() -> None:
    assert until(START, None) == START + HOLD_MS
    assert until(START, START + 4 * MIN) == START + 4 * MIN + SETTLE_MS
    assert until(START, START + 58 * MIN) == START + HOLD_MS


def test_it_reaches_back_to_the_last_good_read() -> None:
    assert since(START, START - 5 * MIN) == START - 5 * MIN
    # A hub that was down for a day does not take in the day.
    assert since(START, START - 24 * 60 * MIN) == START - 30 * MIN
    assert since(START, START + MIN) == START - MIN


def test_the_title_counts_the_hosts_and_gives_the_owners_time() -> None:
    assert drop_title(4, START, UTC) == "Four hosts dropped off the network at 09:05"
    assert drop_title(12, START, ZoneInfo("Europe/Athens")) == (
        "12 hosts dropped off the network at 11:05"
    )


def test_the_words_say_who_was_back_when_and_where_to_look() -> None:
    hosts = [
        DropHost(1, "nas", START + 2 * MIN, False),
        DropHost(2, "attic", START + 2 * MIN - 1, True),
        DropHost(3, "shed", START + 4 * MIN, False),
        DropHost(4, "barn", None, False),
    ]
    assert drop_words("hub", hosts, START) == [
        "hub lost sight of nas, attic, shed and barn at once.",
        "attic and nas were back within 2 minutes and shed was back within 4 minutes.",
        "barn is still away.",
        "attic came back restarted, which points at the power.",
        "Look first at what they share, such as a switch, a router or the machine they run on, "
        "or at hub's own connection.",
    ]
    assert drop_words(None, hosts[:2], START)[0].startswith("Panoptes lost sight of nas and attic")
