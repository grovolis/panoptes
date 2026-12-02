import json
import re
from dataclasses import replace

import pytest

from panoptes.notify.message import (
    EMAIL_MAX_BODY,
    MAX_BODY,
    MAX_TITLE,
    Format,
    Item,
    LaneRow,
    Message,
    Section,
    render,
)

HOSTILE = "<img src=x onerror=alert(1)> **now** @everyone [x](http://example.org)"
ZWSP = "\u200b"


def hostile() -> Message:
    return Message("Disk <b>full</b>", (Section("Summary", HOSTILE, True),), None)


def test_render_escapes_per_format() -> None:
    m = hostile()
    html_body = render(m, "html")[1]
    assert "<img" not in html_body and "&lt;img" in html_body
    markdown_body = render(m, "markdown")[1]
    assert r"\*\*now\*\*" in markdown_body and r"\[x\]" in markdown_body
    assert r"\(http://example\.org\)" in markdown_body
    text_body = render(m, "text")[1]
    assert f"@{ZWSP}everyone" in text_body and "<img src=x" in text_body


def test_html_is_the_email_layout() -> None:
    m = Message("T", (Section("Cause", "a & b", True), Section(None, "Ours.", False)), None)
    body = render(m, "html")[1]
    assert body.startswith("<!DOCTYPE html>") and "max-width:600px" in body
    assert ">Cause</h2>" in body and ">a &amp; b</div>" in body and ">Ours.</div>" in body


def test_text_and_markdown_layout() -> None:
    m = Message("T", (Section("Cause", "it broke", True), Section(None, "Ours.", False)), None)
    assert render(m, "text") == ("T", "Cause\nit broke\n\nOurs.")
    assert render(m, "markdown") == ("T", "**Cause**\nit broke\n\nOurs\\.")


@pytest.mark.parametrize("fmt", ["text", "html", "markdown"])
def test_mentions_are_broken_only_in_untrusted_text(fmt: Format) -> None:
    m = Message("T", (Section(None, "@here", True), Section(None, "@ours", False)), None)
    body = render(m, fmt)[1]
    assert f"@{ZWSP}here" in body and f"@{ZWSP}ours" not in body


def test_an_at_sign_before_a_space_is_left_alone() -> None:
    m = Message("T", (Section(None, "mail me @ home, @_x, @9", True),), None)
    assert render(m, "text")[1] == f"mail me @ home, @{ZWSP}_x, @{ZWSP}9"


def test_discord_role_and_user_mentions_are_broken() -> None:
    m = Message("T", (Section(None, "<@&1234> <@!5678> <@9012>", True),), None)
    assert render(m, "text")[1] == f"<@{ZWSP}&1234> <@{ZWSP}!5678> <@{ZWSP}9012>"


def test_a_smaller_bound_is_the_cut_and_keeps_the_link() -> None:
    m = Message("T", (Section("Summary", "y" * 3_000, True),), "https://example.org/issues/7")
    for fmt in ("text", "html", "markdown"):
        body = render(m, fmt, max_body=1_024)[1]
        assert len(body) <= 1_024 and body.count("…") == 1
        assert "https://example.org/issues/7" in body


def test_the_title_is_tidied_and_its_mentions_broken() -> None:
    m = Message("Hi\n@channel\x1b[31m red\u202e", (), None)
    assert render(m, "html")[0] == f"Hi @{ZWSP}channel red"


@pytest.mark.parametrize("fmt", ["text", "html", "markdown"])
def test_render_bounds(fmt: Format) -> None:
    m = Message("x" * 500, (Section("Summary", "<" * 20_000, True),), "https://example.org/x")
    title, body = render(m, fmt)
    assert len(title) <= MAX_TITLE == 120
    # Email's layout spends much of its body on styles, so it has a larger bound of its own.
    assert len(body) <= (EMAIL_MAX_BODY if fmt == "html" else MAX_BODY)
    assert (MAX_BODY, EMAIL_MAX_BODY) == (8_000, 32_000)
    # The link is kept even when the text is cut.
    assert "https://example.org/x" in body
    assert body.count("…") == 1


