from panoptes.notify.alerts import (
    FOOTER,
    AlertIssue,
    AlertPlace,
    alert_message,
    merged_alert_message,
    rollup_message,
)
from panoptes.notify.message import Item, Message, render

BASE = "https://panoptes.example.org"


def issue(
    issue_id: int, summary: str = "The worker keeps restarting.", topic: str | None = None
) -> AlertIssue:
    return AlertIssue(
        issue_id,
        summary,
        "The queue host refused the connection.",
        "Check that the queue container is running.",
        # Each its own problem unless a test says otherwise.
        topic if topic is not None else f"topic {issue_id}",
    )


def labels(message: Message) -> tuple[str | None, ...]:
    return tuple(s.label for s in message.sections)


def test_one_issue_has_its_summary_cause_step_and_link() -> None:
    m = alert_message("worker", "Docker · nas", [issue(7)], BASE)
    assert m.title == "worker: The worker keeps restarting."
    assert labels(m) == ("Summary", "Likely cause", "Next step", None)
    assert [s.text for s in m.sections[:3]] == [
        "The worker keeps restarting.",
        "The queue host refused the connection.",
        "Check that the queue container is running.",
    ]
    assert all(s.untrusted for s in m.sections)
    assert m.sections[3].text == "On Docker · nas."
    assert m.link == "https://panoptes.example.org/issues/7"


def test_an_issue_of_the_source_itself_names_it_once() -> None:
    m = alert_message("Docker · nas", "Docker · nas", [issue(7)], BASE)
    assert labels(m) == ("Summary", "Likely cause", "Next step")


def test_no_link_without_base_url() -> None:
    m = alert_message("worker", "Docker · nas", [issue(7)], None)
    assert m.link is None
    assert all("/issues/" not in s.text for s in m.sections)


def test_several_problems_each_with_a_link() -> None:
    m = alert_message("worker", "Docker · nas", [issue(7), issue(8, "It ran out of memory.")], BASE)
    assert m.title == "2 problems on worker"
    assert m.link is None
    assert labels(m) == (
        "Summary",
        "Likely cause",
        "Next step",
        "Summary",
        "Likely cause",
        "Next step",
        None,
    )
    assert m.sections[3].text == "It ran out of memory."
    assert m.items == (
        (
            "Problems",
            (
                Item(
                    "The worker keeps restarting.", "worker on Docker · nas", "", f"{BASE}/issues/7"
                ),
                Item("It ran out of memory.", "worker on Docker · nas", "", f"{BASE}/issues/8"),
            ),
        ),
    )
    assert m.footer == FOOTER


def test_several_issues_without_base_url_list_nothing_more() -> None:
    m = alert_message("worker", "Docker · nas", [issue(7), issue(8)], None)
    assert m.items == () and m.link is None


def test_every_alert_says_why_it_came() -> None:
    assert alert_message("worker", "Docker · nas", [issue(7)], BASE).footer == FOOTER
    assert rollup_message([AlertPlace("web", "Docker · nas", (issue(1),))], BASE).footer == FOOTER
    assert FOOTER == "Sent because this channel takes alerts. Change it in Settings, Notifications."


def test_past_ten_problems_the_rest_are_counted() -> None:
    m = alert_message("worker", "Docker · nas", [issue(n) for n in range(1, 14)], None)
    assert m.title == "13 problems on worker"
    assert labels(m).count("Summary") == 10
    assert m.sections[-2].text == "And 3 more problems."
    assert not m.sections[-2].untrusted


def test_texts_are_bounded() -> None:
    long = AlertIssue(1, "s" * 500, "c" * 900, "n" * 900)
    m = alert_message("worker", "Docker · nas", [long], None)
    assert [len(s.text) for s in m.sections[:3]] == [200, 400, 400]


def test_an_issue_without_words_falls_back_to_its_place() -> None:
    m = alert_message("worker", "Docker · nas", [AlertIssue(1, "", "", "")], None)
    assert m.title == "worker: A problem needs attention."


def test_hostile_summary_is_escaped_when_rendered() -> None:
    hostile = "<img src=x onerror=alert(1)> @everyone"
    m = alert_message("<b>worker</b>", "Docker · nas", [issue(7, hostile)], BASE)
    title, body = render(m, "html")
    assert "<img" not in body and "&lt;img" in body
    assert "@\u200beveryone" in body and "@\u200beveryone" in title


def test_rollup_covers_every_held_stream() -> None:
    places = [
        AlertPlace(
            "web",
            "Docker · nas",
            (issue(1, topic="Restarts"), issue(2, "It ran out of memory.", "restarts")),
        ),
        AlertPlace("db", "Docker · nas", (issue(3, "The journal cannot be written."),)),
    ]
    m = rollup_message(places, BASE)
    assert m.title == "2 more problems in the last hour"
    assert [s.text for s in m.sections] == [
        "web on Docker · nas: Restarts (2 issues)",
        "db on Docker · nas: The journal cannot be written.",
    ]
    assert all(s.untrusted and s.label is None for s in m.sections)
    assert m.link == "https://panoptes.example.org/issues"


