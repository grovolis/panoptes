"""The email layout: verdict first, sections with a marker, the items with where and how often,
the counts as a table and the footer, in inline-styled email-safe HTML within the body's bound."""

import html
import re
from html.parser import HTMLParser

import pytest

from panoptes.notify import email_html
from panoptes.notify.email_html import render_email_html
from panoptes.notify.message import EMAIL_MAX_BODY, MAX_BODY, Item, Message, Section, render

ZWSP = "​"
BASE = "https://panoptes.example.org"
HOSTILE = "<script>alert(1)</script> javascript:alert(2) @everyone [x](http://x)"
FOOTER = "Sent because this channel takes the digest. Change it in Settings, Notifications."


def digest(
    *, items: int = 2, title: str = "worker keeps restarting", summary: str = "It broke."
) -> Message:
    new = tuple(
        Item(f"{title} {n}", "worker on Docker · nas", "Seen 3 times", f"{BASE}/issues/{n}")
        for n in range(items)
    )
    return Message(
        "Digest for 16 November 2026",
        (
            Section("What broke", summary, True),
            Section("Still broken", "The backup fails.", True),
            Section("Can wait", "A warning.", True),
        ),
        f"{BASE}/digests/4",
        headline="2 new and 1 still open",
        items=(
            ("New", new),
            ("Still open", (Item("disk filling", "nas", "", None),)),
        ),
        counts=(
            ("Source", "New", "Worse", "Still open", "Fixed"),
            ("nas", "2", "0", "1", "0"),
            ("Not listed: 1 muted.",),
        ),
        footer=FOOTER,
    )


class Tags(HTMLParser):
    """Every tag and attribute in a body, and whether each tag that opened was closed."""

    VOID = frozenset({"br"})

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str | None]] = []
        self.open: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attrs += attrs
        if tag not in self.VOID:
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        assert self.open and self.open[-1] == tag, f"</{tag}> closes {self.open[-1:]}"
        self.open.pop()


def parsed(body: str) -> Tags:
    tags = Tags()
    tags.feed(body)
    tags.close()
    return tags


def test_a_600_px_column_with_inline_styles_only() -> None:
    body = render_email_html(digest(), max_body=MAX_BODY)
    tags = parsed(body)
    assert tags.open == []
    assert tags.tags[0] == "table"
    assert ("width", "600") in tags.attrs and "max-width:600px" in body
    assert not {"style", "script", "img", "link", "meta", "head", "body"} & set(tags.tags)
    names = {name for name, _ in tags.attrs}
    assert names <= {
        "style",
        "href",
        "width",
        "align",
        "role",
        "cellpadding",
        "cellspacing",
        "border",
    }
    assert "src=" not in body and "url(" not in body
    assert "system-ui" in body


def test_the_only_addresses_are_the_issue_and_hub_links() -> None:
    body = render_email_html(digest(), max_body=MAX_BODY)
    found = set(re.findall(r"https?://[^\"<\s]*", body))
    assert found == {f"{BASE}/issues/0", f"{BASE}/issues/1", f"{BASE}/digests/4"}
    hrefs = {value for name, value in parsed(body).attrs if name == "href"}
    assert hrefs == found


def test_the_verdict_comes_first_and_the_footer_last() -> None:
    body = render_email_html(digest(), max_body=MAX_BODY)
    order = [
        "Digest for 16 November 2026",
        "2 new and 1 still open",
        "What broke",
        "It broke.",
        "Still broken",
        "Can wait",
        "New",
        "worker keeps restarting 0",
        "Still open",
        "disk filling",
        "Source",
        "Not listed: 1 muted.",
        "Open in Panoptes",
        FOOTER,
    ]
    places = [body.index(text) for text in order]
    assert places == sorted(places)
    assert body.endswith("</table>")


@pytest.mark.parametrize(
    ("label", "colour"),
    [
        ("What broke", email_html.OCHRE),
        ("Still broken", email_html.OCHRE),
        ("Can wait", email_html.INK2),
        ("New", email_html.OCHRE),
        ("Still open", email_html.OCHRE),
    ],
)
def test_each_section_has_its_marker(label: str, colour: str) -> None:
    body = render_email_html(digest(), max_body=MAX_BODY)
    heading = re.search(rf"<h2[^>]*>(?:(?!</h2>).)*{label}</h2>", body)
    assert heading is not None
    assert f"background:{colour}" in heading.group(0)