def test_a_cut_never_splits_an_escape() -> None:
    m = Message("T", (Section(None, "&" * 9_000, True),), None)
    body = render(m, "html", max_body=MAX_BODY)[1]
    assert len(body) <= MAX_BODY and "&amp;…</div>" in body


def test_sections_past_the_bound_are_left_out() -> None:
    sections = tuple(Section(None, "y" * 3_000, True) for _ in range(5))
    body = render(Message("T", sections, None), "text")[1]
    assert len(body) <= MAX_BODY and body.count("…") == 1


def test_render_strips_controls() -> None:
    m = Message("T", (Section("S", "a\x1b[31mred\x1b[0m b\u202ec\x00d", True),), None)
    formats: tuple[Format, ...] = ("text", "html", "markdown")
    for fmt in formats:
        body = render(m, fmt)[1]
        assert "\x1b" not in body and "\u202e" not in body and "\x00" not in body
        assert "red" in body


def test_trusted_text_keeps_its_lines() -> None:
    m = Message("T", (Section(None, "one\ntwo", False),), None)
    assert render(m, "text")[1] == "one\ntwo"
    assert ">one<br>two</div>" in render(m, "html")[1]


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        ("text", "Body\n\nhttps://example.org/issues/7"),
        ("markdown", "Body\n\n[Open in Panoptes](<https://example.org/issues/7>)"),
    ],
)
def test_the_link(fmt: Format, expected: str) -> None:
    m = Message("T", (Section(None, "Body", False),), "https://example.org/issues/7")
    assert render(m, fmt)[1] == expected


def test_the_link_in_html_is_a_text_link_with_the_address_beneath_it() -> None:
    m = Message("T", (Section(None, "Body", False),), "https://example.org/issues/7")
    body = render(m, "html")[1]
    assert re.search(r'<a href="https://example.org/issues/7"[^>]*>Open in Panoptes →</a>', body)
    # For the plain-text part, which keeps a link's words and not its address.
    assert ">https://example.org/issues/7</div>" in body
    named = Message("T", (), "https://example.org/digests/7", link_text="Open the full digest")
    assert ">Open the full digest →</a>" in render(named, "html")[1]


def test_a_link_cannot_break_out_of_its_markup() -> None:
    link = 'https://example.org/a"><script>x</script> )>'
    html_body = render(Message("T", (), link), "html")[1]
    assert "<script" not in html_body
    assert 'href="https://example.org/a%22%3E%3Cscript%3Ex%3C/script%3E%20)%3E"' in html_body
    markdown_body = render(Message("T", (), link), "markdown")[1]
    target = markdown_body.split("](<", 1)[1]
    assert target.endswith(">)")
    assert not any(ch in target[:-2] for ch in ' <>"')


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        ("text", "Disk <b>full</b>\nBody"),
        ("markdown", "**Disk <b>full</b>**\n\nBody".replace("<", "\\<").replace(">", "\\>")),
    ],
)
def test_title_in_body(fmt: Format, expected: str) -> None:
    m = Message("Disk <b>full</b>", (Section(None, "Body", False),), None)
    assert render(m, fmt, title_in_body=True) == ("", expected)


def test_json_round_trip() -> None:
    m = Message("T", (Section("A", "b", True), Section(None, "c", False)), "https://example.org")
    assert Message.from_json(m.to_json()) == m
    assert Message.from_json(Message("T", (), None).to_json()) == Message("T", (), None)


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {"title": 1, "sections": [], "link": None},
        {"title": "T", "sections": [{"label": None, "text": "x"}], "link": None},
        {"title": "T", "sections": "x", "link": None},
        {"title": "T", "sections": [], "link": 3},
    ],
)
def test_from_json_refuses_what_is_not_a_message(value: object) -> None:
    with pytest.raises(ValueError, match="not a message"):
        Message.from_json(value)


def test_a_reference_link_is_broken_in_plain_text() -> None:
    m = Message(
        "T",
        (
            Section(None, "[1]: https://evil.example.test", True),
            Section(None, "[Reset password][1] or [here][]", True),
        ),
        None,
    )
    body = render(m, "text")[1]
    assert "]:" not in body and "][" not in body
    assert "]\u200b:" in body and "]\u200b[" in body