def test_rollup_of_one_problem_and_of_many_streams() -> None:
    assert rollup_message([AlertPlace("web", "Docker · nas", (issue(1),))], None).title == (
        "1 more problem in the last hour"
    )
    places = [AlertPlace(f"s{n}", "Docker · nas", (issue(n),)) for n in range(25)]
    m = rollup_message(places, None)
    assert m.link is None
    assert len(m.sections) == 21
    assert m.sections[-1].text == "And 5 more problems." and not m.sections[-1].untrusted
    m = rollup_message(places[:21], None)
    assert m.sections[-1].text == "And 1 more problem."


def test_merged_alert_names_each_host() -> None:
    places = [
        AlertPlace("backup", "Docker · nas-a", (issue(1, "The backup cannot write."),)),
        AlertPlace("backup", "Docker · box-b", (issue(2, "The backup repository is locked."),)),
        AlertPlace("Docker · box-c", "Docker · box-c", (issue(3),)),
    ]
    m = merged_alert_message(places, BASE)
    assert m.title == "3 problems on 3 hosts"
    assert m.link is None and m.footer == FOOTER
    assert labels(m) == (None, *(("Summary", "Likely cause", "Next step", None) * 3))
    assert m.sections[0].text == (
        "On Docker · nas-a (backup), Docker · box-b (backup) and Docker · box-c."
    )
    assert [s.text for s in m.sections[1:] if s.label is None] == [
        "On backup on Docker · nas-a.",
        "On backup on Docker · box-b.",
        "On Docker · box-c.",
    ]
    assert all(s.untrusted for s in m.sections)
    assert m.items == (
        (
            "Problems",
            (
                Item(
                    "The backup cannot write.", "backup on Docker · nas-a", "", f"{BASE}/issues/1"
                ),
                Item(
                    "The backup repository is locked.",
                    "backup on Docker · box-b",
                    "",
                    f"{BASE}/issues/2",
                ),
                Item("The worker keeps restarting.", "Docker · box-c", "", f"{BASE}/issues/3"),
            ),
        ),
    )


def test_merged_alert_names_a_hosts_places_together() -> None:
    places = [
        AlertPlace("web", "Docker · nas-a", (issue(1),)),
        AlertPlace("db", "Docker · box-b", (issue(2),)),
        AlertPlace("Docker · nas-a", "Docker · nas-a", (issue(3),)),
        AlertPlace("api", "Docker · nas-a", (issue(4),)),
    ]
    m = merged_alert_message(places, None)
    assert m.sections[0].text == "On Docker · nas-a (web, api) and Docker · box-b (db)."


def test_merged_alert_names_every_host_within_a_small_limit() -> None:
    wordy = "w" * 190
    places = [
        AlertPlace("backup", f"Docker · {host}", (AlertIssue(n, wordy, "c" * 390, "n" * 390),))
        for n, host in enumerate(("nas-a", "box-b", "nas-c"), start=1)
    ]
    for fmt in ("text", "markdown", "html"):
        _, body = render(merged_alert_message(places, BASE), fmt, max_body=1_024)
        assert len(body) <= 1_024
        # Markdown escapes the hyphen.
        shown = body.replace("\\", "")
        assert all(host in shown for host in ("nas-a", "box-b", "nas-c")), fmt


def test_merged_alert_shows_each_place_before_the_cap() -> None:
    places = [
        AlertPlace("web", "Docker · nas-a", tuple(issue(n) for n in range(1, 11))),
        AlertPlace("web", "Docker · box-b", (issue(11, "The other host fails too."),)),
    ]
    m = merged_alert_message(places, BASE)
    assert "Docker · box-b" in m.sections[0].text
    assert "The other host fails too." in [s.text for s in m.sections]
    assert m.sections[-1].text == "And 1 more problem."
    assert [item.link for item in m.items[0][1]][:2] == [f"{BASE}/issues/1", f"{BASE}/issues/11"]


def test_merged_alert_on_one_host_names_it() -> None:
    places = [
        AlertPlace("web", "Docker · nas-a", (issue(1),)),
        AlertPlace("db", "Docker · nas-a", (issue(2),)),
    ]
    assert merged_alert_message(places, None).title == "2 problems on Docker · nas-a"


def test_merged_alert_without_base_url_lists_nothing_more() -> None:
    places = [AlertPlace("web", f"Docker · box-{n}", (issue(n),)) for n in range(2)]
    m = merged_alert_message(places, None)
    assert m.items == () and m.link is None


def test_merged_alert_counts_past_ten_problems() -> None:
    places = [
        AlertPlace("web", "Docker · nas-a", tuple(issue(n) for n in range(1, 8))),
        AlertPlace("web", "Docker · box-b", tuple(issue(n) for n in range(8, 14))),
    ]
    m = merged_alert_message(places, BASE)
    assert m.title == "13 problems on 2 hosts"
    assert labels(m).count("Summary") == 10
    assert m.sections[-1].text == "And 3 more problems." and not m.sections[-1].untrusted
    assert len(m.items[0][1]) == 10