def test_the_marker_colours_are_the_apps_tokens() -> None:
    assert (email_html.OCHRE, email_html.INK2) == ("#c47a00", "#56617a")


def test_no_marker_is_brick_which_is_kept_for_hard_rules_and_unreachable_hosts() -> None:
    assert email_html.MARKS["Problems"] == email_html.OCHRE
    assert set(email_html.MARKS.values()) == {email_html.OCHRE, email_html.INK2}
    m = Message(
        "2 problems on worker",
        (Section("Summary", "It broke.", True),),
        None,
        items=(("Problems", (Item("It broke.", "worker", "", f"{BASE}/issues/1"),)),),
    )
    body = render_email_html(m, max_body=EMAIL_MAX_BODY)
    assert "#a3302a" not in body and f"background:{email_html.OCHRE}" in body


def test_each_item_has_its_title_where_seen_and_link() -> None:
    body = render_email_html(digest(), max_body=MAX_BODY)
    item = re.search(r'<a href="https://panoptes.example.org/issues/1"[^>]*>([^<]*)</a>', body)
    assert item is not None and item.group(1) == "worker keeps restarting 1"
    assert "worker on Docker · nas · Seen 3 times" in body
    # Without a link the title is still there, and without a count only where it is.
    assert re.search(r">disk filling</", body) is not None
    assert ">nas</div>" in body


def test_counts_are_a_table() -> None:
    body = render_email_html(digest(), max_body=MAX_BODY)
    # The one table that is not there for the layout.
    table = re.search(r"<table(?![^>]*role=)[^>]*>(.*?)</table>", body)
    assert table is not None
    cells = re.findall(r"<t[hd][^>]*>([^<]*)</t[hd]>", table.group(1))
    assert cells == ["Source", "New", "Worse", "Still open", "Fixed", "nas", "2", "0", "1", "0"]


def test_the_title_stands_as_the_heading_without_a_headline() -> None:
    m = Message("Source unreachable", (Section(None, "nas cannot be read.", True),), None)
    body = render_email_html(m, max_body=MAX_BODY)
    assert re.search(r"<h1[^>]*>Source unreachable</h1>", body) is not None
    assert body.count("Source unreachable") == 1
    assert "Open in Panoptes" not in body


def test_next_step_sits_on_the_wash() -> None:
    m = Message("worker: it broke", (Section("Next step", "Restart it.", True),), None)
    body = render_email_html(m, max_body=MAX_BODY)
    assert re.search(rf'style="[^"]*background:{email_html.WASH}[^"]*">Restart it\.', body)


def test_hostile_text_is_escaped_as_render_escapes_it() -> None:
    m = digest(items=1, title=HOSTILE, summary=HOSTILE)
    m = Message(
        HOSTILE,
        m.sections,
        m.link,
        headline=HOSTILE,
        items=(("New", (Item(HOSTILE, HOSTILE, "Seen once", f"{BASE}/issues/1"),)),),
        counts=(("Source", "New"), (HOSTILE, "1")),
        footer=FOOTER,
    )
    body = render_email_html(m, max_body=MAX_BODY)
    tags = parsed(body)
    assert "script" not in tags.tags
    hrefs = {value for name, value in tags.attrs if name == "href"}
    assert hrefs == {f"{BASE}/issues/1", f"{BASE}/digests/4"}
    escaped = html.escape(HOSTILE.replace("@", "@" + ZWSP), quote=True)
    # The headline, the summary, the item's title and where, and the source's name.
    assert body.count(escaped) == 5
    # The title, plain text on its own in every format, has its masked link broken too.
    assert escaped.replace("](", f"]{ZWSP}(") in body
    assert "@everyone" not in body
    # As the paragraphs of before wrote the same section.
    old = render(Message("T", (Section(None, HOSTILE, True),), None), "html")[1]
    assert escaped in old