def test_a_masked_link_is_broken_in_plain_text() -> None:
    # Discord and others render Markdown links even from plain text.
    m = Message("T", (Section(None, "see [docs](http://example.org) ](x)", True),), None)
    assert render(m, "text")[1] == f"see [docs]{ZWSP}(http://example.org) ]{ZWSP}(x)"
    ours = Message("T", (Section(None, "[a](b)", False),), None)
    assert render(ours, "text")[1] == "[a](b)"


TITLE_HOSTILE = "[x](http://example.org) @everyone <b>y</b>"


@pytest.mark.parametrize("fmt", ["text", "markdown", "html"])
def test_untrusted_text_in_the_title_is_made_safe(fmt: Format) -> None:
    m = Message(f"worker: {TITLE_HOSTILE}", (), None)
    title, _ = render(m, fmt)
    # A title on its own is plain text in every format.
    assert f"@{ZWSP}everyone" in title and f"]{ZWSP}(" in title
    assert "<b>y</b>" in title
    _, body = render(m, fmt, title_in_body=True)
    assert f"@{ZWSP}everyone" in body
    if fmt == "html":
        assert "<b>y</b>" not in body and "&lt;b&gt;y&lt;/b&gt;" in body
    elif fmt == "markdown":
        assert r"\[x\]" in body and r"\<b\>" in body
    else:
        assert f"]{ZWSP}(" in body


# A message as every caller wrote one before the layout, with what text and Markdown made of it.
OLD_STYLE = Message(
    "worker: The worker keeps restarting.",
    (
        Section("Summary", "The worker keeps restarting. @here", True),
        Section("Likely cause", "It runs out of memory [x](http://example.org).", True),
        Section("Next step", "Raise its limit.", True),
        Section(None, "On Docker · nas.", True),
    ),
    "https://panoptes.example.org/issues/7",
)
OLD_TEXT = (
    "Summary\nThe worker keeps restarting. @\u200bhere\n\n"
    "Likely cause\nIt runs out of memory [x]\u200b(http://example.org).\n\n"
    "Next step\nRaise its limit.\n\n"
    "On Docker · nas.\n\n"
    "https://panoptes.example.org/issues/7"
)
OLD_MARKDOWN = (
    "**Summary**\nThe worker keeps restarting\\. @\u200bhere\n\n"
    "**Likely cause**\nIt runs out of memory \\[x\\]\\(http://example\\.org\\)\\.\n\n"
    "**Next step**\nRaise its limit\\.\n\n"
    "On Docker · nas\\.\n\n"
    "[Open in Panoptes](<https://panoptes.example.org/issues/7>)"
)


def test_text_and_markdown_of_an_old_style_message_are_unchanged() -> None:
    assert render(OLD_STYLE, "text") == ("worker: The worker keeps restarting.", OLD_TEXT)
    assert render(OLD_STYLE, "markdown")[1] == OLD_MARKDOWN
    assert render(OLD_STYLE, "text", title_in_body=True) == (
        "",
        f"worker: The worker keeps restarting.\n{OLD_TEXT}",
    )


def test_the_headline_and_footer_are_the_layouts_alone() -> None:
    m = replace(OLD_STYLE, headline="It broke", footer="Sent because this channel takes alerts.")
    assert render(m, "text") == render(OLD_STYLE, "text")
    assert render(m, "markdown") == render(OLD_STYLE, "markdown")


ITEMS = Message(
    "Digest for 16 November 2026",
    (Section(None, "No model provider is set up for the digest.", False),),
    "https://example.org/digests/4",
    items=(
        (
            "New",
            (
                Item(
                    "web is down @here",
                    "web on nas",
                    "Seen 3 times",
                    "https://example.org/issues/1",
                ),
                Item("disk filling", "nas", "", None),
            ),
        ),
        ("Fixed", (Item("db [x](http://x)", "db on nas", "Seen once", None),)),
    ),
    counts=(
        ("Source", "New", "Worse", "Still open", "Fixed"),
        ("nas", "2", "0", "0", "1"),
        ("pi", "0", "0", "3", "0"),
        ("Not listed: 1 muted.",),
    ),
)


