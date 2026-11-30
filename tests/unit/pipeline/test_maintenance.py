import pytest

from panoptes.pipeline.maintenance import (
    CLUSTER_MIN,
    CLUSTER_SPREAD_MS,
    EARLY_MS,
    FACT_CHARS,
    GRACE_MS,
    HOST_WIDE,
    MAX_WINDOW_MS,
    ONE_CONTAINER,
    WINDOW_MS,
    Changed,
    FoundEvent,
    Span,
    Started,
    clean_fact,
    detect_events,
    event_phrase,
    event_words,
    fit,
    reaches,
)

T0 = 1_767_323_045_000
SEC = 1_000


def started(count: int, *, spread: int = 60, by_policy: bool = False) -> list[Started]:
    return [
        Started(i + 1, f"c{i}", T0 + i * spread * SEC // max(count - 1, 1), by_policy)
        for i in range(count)
    ]


def test_constants_are_the_designed_ones() -> None:
    assert (EARLY_MS, WINDOW_MS, GRACE_MS, MAX_WINDOW_MS) == (
        120_000,
        900_000,
        600_000,
        3_600_000,
    )
    assert (CLUSTER_MIN, CLUSTER_SPREAD_MS, FACT_CHARS) == (3, 120_000, 100)
    assert sorted(HOST_WIDE) == [
        "docker_restarted",
        "docker_upgraded",
        "ha_rebooted",
        "ha_updated",
        "host_rebooted",
    ]
    assert sorted(ONE_CONTAINER) == [
        "container_recreated",
        "container_restarted",
        "container_upgraded",
    ]


def test_cluster_with_new_docker_version_is_one_upgrade() -> None:
    items = started(4)
    events = detect_events(
        before={"docker": "1.0.0"},
        after={"docker": "1.1.0"},
        started=items,
        changed=[],
        running=5,
        now_ms=T0 + 600 * SEC,
    )
    assert events == [
        FoundEvent("docker_upgraded", None, T0, {"from": "1.0.0", "to": "1.1.0", "containers": "4"})
    ]


def test_new_kernel_is_reboot_and_folds_docker_change() -> None:
    events = detect_events(
        before={"docker": "1.0.0", "kernel": "6.0.0"},
        after={"docker": "1.1.0", "kernel": "6.0.1"},
        started=started(3),
        changed=[],
        running=3,
        now_ms=T0 + 600 * SEC,
    )
    assert events == [
        FoundEvent(
            "host_rebooted",
            None,
            T0,
            {
                "from": "6.0.0",
                "to": "6.0.1",
                "containers": "3",
                "docker_from": "1.0.0",
                "docker_to": "1.1.0",
            },
        )
    ]


def test_kernel_change_alone_without_cluster_is_at_the_pass() -> None:
    events = detect_events(
        before={"kernel": "6.0.0"},
        after={"kernel": "6.0.1"},
        started=[],
        changed=[],
        running=3,
        now_ms=T0,
    )
    assert events == [
        FoundEvent("host_rebooted", None, T0, {"from": "6.0.0", "to": "6.0.1", "containers": "0"})
    ]


def test_version_change_without_cluster_has_no_containers() -> None:
    events = detect_events(
        before={"docker": "1.0.0"},
        after={"docker": "1.1.0"},
        started=[],
        changed=[],
        running=3,
        now_ms=T0,
    )
    assert events == [
        FoundEvent("docker_upgraded", None, T0, {"from": "1.0.0", "to": "1.1.0", "containers": "0"})
    ]


def test_cluster_without_fact_change_is_docker_restarted() -> None:
    events = detect_events(
        before={"docker": "1.0.0", "kernel": "6.0.0"},
        after={"docker": "1.0.0", "kernel": "6.0.0"},
        started=started(3),
        changed=[],
        running=4,
        now_ms=T0 + 600 * SEC,
    )
    assert events == [FoundEvent("docker_restarted", None, T0, {"containers": "3"})]


def test_small_cluster_is_single_restarts() -> None:
    items = started(2)
    events = detect_events(before={}, after={}, started=items, changed=[], running=10, now_ms=T0)
    assert [(e.kind, e.stream_id, e.at_ms, dict(e.detail)) for e in events] == [
        ("container_restarted", 1, items[0].at_ms, {"name": "c0"}),
        ("container_restarted", 2, items[1].at_ms, {"name": "c1"}),
    ]


def test_cluster_under_half_of_the_running_containers_is_not_one() -> None:
    events = detect_events(
        before={}, after={}, started=started(3), changed=[], running=7, now_ms=T0
    )
    assert [e.kind for e in events] == ["container_restarted"] * 3


def test_cluster_of_exactly_half_counts() -> None:
    events = detect_events(
        before={}, after={}, started=started(3), changed=[], running=6, now_ms=T0
    )
    assert [e.kind for e in events] == ["docker_restarted"]


def test_policy_restart_is_not_maintenance() -> None:
    events = detect_events(
        before={},
        after={},
        started=[Started(1, "web", T0, True)],
        changed=[],
        running=1,
        now_ms=T0,
    )
    assert events == []


def test_a_cluster_of_policy_restarts_alone_is_a_crash_cascade() -> None:
    events = detect_events(
        before={"docker": "1.0.0"},
        after={"docker": "1.0.0"},
        started=started(3, by_policy=True),
        changed=[],
        running=3,
        now_ms=T0,
    )
    assert events == []


def test_one_start_not_by_policy_makes_the_cluster_a_restart() -> None:
    items = [*started(2, by_policy=True), Started(3, "c2", T0 + 30 * SEC, False)]
    events = detect_events(before={}, after={}, started=items, changed=[], running=3, now_ms=T0)
    assert events == [FoundEvent("docker_restarted", None, T0, {"containers": "3"})]


def test_a_cluster_with_a_fact_change_counts_policy_restarts_too() -> None:
    events = detect_events(
        before={"docker": "1.0.0"},
        after={"docker": "1.1.0"},
        started=started(3, by_policy=True),
        changed=[],
        running=3,
        now_ms=T0 + 600 * SEC,
    )
    assert events == [
        FoundEvent("docker_upgraded", None, T0, {"from": "1.0.0", "to": "1.1.0", "containers": "3"})
    ]


def test_starts_far_apart_make_no_cluster() -> None:
    items = [Started(i, f"c{i}", T0 + i * 10 * 60 * SEC, False) for i in range(1, 5)]
    events = detect_events(before={}, after={}, started=items, changed=[], running=4, now_ms=T0)
    assert [e.kind for e in events] == ["container_restarted"] * 4


def test_the_largest_run_is_the_cluster_and_the_rest_restart_alone() -> None:
    near = [Started(i, f"n{i}", T0 + i * 10 * SEC, False) for i in range(1, 4)]
    far = Started(9, "far", T0 + 30 * 60 * SEC, False)
    events = detect_events(
        before={}, after={}, started=[far, *near], changed=[], running=4, now_ms=T0 + 3600 * SEC
    )
    assert [(e.kind, e.stream_id, e.at_ms) for e in events] == [
        ("docker_restarted", None, T0 + 10 * SEC),
        ("container_restarted", 9, far.at_ms),
    ]


def test_ties_take_the_earliest_run() -> None:
    first = [Started(i, f"a{i}", T0 + i * SEC, False) for i in range(1, 4)]
    second = [Started(i + 10, f"b{i}", T0 + 600 * SEC + i * SEC, False) for i in range(1, 4)]
    events = detect_events(
        before={}, after={}, started=[*second, *first], changed=[], running=6, now_ms=T0
    )
    assert events[0] == FoundEvent("docker_restarted", None, T0 + SEC, {"containers": "3"})
    assert sorted(e.stream_id for e in events[1:] if e.stream_id is not None) == [11, 12, 13]


def test_first_facts_make_no_event() -> None:
    assert (
        detect_events(
            before=None, after={"docker": "1.0.0"}, started=[], changed=[], running=1, now_ms=T0
        )
        == []
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({}, {"docker": "1.1.0", "kernel": "6.0.1", "boot": "b2"}),
        ({"docker": "1.0.0", "kernel": "6.0.0", "boot": "b1"}, {}),
        ({"docker": "1.0.0"}, {"kernel": "6.0.1"}),
        ({"kernel": "6.0.0"}, {"boot": "b2"}),
    ],
)
def test_missing_fact_on_either_side_makes_no_event(
    before: dict[str, str], after: dict[str, str]
) -> None:
    assert (
        detect_events(before=before, after=after, started=[], changed=[], running=1, now_ms=T0)
        == []
    )


