from dataclasses import replace
from typing import Any

import pytest

from panoptes.pipeline.observations import (
    Episodes,
    Observation,
    Spell,
    StreamSnapshot,
    docker_observations,
    episode_sentence,
    episodes,
    lasted,
    stream_changes,
)
from panoptes.sources.base import ContainerState, StreamInfo
from panoptes.store.settings import PipelineSettings

MIN = 60_000
T0 = 1_767_323_045_000
S = PipelineSettings()


def info(**state: Any) -> StreamInfo:
    container: dict[str, Any] = {
        "container_id": "c" * 64,
        "image_id": "sha256:" + "ab" * 32,
        "created_ms": T0 - 60 * MIN,
    }
    for name in tuple(state):
        if name in container:
            container[name] = state.pop(name)
    fields: dict[str, Any] = {
        "status": "running",
        "health": None,
        "restart_count": 0,
        "oom_killed": False,
        "exit_code": None,
        "finished_ms": None,
    }
    fields.update(state)
    return StreamInfo(
        key="app",
        name="app",
        image="example/app:1.0",
        log_driver="json-file",
        logs_available=True,
        ignored=False,
        tty=False,
        state=ContainerState(**fields),
        **container,
    )


def keys(observations: list[Observation]) -> list[str]:
    return [o.key for o in observations]


def runs(*steps: tuple[int, StreamInfo]) -> list[list[Observation]]:
    """Each step's observations, with the snapshot carried from one step to the next."""
    previous: StreamSnapshot | None = None
    seen = []
    for now_ms, stream in steps:
        found, previous = docker_observations(previous, stream, now_ms=now_ms, settings=S)
        seen.append(found)
    return seen


def test_a_healthy_running_container_raises_nothing() -> None:
    found, snapshot = docker_observations(None, info(), now_ms=T0, settings=S)
    assert found == []
    assert snapshot == StreamSnapshot(
        restart_count=0,
        restart_samples=((T0, 0),),
        unhealthy_since_ms=None,
        finished_ms=None,
        container_id="c" * 64,
        image_id="sha256:" + "ab" * 32,
        created_ms=T0 - 60 * MIN,
        status="running",
        first_seen_ms=T0,
    )


def test_unhealthy_is_raised_only_once_it_has_lasted_the_threshold() -> None:
    sick = info(health="unhealthy")
    seen = runs((T0, sick), (T0 + 4 * MIN, sick), (T0 + 5 * MIN, sick), (T0 + 6 * MIN, sick))
    assert [keys(f) for f in seen] == [[], [], ["unhealthy"], ["unhealthy"]]
    [unhealthy] = seen[2]
    assert unhealthy.hard_rule and "5 minutes" in unhealthy.detail


def test_recovering_health_restarts_the_unhealthy_clock() -> None:
    sick, well = info(health="unhealthy"), info(health="healthy")
    seen = runs((T0, sick), (T0 + 3 * MIN, well), (T0 + 4 * MIN, sick), (T0 + 8 * MIN, sick))
    assert [keys(f) for f in seen] == [[], [], [], []]


def test_a_recreated_container_starts_its_own_unhealthy_clock() -> None:
    sick = info(health="unhealthy")
    seen = runs((T0, sick), (T0 + 6 * MIN, replace(sick, container_id="d" * 64)))
    assert [keys(f) for f in seen] == [[], []]


def test_restart_loop_needs_the_rise_within_the_window() -> None:
    seen = runs(
        (T0, info(restart_count=0)),
        (T0 + 5 * MIN, info(restart_count=3)),
        (T0 + 10 * MIN, info(restart_count=3)),
        (T0 + 15 * MIN, info(restart_count=3)),
    )
    assert [keys(f) for f in seen] == [[], ["restart_loop"], [], []]
    [loop] = seen[1]
    assert loop.hard_rule and "3 times" in loop.detail


def test_a_slow_rise_is_not_a_restart_loop() -> None:
    seen = runs(
        (T0, info(restart_count=0)),
        (T0 + 6 * MIN, info(restart_count=2)),
        (T0 + 12 * MIN, info(restart_count=3)),
        (T0 + 18 * MIN, info(restart_count=4)),
    )
    assert [keys(f) for f in seen] == [[], [], [], []]


def test_restarts_counted_before_the_first_sighting_are_not_a_loop() -> None:
    found, _ = docker_observations(None, info(restart_count=40), now_ms=T0, settings=S)
    assert found == []