def test_items_and_counts_are_lines_in_text() -> None:
    assert render(ITEMS, "text")[1] == (
        "No model provider is set up for the digest.\n\n"
        "New\nweb on nas: web is down @\u200bhere (Seen 3 times)\n\n"
        "https://example.org/issues/1\n\n"
        "nas: disk filling\n\n"
        "Fixed\ndb on nas: db [x]\u200b(http://x) (Seen once)\n\n"
        "By source\nnas: 2 new, 1 fixed\n\n"
        "pi: 3 still open\n\n"
        "Not listed: 1 muted.\n\n"
        "https://example.org/digests/4"
    )


def test_items_and_counts_are_lines_in_markdown() -> None:
    body = render(ITEMS, "markdown")[1]
    assert "**New**\nweb on nas: web is down @\u200bhere \\(Seen 3 times\\)" in body
    # Panoptes's own link is an autolink, which every Markdown service makes clickable.
    assert "\n\n<https://example.org/issues/1>\n\n" in body
    assert "**Fixed**\ndb on nas: db \\[x\\]\\(http://x\\) \\(Seen once\\)" in body
    assert "**By source**\nnas: 2 new, 1 fixed\n\npi: 3 still open" in body


def test_json_round_trip_with_the_layouts_fields() -> None:
    m = replace(ITEMS, headline="2 new", footer="Sent because.")
    assert Message.from_json(m.to_json()) == m


def test_a_message_stored_before_the_layout_still_reads() -> None:
    stored = {
        "title": "T",
        "sections": [{"label": None, "text": "b", "untrusted": False}],
        "link": None,
    }
    assert Message.from_json(stored) == Message("T", (Section(None, "b", False),), None)


@pytest.mark.parametrize(
    "extra",
    [
        {"headline": 1},
        {"footer": []},
        {"items": [["New", [{"title": "t", "where": "w", "seen": "s"}]]]},
        {"items": [["New", [{"title": 1, "where": "w", "seen": "s", "link": None}]]]},
        {"items": [[None, []]]},
        {"items": [["New"]]},
        {"items": "x"},
        {"counts": [["a", 1]]},
        {"counts": "x"},
    ],
)
def test_from_json_refuses_bad_layout_fields(extra: dict[str, object]) -> None:
    value = Message("T", (), None).to_json() | extra
    with pytest.raises(ValueError, match="not a message"):
        Message.from_json(value)


def test_an_address_from_the_logs_is_never_a_link_in_markdown() -> None:
    m = Message(
        "T",
        (Section(None, "see https://evil.example.org/x and <https://evil.example.org/y>", True),),
        None,
        items=(
            ("New", (Item("https://evil.example.org/z", "<https://evil.example.org>", "", None),)),
        ),
    )
    body = render(m, "markdown")[1]
    assert re.search(r"(?<!\\)<https://evil", body) is None and "](" not in body
    assert "https://evil\\.example\\.org/x" in body


ALERT = Message(
    "2 problems on worker",
    (
        Section("Summary", "The worker keeps restarting.", True),
        Section("Likely cause", "It runs out of memory.", True),
        Section("Next step", "Raise its limit.", True),
    ),
    None,
    items=(
        (
            "Problems",
            tuple(
                Item(
                    "The worker keeps restarting." + " x" * 40,
                    "worker on nas",
                    "",
                    f"https://panoptes.example.org/issues/{n}",
                )
                for n in range(10)
            ),
        ),
    ),
)


@pytest.mark.parametrize("fmt", ["text", "markdown"])
def test_under_a_small_bound_an_alert_keeps_its_summary_cause_and_step_first(fmt: Format) -> None:
    body = render(ALERT, fmt, max_body=1_024)[1]
    assert len(body) <= 1_024
    assert body.index("Summary") < body.index("Likely cause") < body.index("Next step")
    assert body.index("Next step") < body.index("Problems")
    assert "Raise its limit" in body


