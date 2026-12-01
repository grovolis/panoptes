from datetime import UTC
from zoneinfo import ZoneInfo

from panoptes.notify.alerts import FOOTER, MAX_ISSUES, AlertIssue, AlertPlace
from panoptes.notify.maintenance import maintenance_message
from panoptes.notify.message import render
from panoptes.store.maintenance import EventRef, SettledWindow

BASE = "https://panoptes.example.org"
# 11:08 UTC on 15 January 2027.
AT = 1_800_011_280_000


def upgrade(host: str = "alpha", at_ms: int = AT, source_id: int = 1) -> EventRef:
    return EventRef("docker_upgraded", at_ms, source_id, host, {"from": "1.0.0", "to": "1.1.0"})


def window(
    events: list[EventRef], *, began: int = 5, stopped: int = 4, still: int = 1, hosts: int = 2
) -> SettledWindow:
    return SettledWindow(
        id=1,
        events=tuple(events),
        began=began,
        stopped=stopped,
        still=still,
        hosts=hosts,
        would_alert=1,
        limit_ms=AT + 3_600_000,
    )


def place(issue_id: int = 7, summary: str = "The bridge keeps disconnecting.") -> AlertPlace:
    return AlertPlace("bridge", "beta", [AlertIssue(issue_id, summary, "", "")])


def test_message_names_event_counts_and_still() -> None:
    m = maintenance_message(window([upgrade()]), [place()], BASE, zone=UTC)
    assert m.title == "alpha: Docker upgraded, 5 issues followed"
    assert m.footer == FOOTER
    title, body = render(m, "text")
    assert title == m.title
    assert body.split("\n\n") == [
        "Docker upgraded 1.0.0 → 1.1.0 on alpha at 11:08",
        "5 issues began on 2 hosts while it lasted; 4 have stopped and were resolved.",
        "Still happening:\nbridge on beta: The bridge keeps disconnecting.",
        f"{BASE}/issues/7",
    ]


def test_message_says_the_time_in_the_digests_zone() -> None:
    m = maintenance_message(window([upgrade()]), [], BASE, zone=ZoneInfo("Asia/Tokyo"))
    assert m.sections[0].text.endswith(" at 20:08")


def test_message_all_stopped() -> None:
    m = maintenance_message(
        window([upgrade()], began=1, stopped=1, still=0, hosts=1), [], BASE, zone=UTC
    )
    assert m.title == "alpha: Docker upgraded, 1 issue followed"
    _, body = render(m, "text")
    assert body.split("\n\n") == [
        "Docker upgraded 1.0.0 → 1.1.0 on alpha at 11:08",
        "1 issue began on 1 host while it lasted; 1 has stopped and was resolved.",
        "It has stopped.",
    ]
    assert m.items == ()


def test_message_claims_nothing_stopped_that_is_still_open() -> None:
    # Open but no longer alerting: nothing to list, and not all of them have stopped.
    m = maintenance_message(window([upgrade()], still=1), [], BASE, zone=UTC)
    assert all("All" not in s.text for s in m.sections)


def test_message_escapes_host_and_version() -> None:
    event = EventRef(
        "docker_upgraded", AT, 1, "<b>x</b>", {"from": "1.0", "to": "<script>2</script>"}
    )
    m = maintenance_message(window([event]), [], BASE, zone=UTC)
    assert m.sections[0].untrusted
    _, body = render(m, "html")
    assert "<b>x</b>" not in body and "&lt;b&gt;x&lt;/b&gt;" in body
    assert "<script>" not in body


def test_message_caps_events_at_five() -> None:
    events = [
        EventRef("container_restarted", AT + n, 1, "alpha", {"name": f"app-{n}"}) for n in range(7)
    ]
    m = maintenance_message(window(events, hosts=1), [], BASE, zone=UTC)
    assert m.title == "Maintenance on 1 host, 5 issues followed"
    lines = [s.text for s in m.sections[:6]]
    assert lines[:5] == [f"app-{n} restarted on alpha at 11:08" for n in range(5)]
    assert lines[5] == "And 2 more changes."
    assert not m.sections[5].untrusted


def test_message_counts_one_more_change_and_says_all_stopped() -> None:
    events = [
        EventRef("container_restarted", AT + n, 1, "alpha", {"name": f"app-{n}"}) for n in range(6)
    ]
    m = maintenance_message(
        window(events, began=2, stopped=2, still=0, hosts=1), [], BASE, zone=UTC
    )
    assert [s.text for s in m.sections[5:]] == [
        "And 1 more change.",
        "2 issues began on 1 host while it lasted; 2 have stopped and were resolved.",
        "All 2 have stopped.",
    ]


def test_several_hosts_are_counted_in_the_title() -> None:
    events = [upgrade("alpha"), upgrade("beta", source_id=2)]
    m = maintenance_message(window(events), [], BASE, zone=UTC)
    assert m.title == "Maintenance on 2 hosts, 5 issues followed"


def test_each_kind_has_its_short_words() -> None:
    cases = {
        "host_rebooted": "alpha: rebooted",
        "docker_restarted": "alpha: Docker restarted",
        "container_restarted": "alpha: web restarted",
        "container_recreated": "alpha: web recreated",
        "container_upgraded": "alpha: web moved to a new image",
        "ha_updated": "alpha: Home Assistant updated",
        "ha_rebooted": "alpha: Home Assistant OS restarted",
    }
    for kind, short in cases.items():
        event = EventRef(kind, AT, 1, "alpha", {"name": "web"})
        m = maintenance_message(window([event]), [], BASE, zone=UTC)
        assert m.title == f"{short}, 5 issues followed"


def test_still_happening_is_capped() -> None:
    places = [place(n, f"Problem {n}.") for n in range(MAX_ISSUES + 3)]
    m = maintenance_message(window([upgrade()]), places, None, zone=UTC)
    [(label, items)] = m.items
    assert label == "Still happening:"
    assert len(items) == MAX_ISSUES + 1
    assert items[-1].title == "And 3 more."
    assert all(item.link is None for item in items)


def test_message_breaks_a_link_in_a_host_in_markdown() -> None:
    event = EventRef("docker_upgraded", AT, 1, "[a](http://evil.example)", {})
    m = maintenance_message(window([event]), [], BASE, zone=UTC)
    title, body = render(m, "markdown")
    assert "[a](" not in body and "\\[a\\]\\(" in body
    assert "](" not in title