def test_a_recreated_container_does_not_compare_its_restarts_with_the_old_one() -> None:
    seen = runs(
        (T0, info(restart_count=9)),
        (T0 + 5 * MIN, info(restart_count=0, container_id="d" * 64)),
        (T0 + 6 * MIN, info(restart_count=2, container_id="d" * 64)),
    )
    assert [keys(f) for f in seen] == [[], [], []]


def test_samples_older_than_the_window_are_dropped() -> None:
    previous = StreamSnapshot(
        restart_count=1,
        restart_samples=((T0 - 30 * MIN, 0), (T0 - 20 * MIN, 1), (T0 - 5 * MIN, 1)),
        unhealthy_since_ms=None,
        finished_ms=None,
        container_id="c" * 64,
        image_id="sha256:" + "ab" * 32,
        created_ms=T0 - 60 * MIN,
        status="running",
    )
    _, snapshot = docker_observations(previous, info(restart_count=1), now_ms=T0, settings=S)
    assert snapshot.restart_samples == ((T0 - 5 * MIN, 1), (T0, 1))


def stopped(code: int, **state: Any) -> StreamInfo:
    return info(status="exited", exit_code=code, finished_ms=T0 - MIN, **state)


def test_a_non_zero_exit_is_observed_but_not_a_hard_rule() -> None:
    [found] = runs((T0, stopped(1)))
    [exited] = found
    assert (exited.key, exited.hard_rule) == ("exited", False)
    assert "code 1" in exited.detail


def test_a_clean_exit_and_a_running_container_raise_nothing() -> None:
    assert runs((T0, stopped(0)), (T0 + MIN, info(exit_code=None))) == [[], []]


def test_out_of_memory_is_raised_once_per_stop() -> None:
    killed = stopped(137, oom_killed=True)
    later_stop = replace(
        killed, state=replace(killed.state, finished_ms=T0 + 2 * MIN, status="exited")
    )
    seen = runs((T0, killed), (T0 + MIN, killed), (T0 + 3 * MIN, later_stop))
    assert [sorted(keys(f)) for f in seen] == [
        ["exited", "oom_killed"],
        ["exited"],
        ["exited", "oom_killed"],
    ]
    assert next(o for o in seen[0] if o.key == "oom_killed").hard_rule


def test_a_kill_is_an_event_and_every_other_finding_a_state_that_lasts() -> None:
    every = runs((T0, stopped(137, oom_killed=True, health="unhealthy", restart_count=5)))[0]
    assert {o.key: o.lasting for o in every}["oom_killed"] is False
    assert all(o.lasting for o in every if o.key != "oom_killed")


def test_an_old_kill_seen_for_the_first_time_is_not_raised() -> None:
    long_ago = info(status="exited", exit_code=137, oom_killed=True, finished_ms=T0 - 25 * 60 * MIN)
    found, _ = docker_observations(None, long_ago, now_ms=T0, settings=S)
    assert keys(found) == []


def test_a_stop_older_than_the_first_read_is_never_raised() -> None:
    # Stopped by hand long before Panoptes first saw it: not news then, nor on later runs.
    old = info(status="exited", exit_code=143, finished_ms=T0 - 20 * 30 * 24 * 60 * MIN)
    assert runs((T0, old), (T0 + 5 * MIN, old), (T0 + 48 * 60 * MIN, old)) == [[], [], []]


def test_a_stop_within_the_first_read_is_raised_on_every_run_while_it_lasts() -> None:
    recent = stopped(1)
    seen = runs((T0, recent), (T0 + 5 * MIN, recent), (T0 + 48 * 60 * MIN, recent))
    assert [keys(found) for found in seen] == [["exited"], ["exited"], ["exited"]]


def test_out_of_memory_without_a_stop_time_is_not_raised() -> None:
    assert runs((T0, info(oom_killed=True))) == [[]]


def test_the_last_stop_time_is_kept_while_the_container_runs_again() -> None:
    _, first = docker_observations(None, stopped(1), now_ms=T0, settings=S)
    _, second = docker_observations(first, info(), now_ms=T0 + MIN, settings=S)
    assert second.finished_ms == T0 - MIN


def test_every_observation_has_a_title_and_a_detail() -> None:
    every = runs((T0, stopped(137, oom_killed=True, health="unhealthy", restart_count=5)))[0]
    for observation in every:
        assert observation.title and observation.detail