def test_cut_items_leave_the_counts_and_what_is_not_listed() -> None:
    many = replace(
        ITEMS,
        items=(
            ("New", tuple(Item("y" * 120, "web on nas", "Seen 3 times", None) for _ in range(30))),
        ),
    )
    for fmt in ("text", "markdown"):
        body = render(many, fmt, max_body=1_024)[1]
        assert len(body) <= 1_024
        assert "nas: 2 new, 1 fixed" in body and "pi: 3 still open" in body
        assert "Not listed: 1 muted" in body
        assert body.index("y" * 20) < body.index("By source")
        assert body.endswith("example.org/digests/4>)") or body.endswith("example.org/digests/4")


LANES = Message(
    "Digest for 16 November 2026",
    (Section(None, "Quiet night.", False),),
    "https://example.org/digests/4",
    lanes=(
        LaneRow("nas <b>", (None, "0", "2", "now")),
        LaneRow("pi", ("1", "3", "alerted", "maintenance")),
    ),
    lanes_axis=("Yesterday", "Overnight", "Now"),
    needs=(
        Item("web is down", "web on nas", "Seen 3 times", "https://example.org/issues/1"),
        Item("disk filling", "nas", "", None),
    ),
    link_text="Open the full digest",
    kicker="Daily digest",
    subline="Two things need you.",
    lane_notes=("◆ agent **recreated** on nas @here",),
    more_lanes=2,
)


def test_lanes_needs_and_link_text_round_trip() -> None:
    stored = json.loads(json.dumps(LANES.to_json()))
    assert Message.from_json(stored) == LANES


def test_a_message_stored_before_the_lanes_reads_with_none() -> None:
    stored = ITEMS.to_json()
    for key in (
        "lanes",
        "lanes_axis",
        "needs",
        "link_text",
        "kicker",
        "subline",
        "lane_notes",
        "more_lanes",
    ):
        del stored[key]
    read = Message.from_json(stored)
    assert read == ITEMS
    assert read.lanes == () and read.needs == ()
    assert read.lanes_axis is None and read.link_text is None
    assert read.kicker is None and read.subline is None and read.lane_notes == ()
    assert read.more_lanes == 0


@pytest.mark.parametrize("cell", ["red;}body{display:none", "4", 1, ["0"], {"0": 1}, True])
def test_from_json_rejects_an_unknown_cell(cell: object) -> None:
    stored = LANES.to_json()
    stored["lanes"] = [{"name": "nas", "cells": ["0", cell]}]
    with pytest.raises(ValueError, match="not a message"):
        Message.from_json(stored)


@pytest.mark.parametrize(
    "extra",
    [
        {"lanes_axis": ["a", "b"]},
        {"lanes_axis": ["a", "b", "c", "d"]},
        {"lanes_axis": ["a", "b", 3]},
        {"lanes_axis": "abc"},
        {"lanes": "x"},
        {"lanes": ["x"]},
        {"lanes": [{"name": 1, "cells": []}]},
        {"lanes": [{"name": "n", "cells": "01"}]},
        {"lanes": [{"name": "n"}]},
        {"needs": "x"},
        {"needs": [{"title": "t"}]},
        {"link_text": 1},
        {"kicker": []},
        {"subline": 1},
        {"lane_notes": "x"},
        {"lane_notes": [1]},
        {"lane_notes": [["x"]]},
        {"lane_notes": None},
        {"more_lanes": -1},
        {"more_lanes": "2"},
        {"more_lanes": 1.0},
        {"more_lanes": True},
        {"more_lanes": None},
    ],
)
def test_from_json_refuses_bad_lane_fields(extra: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="not a message"):
        Message.from_json(LANES.to_json() | extra)


@pytest.mark.parametrize("fmt", ["text", "markdown"])
def test_text_writes_the_needs_numbered_before_the_sections_and_never_the_lanes(
    fmt: Format,
) -> None:
    m = replace(LANES, lanes=(LaneRow("zzlane-ndx", ("0", "1")),))
    body = render(m, fmt)[1]
    assert "zzlane-ndx" not in body
    assert body.index("1. ") < body.index("Quiet night")
    assert body.index("2. ") < body.index("Quiet night")
    assert "Daily digest" not in body
    assert body.index("Needs you") < body.index("1. ")
    assert "Two things need you" in body
    assert body.index("Two things need you") < body.index("Needs you")