def test_boot_change_is_ha_rebooted() -> None:
    events = detect_events(
        before={"boot": "b1"}, after={"boot": "b2"}, started=[], changed=[], running=0, now_ms=T0
    )
    assert events == [FoundEvent("ha_rebooted", None, T0, {})]


def test_same_boot_and_first_boot_make_no_event() -> None:
    same = detect_events(
        before={"boot": "b1"}, after={"boot": "b1"}, started=[], changed=[], running=0, now_ms=T0
    )
    first = detect_events(
        before={}, after={"boot": "b1"}, started=[], changed=[], running=0, now_ms=T0
    )
    assert same == first == []


def test_changed_passes_through_with_name() -> None:
    events = detect_events(
        before={},
        after={},
        started=[],
        changed=[
            Changed(4, "web", T0 - 5 * SEC, "container_recreated", {"image": "x"}),
            Changed(5, "core", T0, "ha_updated", {"from": "1.0", "to": "1.1"}),
        ],
        running=2,
        now_ms=T0,
    )
    assert events == [
        FoundEvent("container_recreated", 4, T0 - 5 * SEC, {"image": "x", "name": "web"}),
        FoundEvent("ha_updated", 5, T0, {"from": "1.0", "to": "1.1", "name": "core"}),
    ]


def test_fit_joins_overlapping_and_extends() -> None:
    joined = fit([Span(1, 0, 900_000, 3_600_000)], at_ms=800_000, detected_ms=800_000)
    assert joined == Span(1, 0, 1_700_000, 3_600_000)


