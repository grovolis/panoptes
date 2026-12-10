from panoptes.pipeline.linked import LOOKBACK_MS, MAX_LINKED, Linked, Seen, linked

MIN = 60_000
ONSET = 1_767_323_045_000
SOURCE, STREAM = 1, 11


def seen(
    minutes_before: float,
    kind: str = "image_changed",
    source_id: int = SOURCE,
    stream_id: int | None = STREAM,
) -> Seen:
    return Seen(int(ONSET - minutes_before * MIN), kind, source_id, stream_id, {})


def relations(found: list[Linked]) -> list[tuple[str, int]]:
    return [(one.relation, (ONSET - one.change.at_ms) // MIN) for one in found]


def test_changes_on_its_stream_its_host_and_hosts_it_names_are_linked() -> None:
    found = linked(
        ONSET,
        SOURCE,
        STREAM,
        named={3},
        seen=[
            seen(10, stream_id=12),
            seen(30),
            seen(5, source_id=3, stream_id=31),
            seen(1, source_id=4, stream_id=41),
        ],
    )

    assert relations(found) == [("stream", 30), ("host", 10), ("named", 5)]


def test_within_a_relation_the_nearest_comes_first() -> None:
    found = linked(ONSET, SOURCE, STREAM, named=set(), seen=[seen(50), seen(3), seen(20)])

    assert relations(found) == [("stream", 3), ("stream", 20), ("stream", 50)]


def test_only_changes_in_the_lookback_before_it_began_count() -> None:
    found = linked(
        ONSET,
        SOURCE,
        STREAM,
        named=set(),
        seen=[seen(-1), seen(0), seen(LOOKBACK_MS / MIN), seen(LOOKBACK_MS / MIN + 1)],
    )

    assert relations(found) == [("stream", 0), ("stream", LOOKBACK_MS // MIN)]


def test_no_more_than_the_most_are_linked() -> None:
    found = linked(
        ONSET, SOURCE, STREAM, named=set(), seen=[seen(n) for n in range(MAX_LINKED + 3)]
    )

    assert len(found) == MAX_LINKED


def test_only_changes_to_what_runs_count() -> None:
    found = linked(
        ONSET,
        SOURCE,
        STREAM,
        named=set(),
        seen=[seen(1, "checkpoint_reset"), seen(2, "pinned"), seen(3, "updated")],
    )

    assert relations(found) == [("stream", 3)]


def test_a_host_coming_back_counts_for_its_own_issues_and_those_naming_it() -> None:
    own = seen(4, "host_back", stream_id=None)
    named = seen(6, "host_back", source_id=3, stream_id=None)

    found = linked(ONSET, SOURCE, STREAM, named={3}, seen=[own, named])

    assert relations(found) == [("host", 4), ("named", 6)]


def test_an_issue_about_a_host_as_a_whole_links_its_hosts_changes() -> None:
    found = linked(ONSET, SOURCE, None, named=set(), seen=[seen(5, stream_id=12)])

    assert relations(found) == [("host", 5)]


def test_its_own_host_named_in_its_lines_is_still_its_host() -> None:
    found = linked(ONSET, SOURCE, STREAM, named={SOURCE}, seen=[seen(5, stream_id=12)])

    assert relations(found) == [("host", 5)]
