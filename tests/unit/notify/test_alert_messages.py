from panoptes.notify.alerts import FOOTER, AlertIssue, AlertPlace, alert_message, rollup_message
from panoptes.notify.message import Item, Message, render

BASE = "https://panoptes.example.org"


def issue(issue_id: int, summary: str = "The worker keeps restarting.") -> AlertIssue:
    return AlertIssue(
        issue_id,
        summary,
        "The queue host refused the connection.",
        "Check that the queue container is running.",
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


def test_several_issues_each_with_a_link() -> None:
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


def test_past_ten_issues_the_rest_are_counted() -> None:
    m = alert_message("worker", "Docker · nas", [issue(n) for n in range(1, 14)], None)
    assert m.title == "13 problems on worker"
    assert labels(m).count("Summary") == 10
    assert m.sections[-2].text == "And 3 more."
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
        AlertPlace("web", "Docker · nas", (issue(1), issue(2, "It ran out of memory."))),
        AlertPlace("db", "Docker · nas", (issue(3, "The journal cannot be written."),)),
    ]
    m = rollup_message(places, BASE)
    assert m.title == "3 more problems in the last hour"
    assert [s.text for s in m.sections] == [
        "web on Docker · nas: The worker keeps restarting. (and 1 more)",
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
    assert m.sections[-1].text == "And 5 more streams." and not m.sections[-1].untrusted
