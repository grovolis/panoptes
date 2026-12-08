from panoptes.notify.alerts import FOOTER, MAX_ISSUES
from panoptes.notify.first_look import first_look_message
from panoptes.notify.message import render
from panoptes.store.first_look import FirstLook, LookedIssue

BASE = "https://panoptes.example.org"


def look(
    needs: tuple[LookedIssue, ...] = (),
    *,
    digest: int = 0,
    ignore: int = 0,
    judging: int = 0,
    name: str = "alpha",
) -> FirstLook:
    return FirstLook(
        source_id=3, name=name, needs=needs, digest=digest, ignore=ignore, judging=judging
    )


def need(
    issue_id: int = 7, summary: str = "The disk is nearly full.", where: str = "nas"
) -> LookedIssue:
    return LookedIssue(issue_id, summary, "ERROR no space left on device", where)


def test_the_first_look_lists_what_needs_the_owner_and_counts_the_rest() -> None:
    m = first_look_message(look((need(),), digest=4, ignore=9), BASE)
    assert m.title == "What Panoptes found when it started watching alpha"
    assert m.link == f"{BASE}/hosts/3"
    assert m.footer == FOOTER
    title, body = render(m, "text")
    assert title == m.title
    assert body.split("\n\n") == [
        "1 problem was already there and needs you.",
        "4 more can wait for the digest, and 9 looked like noise and were set aside.",
        "Needs you:\nnas: The disk is nearly full.",
        f"{BASE}/issues/7",
        f"{BASE}/hosts/3",
    ]


def test_without_a_summary_the_issue_s_title_stands_for_it() -> None:
    m = first_look_message(look((need(summary=""),)), None)
    _, body = render(m, "text")
    assert "nas: ERROR no space left on device" in body


def test_past_the_limit_the_rest_are_counted() -> None:
    needs = tuple(need(n) for n in range(1, MAX_ISSUES + 4))
    m = first_look_message(look(needs), BASE)
    [(_, items)] = m.items
    assert len(items) == MAX_ISSUES + 1
    assert items[-1].title == "And 3 more."
    assert m.sections[0].text == f"{MAX_ISSUES + 3} problems were already there and need you."


def test_what_is_still_being_judged_is_said_to_follow_in_the_digest() -> None:
    m = first_look_message(look(digest=1, judging=2), BASE)
    texts = [s.text for s in m.sections]
    assert texts == [
        "Nothing that was already there needs you now.",
        "1 more can wait for the digest.",
        "2 are still being judged, and will be in the digest.",
    ]


def test_a_host_with_nothing_wrong_is_said_to_look_healthy() -> None:
    m = first_look_message(look(), BASE)
    assert [s.text for s in m.sections] == [
        "Nothing was wrong when Panoptes started watching: the host looked healthy."
    ]
    assert m.items == ()


def test_names_and_summaries_are_untrusted_and_escaped() -> None:
    hostile = "<script>alert(1)</script>"
    m = first_look_message(look((need(summary=hostile, where=hostile),), name=hostile), BASE)
    for kind in ("html", "markdown"):
        _, body = render(m, kind, title_in_body=True)
        assert "<script>" not in body