def changes(previous: StreamSnapshot | None, stream: StreamInfo, now_ms: int = T0) -> list[Any]:
    return stream_changes(previous, stream, now_ms=now_ms, settings=S)


def test_first_sighting_of_an_old_container_records_no_change() -> None:
    assert changes(None, info(created_ms=T0 - 30 * 24 * 60 * MIN)) == []


def test_first_sighting_of_a_container_just_outside_the_window_records_no_change() -> None:
    window = S.first_read_hours * 60 * MIN
    assert changes(None, info(created_ms=T0 - window - 1)) == []
    assert len(changes(None, info(created_ms=T0 - window))) == 1


def test_first_sighting_of_a_new_container_records_its_creation() -> None:
    created = T0 - 10 * MIN
    assert changes(None, info(created_ms=created)) == [
        (created, "created", {"container_id": "c" * 64, "image": "example/app:1.0"})
    ]


def test_an_unchanged_container_is_no_change() -> None:
    _, snapshot = docker_observations(None, info(), now_ms=T0, settings=S)
    assert changes(snapshot, info()) == []


def test_a_recreated_container_records_created_at_its_creation_time() -> None:
    _, snapshot = docker_observations(None, info(), now_ms=T0, settings=S)
    recreated = info(container_id="d" * 64, created_ms=T0 - 2 * MIN)
    assert changes(snapshot, recreated) == [
        (T0 - 2 * MIN, "created", {"container_id": "d" * 64, "image": "example/app:1.0"})
    ]


@pytest.mark.parametrize("created_ms", [0, -1, T0 + 1, T0 + 60 * MIN])
def test_a_recreation_at_an_unreadable_or_future_time_is_recorded_at_the_pass(
    created_ms: int,
) -> None:
    _, snapshot = docker_observations(None, info(), now_ms=T0, settings=S)
    recreated = info(container_id="d" * 64, created_ms=created_ms)
    swapped = info(container_id="d" * 64, image_id="sha256:" + "cd" * 32, created_ms=created_ms)
    assert [at for at, _, _ in changes(snapshot, recreated)] == [T0]
    assert [at for at, _, _ in changes(snapshot, swapped)] == [T0]


def test_first_sighting_of_a_container_made_in_the_future_is_recorded_at_the_pass() -> None:
    assert [at for at, _, _ in changes(None, info(created_ms=T0 + 5 * MIN))] == [T0]


def test_first_sighting_of_a_container_of_unknown_age_records_no_change() -> None:
    assert changes(None, info(created_ms=0)) == []


def test_a_new_image_records_image_changed() -> None:
    _, snapshot = docker_observations(None, info(), now_ms=T0, settings=S)
    swapped = info(container_id="d" * 64, image_id="sha256:" + "cd" * 32, created_ms=T0 - 2 * MIN)
    assert changes(snapshot, swapped) == [
        (
            T0 - 2 * MIN,
            "image_changed",
            {
                "container_id": "d" * 64,
                "image": "example/app:1.0",
                "previous_image_id": "sha256:" + "ab" * 32,
                "image_id": "sha256:" + "cd" * 32,
            },
        )
    ]


def home_assistant(version: str) -> StreamInfo:
    return replace(
        info(container_id="core", image_id=version, created_ms=0),
        key="core",
        name="Home Assistant Core",
        image="Home Assistant Core",
        log_driver="journal",
        kind="ha_core",
    )


def test_a_new_version_of_a_stream_that_is_not_a_container_records_updated() -> None:
    _, snapshot = docker_observations(None, home_assistant("2026.11.1"), now_ms=T0, settings=S)
    later = T0 + 5 * MIN
    assert changes(snapshot, home_assistant("2026.11.2"), later) == [
        (later, "updated", {"from": "2026.11.1", "to": "2026.11.2"})
    ]
    assert changes(snapshot, home_assistant("2026.11.1"), later) == []


def test_a_first_sighting_of_a_stream_that_is_not_a_container_records_no_change() -> None:
    assert changes(None, home_assistant("2026.11.1")) == []


@pytest.mark.parametrize(("before", "after"), [("", "2026.11.2"), ("2026.11.1", "")])
def test_a_version_not_known_on_either_side_is_no_update(before: str, after: str) -> None:
    _, snapshot = docker_observations(None, home_assistant(before), now_ms=T0, settings=S)
    assert changes(snapshot, home_assistant(after), T0 + MIN) == []