@pytest.mark.parametrize(
    ("fmt", "note"),
    [
        ("text", f"◆ agent **recreated** on nas @{ZWSP}here"),
        ("markdown", rf"◆ agent \*\*recreated\*\* on nas @{ZWSP}here"),
    ],
)
def test_lane_notes_are_lines_after_the_needs(fmt: Format, note: str) -> None:
    body = render(LANES, fmt)[1]
    assert note in body
    assert body.index("Two things need you") < body.index("Needs you") < body.index(note)
    assert body.index("disk filling") < body.index(note) < body.index("Quiet night")


@pytest.mark.parametrize("fmt", ["text", "markdown"])
def test_lane_notes_never_push_a_need_out_under_pushovers_limit(fmt: Format) -> None:
    m = replace(
        LANES,
        needs=tuple(Item(f"need {n}", "web on nas", "Serious", None) for n in range(5)),
        lane_notes=tuple(
            f"◆ {'relay recreated on a host, issues followed. ' * 5}" for _ in range(5)
        ),
    )
    body = render(m, fmt, max_body=1_024)[1]
    assert len(body) <= 1_024
    assert all(f"need {n}" in body for n in range(5)) and "more." not in body


@pytest.mark.parametrize("fmt", ["text", "markdown", "html"])
def test_the_count_of_more_sources_is_the_email_layouts_alone(fmt: Format) -> None:
    m = replace(LANES, more_lanes=3)
    # A bound too small for the layout writes the paragraphs, as text and Markdown do.
    body = render(m, fmt, max_body=1_500)[1]
    assert "more source" not in body


def test_the_needs_are_lines_in_text() -> None:
    assert render(LANES, "text")[1] == (
        "Two things need you.\n\n"
        "Needs you\n1. web on nas: web is down (Seen 3 times)\n\n"
        "https://example.org/issues/1\n\n"
        "2. nas: disk filling\n\n"
        f"◆ agent **recreated** on nas @{ZWSP}here\n\n"
        "Quiet night.\n\n"
        "https://example.org/digests/4"
    )


def test_a_need_is_escaped_in_markdown() -> None:
    m = replace(LANES, needs=(Item("a *b* @here", "[x](http://x)", "", None),))
    body = render(m, "markdown")[1]
    assert "1. \\[x\\]\\(http://x\\): a \\*b\\* @\u200bhere" in body


@pytest.mark.parametrize("fmt", ["text", "markdown"])
def test_needs_that_do_not_fit_end_with_and_n_more(fmt: Format) -> None:
    many = replace(
        LANES,
        needs=tuple(Item("y" * 120, "web on nas", "Seen 3 times", None) for _ in range(30)),
    )
    body = render(many, fmt, max_body=1_024)[1]
    assert len(body) <= 1_024
    shown = body.count("web on nas")
    assert 0 < shown < 30
    assert f"And {30 - shown} more" in body
    assert body.index("And ") < body.index("example.org/digests/4")


def test_the_link_takes_its_own_words() -> None:
    body = render(LANES, "markdown")[1]
    assert "[Open the full digest](<https://example.org/digests/4>)" in body
    assert "Open in Panoptes" not in body
    assert "[Open in Panoptes](" in render(ITEMS, "markdown")[1]


def test_a_need_whose_link_does_not_fit_is_not_followed_by_and_0_more() -> None:
    m = Message(
        "T",
        (),
        "https://example.org/d",
        needs=(Item("web down", "nas", "", "https://example.org/issues/1"),),
    )
    body = render(m, "text", max_body=62)[1]
    assert "1. nas: web down" in body and "issues/1" not in body
    assert "more" not in body and body.endswith("https://example.org/d")


def test_a_cut_subline_with_no_needs_is_not_followed_by_and_0_more() -> None:
    m = Message("T", (), "https://example.org/d", subline="x" * 300)
    body = render(m, "text", max_body=40)[1]
    assert "more" not in body and body.endswith("https://example.org/d")