def test_fit_joins_an_event_just_before_the_start() -> None:
    joined = fit([Span(1, 200_000, 900_000, 3_600_000)], at_ms=100_000, detected_ms=100_000)
    assert joined.id == 1
    assert joined.start_ms == -20_000
    assert joined.limit_ms == 3_600_000


def test_fit_never_passes_limit() -> None:
    joined = fit([Span(1, 0, 3_400_000, 3_600_000)], at_ms=3_300_000, detected_ms=3_300_000)
    assert joined == Span(1, 0, 3_600_000, 3_600_000)


def test_fit_opens_new_after_limit() -> None:
    made = fit([Span(1, 0, 3_000_000, 3_600_000)], at_ms=3_700_000, detected_ms=3_700_000)
    assert made.id is None
    assert made == Span(None, 3_580_000, 4_600_000, 7_300_000)


def test_fit_opens_new_when_the_event_is_before_every_window() -> None:
    made = fit([Span(1, 1_000_000, 1_900_000, 4_600_000)], at_ms=100_000, detected_ms=100_000)
    assert made.id is None
    assert made.start_ms == -20_000


def test_fit_joins_the_first_open_span_that_fits() -> None:
    joined = fit(
        [Span(1, 0, 900_000, 3_600_000), Span(2, 0, 900_000, 3_600_000)],
        at_ms=500_000,
        detected_ms=500_000,
    )
    assert joined.id == 1


def test_late_detection_extends_from_detection() -> None:
    # An hour and a half late: the event counts from an hour before it was seen.
    made = fit([], at_ms=0, detected_ms=5_400_000)
    assert made == Span(None, 1_680_000, 6_300_000, 9_000_000)


def test_late_detection_extends_an_open_span_to_detection() -> None:
    joined = fit([Span(1, 1_500_000, 2_000_000, 9_000_000)], at_ms=100_000, detected_ms=5_400_000)
    assert joined == Span(1, 1_500_000, 6_300_000, 9_000_000)


def test_an_event_long_before_its_detection_reaches_back_no_further_than_the_limit() -> None:
    week = 7 * 24 * 3_600_000
    detected = 2 * week
    made = fit([], at_ms=detected - week, detected_ms=detected)
    assert made.start_ms == detected - MAX_WINDOW_MS - EARLY_MS
    assert made.end_ms == detected + WINDOW_MS
    assert made.limit_ms == detected + MAX_WINDOW_MS


def test_an_old_event_never_joins_an_old_open_span() -> None:
    week = 7 * 24 * 3_600_000
    old = Span(1, 0, 900_000, 3_600_000)
    made = fit([old], at_ms=100_000, detected_ms=week)
    assert made.id is None
    assert made.start_ms == week - MAX_WINDOW_MS - EARLY_MS


def test_reaches_host_wide_any_source() -> None:
    for kind in sorted(HOST_WIDE):
        assert reaches([(kind, 1)], 2)


def test_reaches_single_container_own_source_only() -> None:
    for kind in sorted(ONE_CONTAINER):
        assert reaches([(kind, 3)], 3)
        assert not reaches([(kind, 3)], 4)