def test_a_version_that_reads_as_empty_for_one_pass_keeps_the_last_known() -> None:
    _, known = docker_observations(None, home_assistant("2026.11.1"), now_ms=T0, settings=S)
    _, unread = docker_observations(known, home_assistant(""), now_ms=T0 + MIN, settings=S)
    assert unread.image_id == "2026.11.1"
    later = T0 + 2 * MIN
    assert changes(unread, home_assistant("2026.11.2"), later) == [
        (later, "updated", {"from": "2026.11.1", "to": "2026.11.2"})
    ]


def test_a_container_s_image_is_never_carried_over() -> None:
    _, known = docker_observations(None, info(), now_ms=T0, settings=S)
    _, unread = docker_observations(known, info(image_id=""), now_ms=T0 + MIN, settings=S)
    assert unread.image_id == ""


def test_the_snapshot_carries_the_container_start_time() -> None:
    _, first = docker_observations(None, info(started_ms=T0 - MIN), now_ms=T0, settings=S)
    assert first.started_ms == T0 - MIN
    # A recreated container takes its own start, not the one before it.
    again = info(started_ms=T0 + MIN, container_id="d" * 64)
    _, second = docker_observations(first, again, now_ms=T0 + 2 * MIN, settings=S)
    assert second.started_ms == T0 + MIN


def test_a_stream_with_no_start_time_has_none() -> None:
    _, snapshot = docker_observations(None, info(), now_ms=T0, settings=S)
    assert snapshot.started_ms is None


# --- episodes ------------------------------------------------------------------------------------

HOUR = 60 * MIN
DAY = 24 * HOUR


def test_episodes_count_the_spells_that_began_in_the_period() -> None:
    spells = [
        Spell(T0 - 2 * DAY, T0 - 2 * DAY + 10 * MIN, open=False),
        Spell(T0 + HOUR, T0 + HOUR + 40 * MIN, open=False),
        Spell(T0 + 3 * HOUR, T0 + 3 * HOUR + 5 * MIN, open=False),
        Spell(T0 + 5 * HOUR, T0 + 6 * HOUR, open=True),
    ]
    assert episodes(spells, T0, T0 + DAY) == Episodes(
        times=3, longest_ms=60 * MIN, held_ms=105 * MIN, ongoing=True
    )


def test_a_spell_that_began_before_the_period_counts_only_its_part_within() -> None:
    spells = [Spell(T0 - HOUR, T0 + 30 * MIN, open=False)]
    assert episodes(spells, T0, T0 + DAY) == Episodes(
        times=0, longest_ms=30 * MIN, held_ms=30 * MIN, ongoing=False
    )


def test_no_spell_in_the_period_is_no_episode() -> None:
    assert episodes([Spell(T0 - DAY, T0 - DAY, open=False)], T0, T0 + DAY) == Episodes()


@pytest.mark.parametrize(
    ("ms", "words"),
    [
        (0, "under a minute"),
        (59_000, "under a minute"),
        (MIN, "1 minute"),
        (40 * MIN, "40 minutes"),
        (HOUR, "1 hour"),
        (2 * HOUR + 10 * MIN, "2 hours 10 minutes"),
        (DAY + 3 * HOUR + 5 * MIN, "1 day 3 hours"),
        (3 * DAY, "3 days"),
    ],
)
def test_lasted_says_a_length_in_words(ms: int, words: str) -> None:
    assert lasted(ms) == words


def test_a_finding_that_keeps_coming_back_says_how_often_and_for_how_long() -> None:
    found = Episodes(times=9, longest_ms=40 * MIN, held_ms=2 * HOUR + 10 * MIN, ongoing=False)
    assert episode_sentence("device_offline:abc", found, "in the last 24 hours") == (
        "Went offline 9 times in the last 24 hours, the longest for 40 minutes, "
        "2 hours 10 minutes in all."
    )
    assert episode_sentence("unhealthy", found, "today") == (
        "Became unhealthy 9 times today, the longest for 40 minutes, 2 hours 10 minutes in all."
    )
    said = episode_sentence("repair:x:y", found, "today")
    assert said is not None and said.startswith("Came and went 9 times today")


def test_one_episode_or_an_event_has_no_sentence() -> None:
    once = Episodes(times=1, longest_ms=40 * MIN, held_ms=40 * MIN, ongoing=True)
    assert episode_sentence("device_offline:abc", once, "today") is None
    kills = Episodes(times=3, longest_ms=0, held_ms=0, ongoing=False)
    assert episode_sentence("oom_killed", kills, "today") == "Happened 3 times today."