def test_a_link_cannot_break_out_of_its_attribute() -> None:
    link = 'https://example.org/a"><script>x</script> )>'
    m = Message("T", (), None, items=(("New", (Item("t", "w", "", link),)),))
    body = render_email_html(m, max_body=MAX_BODY)
    assert "<script" not in body
    hrefs = [value for name, value in parsed(body).attrs if name == "href"]
    assert hrefs == ["https://example.org/a%22%3E%3Cscript%3Ex%3C/script%3E%20)%3E"]


@pytest.mark.parametrize("limit", [MAX_BODY, 4_096])
def test_the_body_stays_within_its_bound_and_cuts_whole_items(limit: int) -> None:
    m = digest(items=50)
    body = render_email_html(m, max_body=limit)
    assert len(body) <= limit
    tags = parsed(body)
    assert tags.open == []
    shown = body.count('href="https://panoptes.example.org/issues/')
    assert 0 < shown < 50
    # Every item not shown is counted, the one without a link included.
    assert f"And {51 - shown} more." in body
    # The verdict, the link and the footer always fit.
    assert "2 new and 1 still open" in body and FOOTER in body
    assert f'href="{BASE}/digests/4"' in body


def test_a_long_section_is_cut_never_inside_an_escape() -> None:
    m = Message("T", (Section(None, "&" * 9_000, True),), None)
    body = render_email_html(m, max_body=MAX_BODY)
    assert len(body) <= MAX_BODY and body.count("…") == 1
    assert "&amp;…</div>" in body
    assert parsed(body).open == []


def test_a_bound_too_small_for_the_layout_falls_back_to_paragraphs() -> None:
    m = Message("T", (Section("Summary", "y" * 3_000, True),), "https://example.org/issues/7")
    body = render_email_html(m, max_body=600)
    assert len(body) <= 600 and "<table" not in body
    assert body.startswith("<p><b>T</b></p>") and "https://example.org/issues/7" in body


def test_render_writes_html_as_the_layout() -> None:
    m = digest()
    title, body = render(m, "html")
    assert title == "Digest for 16 November 2026"
    assert body == render_email_html(m, max_body=EMAIL_MAX_BODY)
    # The layout carries the title, so a service without a place for one loses nothing.
    assert render(m, "html", title_in_body=True) == ("", body)


def test_counts_that_do_not_fit_are_left_out_whole_and_keep_what_is_not_listed() -> None:
    m = digest(items=0, summary="y" * 2_200)
    body = render_email_html(m, max_body=4_096)
    assert len(body) <= 4_096 and parsed(body).open == []
    assert "<th" not in body
    assert "Not listed: 1 muted." in body and FOOTER in body


def test_email_takes_up_to_32_000_characters() -> None:
    m = digest(items=50)
    body = render_email_html(m, max_body=10**6)
    assert 8_000 < len(body) <= EMAIL_MAX_BODY == 32_000
    assert body.count('href="https://panoptes.example.org/issues/') == 50
    assert "more." not in body
    # Through `render`, with Apprise's own 32 768 for email held to the layout's bound.
    assert render(m, "html", max_body=32_768)[1] == body
    longer = digest(items=50, summary="y" * 40_000)
    assert len(render(longer, "html", max_body=32_768)[1]) <= EMAIL_MAX_BODY


def test_telegram_keeps_its_own_4_096() -> None:
    body = render(digest(items=50), "html", max_body=4_096)[1]
    assert len(body) <= 4_096 and parsed(body).open == []
    assert "And " in body and "more." in body


@pytest.mark.parametrize("limit", [1_500, 3_000, 8_000])
def test_a_long_note_is_fitted_within_the_limit(limit: int) -> None:
    message = digest()
    note = "Not listed: " + "a long note " * 1_000
    message = Message(
        message.title,
        message.sections,
        message.link,
        headline=message.headline,
        items=message.items,
        counts=(("Source", "New"), ("nas", "2"), (note,)),
        footer=message.footer,
    )
    body = render_email_html(message, max_body=limit)
    assert len(body) <= limit
    tags = Tags()
    tags.feed(body)
    assert tags.open == []


def test_the_layout_has_no_box_shadow_or_rounded_corner() -> None:
    body = render_email_html(digest(), max_body=MAX_BODY)
    assert "border-radius" not in body and "box-shadow" not in body
    assert f"background:{email_html.BLUE}" in body and "#2f4fb5" not in body