def test_reaches_any_event_of_the_window_may_cover_it() -> None:
    assert reaches([("container_restarted", 3), ("docker_restarted", 1)], 4)
    assert not reaches([], 4)
    assert not reaches([("something_else", 4)], 4)


def test_clean_fact_cuts_and_refuses_control_characters() -> None:
    assert clean_fact("  1.0.0 ") == "1.0.0"
    assert clean_fact("x" * 300) == "x" * FACT_CHARS
    assert clean_fact("a\nb") == "ab"
    assert clean_fact("a\x1b[31mb\x00") == "a[31mb"
    assert clean_fact("a‮b") == "ab"
    assert clean_fact("   ") is None
    assert clean_fact("\x00\n") is None
    assert clean_fact(None) is None
    assert clean_fact(12) is None


@pytest.mark.parametrize(
    ("kind", "detail", "words"),
    [
        (
            "docker_upgraded",
            {"from": "1.0.0", "to": "1.1.0"},
            "Docker upgraded 1.0.0 → 1.1.0 on alpha",
        ),
        (
            "host_rebooted",
            {"from": "6.0.0", "to": "6.0.1"},
            "alpha rebooted (kernel 6.0.0 → 6.0.1)",
        ),
        (
            "host_rebooted",
            {"from": "6.0.0", "to": "6.0.1", "docker_from": "1", "docker_to": "2"},
            "alpha rebooted (kernel 6.0.0 → 6.0.1)",
        ),
        ("docker_restarted", {"containers": "3"}, "Docker restarted, or alpha rebooted"),
        ("container_restarted", {"name": "web"}, "web restarted on alpha"),
        ("container_recreated", {"name": "web"}, "web recreated on alpha"),
        ("container_upgraded", {"name": "web"}, "web moved to a new image on alpha"),
        (
            "ha_updated",
            {"name": "Home Assistant Core", "from": "1.0", "to": "1.1"},
            "Home Assistant Core updated 1.0 → 1.1",
        ),
        ("ha_updated", {"from": "1.0", "to": "1.1"}, "Home Assistant Core updated 1.0 → 1.1"),
        ("ha_rebooted", {}, "Home Assistant OS restarted"),
        ("docker_upgraded", {}, "Docker upgraded on alpha"),
        ("host_rebooted", {}, "alpha rebooted"),
        ("container_restarted", {}, "A container restarted on alpha"),
        ("unknown_kind", {}, "unknown_kind on alpha"),
    ],
)
def test_event_words(kind: str, detail: dict[str, str], words: str) -> None:
    assert event_words(kind, detail, "alpha") == words


@pytest.mark.parametrize(
    ("kind", "detail", "phrase"),
    [
        ("docker_upgraded", {"from": "1", "to": "2"}, "the Docker upgrade on alpha"),
        ("host_rebooted", {"from": "6.0.0", "to": "6.0.1"}, "the reboot of alpha"),
        ("docker_restarted", {"containers": "3"}, "the Docker restart on alpha"),
        ("container_restarted", {"name": "web"}, "the restart of web on alpha"),
        ("container_restarted", {}, "the restart of a container on alpha"),
        ("container_recreated", {"name": "web"}, "the recreation of web on alpha"),
        ("container_upgraded", {"name": "web"}, "the image change of web on alpha"),
        ("ha_updated", {"name": "Home Assistant Core"}, "the Home Assistant update"),
        ("ha_updated", {}, "the Home Assistant update"),
        ("ha_updated", {"name": "Example Add-on"}, "the Example Add-on update"),
        ("ha_rebooted", {}, "the Home Assistant OS restart"),
        ("unknown_kind", {}, "the maintenance on alpha"),
    ],
)
def test_event_phrase(kind: str, detail: dict[str, str], phrase: str) -> None:
    assert event_phrase(kind, detail, "alpha") == phrase


def test_no_stored_facts_blocks_only_the_fact_events() -> None:
    # Nothing to compare the facts with, but restarts and recorded changes stand on their own.
    events = detect_events(
        before=None,
        after={"docker": "1.0.0", "kernel": "6.0.0", "boot": "b1"},
        started=[*started(3), Started(9, "web", T0 + 900 * SEC, False)],
        changed=[Changed(4, "web", T0, "container_recreated", {})],
        running=4,
        now_ms=T0 + 1800 * SEC,
    )
    assert [(e.kind, e.stream_id, e.at_ms) for e in events] == [
        ("docker_restarted", None, T0),
        ("container_restarted", 9, T0 + 900 * SEC),
        ("container_recreated", 4, T0),
    ]