def test_merged_alert_texts_are_bounded() -> None:
    long = AlertIssue(1, "s" * 500, "c" * 900, "n" * 900)
    places = [AlertPlace("web", "Docker · nas-a", (long,)), AlertPlace("db", "x", (issue(2),))]
    m = merged_alert_message(places, None)
    assert [len(s.text) for s in m.sections[1:4]] == [200, 400, 400]


def test_merged_hostile_texts_are_escaped_when_rendered() -> None:
    hostile = "<img src=x onerror=alert(1)> @everyone"
    places = [
        AlertPlace("<b>web</b>", "<i>nas-a</i> @here", (issue(7, hostile),)),
        AlertPlace("db", "Docker · box-b", (issue(8),)),
    ]
    _, body = render(merged_alert_message(places, BASE), "html")
    assert "<img" not in body and "&lt;img" in body
    assert "<b>" not in body and "<i>" not in body
    assert "@\u200beveryone" in body and "@\u200bhere" in body


def camera(issue_id: int) -> AlertIssue:
    return AlertIssue(
        issue_id,
        f"Camera {issue_id} lost its stream.",
        "The bridge dropped its connections.",
        "Restart the camera bridge.",
        "Camera stream dropped" if issue_id % 2 else "camera stream DROPPED",
    )


def test_issues_sharing_a_topic_are_one_problem() -> None:
    m = alert_message("bridge", "Docker · nas", [camera(n) for n in range(1, 14)], BASE)
    assert m.title == "bridge: Camera stream dropped (13 issues)"
    assert labels(m) == ("Summary", "Likely cause", "Next step", None, None)
    assert m.sections[0].text == "Camera 1 lost its stream."
    assert m.sections[3].text == (
        "13 issues: Camera 1 lost its stream.; Camera 2 lost its stream.; "
        "Camera 3 lost its stream. and 10 more."
    )
    assert m.sections[3].untrusted
    assert m.sections[4].text == "On Docker · nas."
    # The first issue's page shows the rest of its topic.
    assert m.link == f"{BASE}/issues/1"
    assert m.items == ()


def test_a_message_is_a_line_for_each_problem_with_its_count() -> None:
    issues = [camera(1), issue(20, "The disk is full.", "Disk full"), camera(3), camera(5)]
    m = alert_message("bridge", "Docker · nas", issues, BASE)
    assert m.title == "2 problems on bridge"
    assert labels(m).count("Summary") == 2
    assert m.sections[3].text == (
        "3 issues: Camera 1 lost its stream.; Camera 3 lost its stream.; Camera 5 lost its stream."
    )
    assert m.items == (
        (
            "Problems",
            (
                Item(
                    "Camera stream dropped",
                    "bridge on Docker · nas",
                    "3 issues",
                    f"{BASE}/issues/1",
                ),
                Item("The disk is full.", "bridge on Docker · nas", "", f"{BASE}/issues/20"),
            ),
        ),
    )


def test_issues_without_a_topic_are_one_problem_of_their_place() -> None:
    issues = [AlertIssue(n, f"Restarted {n} times.", "", "") for n in (1, 2)]
    m = alert_message("worker", "Docker · nas", issues, None)
    assert m.title == "worker: Restarted 1 times. (2 issues)"
    assert m.sections[3].text == "2 issues: Restarted 1 times.; Restarted 2 times."


def test_one_topic_on_several_hosts_names_the_places_compactly() -> None:
    places = [
        AlertPlace("backup", f"Docker · {host}", (issue(n, "The backup cannot write.", "Backup"),))
        for n, host in enumerate(("nas-a", "box-b", "nas-c", "box-d"), start=1)
    ]
    m = merged_alert_message(places, BASE)
    assert m.title == "Backup on 4 hosts (4 issues)"
    assert labels(m).count("Summary") == 1
    assert m.sections[4].text == (
        "4 issues, on backup on Docker · nas-a, backup on Docker · box-b, "
        "backup on Docker · nas-c and 1 more place."
    )
    assert m.link == f"{BASE}/issues/1" and m.items == ()


def test_a_problem_line_is_escaped_when_rendered() -> None:
    hostile = "<img src=x onerror=alert(1)> @everyone"
    issues = [AlertIssue(n, hostile, "", "", "<b>topic</b> @here") for n in (1, 2)]
    for fmt in ("html", "text", "markdown"):
        title, body = render(alert_message("web", "nas", issues, BASE), fmt)
        assert "@\u200beveryone" in body, fmt
        assert "@\u200bhere" in title, fmt
        if fmt == "html":
            assert "<img" not in body and "<b>" not in body


def test_an_observation_that_keeps_coming_back_says_how_often_in_panoptes_s_words() -> None:
    often = "Went offline 9 times in the last 24 hours, the longest for 40 minutes, 2 hours in all."
    flapping = AlertIssue(7, "A lamp is offline.", "", "", episodes=often)
    m = alert_message("Home Assistant · house", "Home Assistant · house", [flapping], BASE)
    assert labels(m) == ("Summary", "Likely cause", "Next step", "How often")
    assert (m.sections[3].text, m.sections[3].untrusted) == (often, False)
