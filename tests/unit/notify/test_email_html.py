"""The email layout: verdict first, the strips of hours, the needs ranked, sections with a marker,
the items with where and how often, the counts as a table and the footer, in email-safe HTML with
one fixed dark block, within the body's bound."""

import html
import re
from dataclasses import replace
from html.parser import HTMLParser

import pytest

from panoptes.notify import email_html
from panoptes.notify.email_html import render_email_html
from panoptes.notify.message import (
    EMAIL_MAX_BODY,
    MAX_BODY,
    Item,
    LaneRow,
    Message,
    Section,
    render,
)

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


LANES = (
    LaneRow("nas", ("0", "1", "2", "3", "now", "earlier", *["0"] * 18)),
    LaneRow("worker", (None, None, "down", "maintenance", "alerted", *["1"] * 19)),
)
AXIS = ("24 h ago", "12 h ago", "now")


def needs(count: int) -> tuple[Item, ...]:
    return tuple(
        Item(f"need {n}", f"stream {n} on nas", "Serious", f"{BASE}/issues/{100 + n}")
        for n in range(count)
    )


def glance(*, lanes: tuple[LaneRow, ...] = LANES, count: int = 2) -> Message:
    return Message(
        "Digest for 2 December 2026: 2 need you",
        (Section(None, "Cleared: 40.", False),),
        f"{BASE}/digests/9",
        headline="2 need you.",
        footer=FOOTER,
        lanes=lanes,
        lanes_axis=AXIS,
        needs=needs(count),
        link_text="Open the full digest",
        kicker="2 December 2026 · last 24 hours",
        subline="3 can wait · 40 cleared",
        lane_notes=("◆ relay recreated on nas.",),
    )


def long_needs(count: int) -> tuple[Item, ...]:
    return tuple(
        Item(
            f"need {n} " + "keeps losing its encryption sync and resets itself " * 4,
            f"stream {n} on a host with a long name " * 2,
            "Serious",
            f"{BASE}/issues/{100 + n}",
        )
        for n in range(count)
    )


def wide(count: int, hours: int) -> tuple[LaneRow, ...]:
    marks = ("0", "1", "2", "3", "now", "earlier", "down", "maintenance", "alerted", None)
    return tuple(
        LaneRow(f"host {n}", tuple(marks[(n + h) % len(marks)] for h in range(hours)))
        for n in range(count)
    )


class Tags(HTMLParser):
    """Every tag and attribute in a body, whether each tag that opened was closed, and the text of
    any style block."""

    VOID = frozenset({"br", "meta"})

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str | None]] = []
        self.open: list[str] = []
        self.styles: list[str] = []
        self.classes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attrs += attrs
        self.classes += [value or "" for name, value in attrs if name == "class"]
        if tag not in self.VOID:
            self.open.append(tag)

    def handle_data(self, data: str) -> None:
        if self.open and self.open[-1] == "style":
            self.styles.append(data)

    def handle_endtag(self, tag: str) -> None:
        assert self.open and self.open[-1] == tag, f"</{tag}> closes {self.open[-1:]}"
        self.open.pop()


def parsed(body: str) -> Tags:
    tags = Tags()
    tags.feed(body)
    tags.close()
    return tags


@pytest.mark.parametrize("message", [digest(), glance()])
def test_a_600_px_column_with_one_fixed_dark_block(message: Message) -> None:
    body = render_email_html(message, max_body=EMAIL_MAX_BODY)
    tags = parsed(body)
    assert tags.open == []
    assert body.startswith(
        "<!DOCTYPE html><html><head>"
        '<meta name="color-scheme" content="light dark">'
        '<meta name="supported-color-schemes" content="light dark">'
        f"<style>{email_html.DARK}</style></head>"
        '<body class="p-page" style="margin:0;background:#f6f6f7">'
    )
    assert body.endswith("</body></html>")
    assert tags.tags[:4] == ["html", "head", "meta", "meta"]
    assert {"head", "meta", "style", "body"} <= set(tags.tags)
    assert tags.styles == [email_html.DARK]
    assert ("width", "600") in tags.attrs and "max-width:600px" in body
    assert not {"script", "img", "link"} & set(tags.tags)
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
        "class",
        "bgcolor",
        "title",
        "name",
        "content",
    }
    assert "src=" not in body and "url(" not in body
    assert "system-ui" in body


def test_the_dark_block_is_one_media_query_of_important_class_rules() -> None:
    dark = email_html.DARK
    assert dark.startswith("@media (prefers-color-scheme: dark){") and dark.endswith("}}")
    assert dark.count("@media") == 1
    rules = re.findall(r"\.(p-[a-z0-9-]+)\{([^}]*)\}", dark)
    assert {name for name, _ in rules} == {
        "p-page",
        "p-card",
        "p-ink",
        "p-ink2",
        "p-rule",
        "p-rank",
        "p-link",
        "p-ring",
        "p-c0",
        "p-c1",
        "p-c2",
        "p-c3",
        "p-earlier",
        "p-now",
        "p-down",
        "p-maintenance",
        "p-alerted",
        "p-none",
    }
    for _, declarations in rules:
        assert all(d.endswith("!important") for d in declarations.split(";"))
    # Night Watch's dark tokens.
    for colour in ("#0a0b0d", "#0f1013", "#eef0f2", "#a2a7af", "#8fb2ff", "#ffc266", "#f5a524"):
        assert colour in dark


def test_the_dark_block_names_only_its_own_classes() -> None:
    defined = set(re.findall(r"\.(p-[a-z0-9-]+)\{", email_html.DARK))
    for message in (digest(), glance()):
        tags = parsed(render_email_html(message, max_body=EMAIL_MAX_BODY))
        used = {name for value in tags.classes for name in value.split()}
        assert used and used <= defined


def test_the_head_has_the_ring_the_kicker_the_headline_and_the_subline() -> None:
    body = render_email_html(glance(), max_body=EMAIL_MAX_BODY)
    order = [
        'class="p-ring"',
        "Panoptes",
        "2 December 2026 · last 24 hours",
        "2 need you.",
        "3 can wait · 40 cleared",
        'class="p-c0"',
    ]
    places = [body.index(text) for text in order]
    assert places == sorted(places)
    assert re.search(r"<h1[^>]*font-size:24px[^>]*font-weight:650[^>]*>2 need you\.</h1>", body)
    assert "border-radius:16px" in body
    # Without a kicker the title is the small line beside the name.
    alert = render_email_html(
        Message("worker: it broke", (), None, headline="It broke."), max_body=MAX_BODY
    )
    assert alert.index("worker: it broke") < alert.index("It broke.</h1>")


def cells(body: str) -> list[tuple[str, str]]:
    return re.findall(r'<td bgcolor="(#[0-9a-f]{6})" class="(p-[a-z0-9]+)"', body)


def test_strips_draw_one_cell_per_hour_in_the_dashboards_colours() -> None:
    body = render_email_html(glance(), max_body=EMAIL_MAX_BODY)
    found = cells(body)
    assert len(found) == 48 == body.count("<td bgcolor=")
    light = email_html.CELL_COLOURS
    assert [colour for colour, _ in found] == [light[c] for row in LANES for c in row.cells]
    assert light["now"] == "#c47a00"
    assert (light["0"], light["1"], light["2"], light["3"]) == (
        "#f3f3f3",
        "#dedfe0",
        "#b8b9bb",
        "#76787b",
    )
    assert (light["earlier"], light["maintenance"], light["down"], light[None]) == (
        "#efd9b3",
        "#c9ccd2",
        "#b93026",
        "#ffffff",
    )
    assert [css for _, css in found][:6] == ["p-c0", "p-c1", "p-c2", "p-c3", "p-now", "p-earlier"]
    # A cell is its colour and its class; only the alerted outline needs a style.
    assert re.search(r'<td bgcolor="#c47a00" class="p-now"></td>', body)
    assert re.search(
        r'<td bgcolor="#f3f3f3" class="p-alerted" '
        r'style="background:#f3f3f3;border:1.5px solid #76787b"></td>',
        body,
    )
    assert re.search(r'<td bgcolor="#ffffff" class="p-none"></td>', body)
    assert "title=" not in body
    # The axis, under the strips.
    places = [body.index(f">{text}<") for text in ("worker", *AXIS)]
    assert places == sorted(places)


def test_a_hostile_lane_name_is_escaped_and_styles_are_fixed() -> None:
    message = glance(lanes=(LaneRow(HOSTILE, ("0",) * 24),))
    body = render_email_html(message, max_body=EMAIL_MAX_BODY)
    tags = parsed(body)
    assert "script" not in tags.tags and "@everyone" not in body
    assert html.escape(HOSTILE.replace("@", "@" + ZWSP), quote=True) in body
    assert tags.styles == [email_html.DARK]


def test_a_cell_the_layout_does_not_know_is_drawn_as_none() -> None:
    message = glance(lanes=(LaneRow("nas", ("#000;background:url(x)", *("0",) * 23)),))
    body = render_email_html(message, max_body=EMAIL_MAX_BODY)
    assert "url(" not in body and "#000;" not in body
    assert cells(body)[0] == ("#ffffff", "p-none")


def test_needs_are_numbered_with_their_meta_and_link() -> None:
    body = render_email_html(glance(), max_body=EMAIL_MAX_BODY)
    for n in range(2):
        rank = re.search(rf'<b class="p-rank" style="[^"]*color:#8a4b00[^"]*">{n + 1}</b>', body)
        assert rank is not None
        link = re.search(
            rf'<a href="{BASE}/issues/{100 + n}" class="p-ink"[^>]*>need {n}</a>', body
        )
        assert link is not None and rank.start() < link.start()
        assert f"stream {n} on nas · Serious" in body
    # The needs come after the strips and before the sections, in a card of their own.
    places = [body.index(text) for text in ("now</td>", "need 0", "need 1", "Cleared: 40.")]
    assert places == sorted(places)
    assert body.count('class="p-card"') == 2
    # The link is a text link in the message's own words.
    assert re.search(
        rf'<a href="{BASE}/digests/9" class="p-link"[^>]*>Open the full digest →</a>', body
    )
    assert "Open in Panoptes" not in body


@pytest.mark.parametrize("limit", [3_500, 4_000, 4_500, 5_000, 6_000, 8_000, 12_000])
def test_the_strips_go_whole_and_the_needs_keep_their_count_under_a_tight_bound(
    limit: int,
) -> None:
    message = glance(count=5)
    body = render_email_html(message, max_body=limit)
    assert len(body) <= limit and parsed(body).open == []
    if "<table" not in body:
        return
    rows = body.count('class="p-ink2" style="width:100px')
    assert len(cells(body)) == 24 * rows
    if 0 < rows < len(LANES):
        assert f"And {len(LANES) - rows} more source" in body
    shown = body.count('<b class="p-rank"')
    assert shown == len(re.findall(r'href="https://panoptes.example.org/issues/1\d\d"', body))
    if shown < 5:
        assert f"And {5 - shown} more." in body
    else:
        assert "more." not in body
    assert FOOTER in body and "2 need you." in body


def test_strips_and_needs_both_appear_at_the_emails_bound() -> None:
    body = render_email_html(glance(count=5), max_body=EMAIL_MAX_BODY)
    assert len(cells(body)) == 48 and body.count('<b class="p-rank"') == 5


def test_needs_are_never_cut_to_make_room_for_the_strips() -> None:
    # No sections, which the strips would push out first.
    message = replace(glance(lanes=wide(4, 72)), needs=long_needs(5), sections=())
    without = render_email_html(replace(message, lanes=()), max_body=EMAIL_MAX_BODY)
    strips = len(email_html._strips(message, EMAIL_MAX_BODY))
    # Room for every need, or for all the strips beside some of them, but not for both.
    limit = len(without) + strips - 1
    body = render_email_html(message, max_body=limit)
    assert len(body) <= limit and parsed(body).open == []
    assert body.count('<b class="p-rank"') == 5 and "more." not in body
    drawn = body.count('class="p-ink2" style="width:100px')
    assert drawn < 4 and len(cells(body)) == 72 * drawn
    # What changed on the hosts still says so, in the head card.
    assert body.index("2 need you.</h1>") < body.index("◆ relay recreated") < body.index("need 0")
    assert len(render_email_html(message, max_body=limit + 1)) == limit + 1


def test_twelve_lanes_of_a_day_fit_beside_five_long_needs() -> None:
    sections = (
        Section(None, "◆ " + "relay recreated on two hosts, issues followed. " * 3, True),
        Section(None, "Also: " + ", ".join(f"topic number {n}" for n in range(10)) + ".", True),
        Section(None, "Cleared: 83.", False),
    )
    message = replace(glance(lanes=wide(12, 24)), needs=long_needs(5), sections=sections)
    body = render_email_html(message, max_body=EMAIL_MAX_BODY)
    assert len(body) <= EMAIL_MAX_BODY
    assert len(cells(body)) == 12 * 24
    assert body.count('<b class="p-rank"') == 5 and "more." not in body
    assert "Cleared: 83." in body


def test_lane_notes_sit_under_the_axis_in_the_head_card_escaped() -> None:
    message = replace(glance(), lane_notes=("◆ relay recreated on nas.", HOSTILE))
    body = render_email_html(message, max_body=EMAIL_MAX_BODY)
    escaped = html.escape(HOSTILE.replace("@", "@" + ZWSP), quote=True)
    assert "script" not in parsed(body).tags and escaped in body
    places = [body.index(text) for text in (">now<", "◆ relay recreated on nas.", escaped)]
    assert places == sorted(places)
    # Before the head card closes, which is before the first need.
    assert (
        body.index(escaped)
        < body.index('class="p-card"', body.index(">now<"))
        < body.index("need 0")
    )
    assert re.search(r'<div class="p-ink2" style="font-size:13px;color:#585d66">◆ relay', body)


def test_a_catch_up_draws_the_rows_that_fit_and_counts_the_rest() -> None:
    message = replace(glance(lanes=wide(12, 72)), needs=long_needs(5))
    body = render_email_html(message, max_body=EMAIL_MAX_BODY)
    assert len(body) <= EMAIL_MAX_BODY and parsed(body).open == []
    assert body.count('<b class="p-rank"') == 5 and "more." not in body
    drawn = body.count('class="p-ink2" style="width:100px')
    assert 0 < drawn < 12 and len(cells(body)) == 72 * drawn
    # The rows drawn are the first ones, and the rest are counted right under them.
    assert f"host {drawn - 1}<" in body and f"host {drawn}<" not in body
    line = f"And {12 - drawn} more sources."
    assert body.index(">now<") < body.index(line) < body.index("◆ relay recreated on nas.")
    assert re.search(rf'<div class="p-ink2" style="font-size:13px;color:#585d66">{line}', body)
    assert body.index("◆ relay recreated on nas.") < body.index("need 0")


def test_the_sources_the_digest_left_out_are_counted_with_those_that_did_not_fit() -> None:
    message = replace(glance(lanes=wide(12, 72)), needs=long_needs(5), more_lanes=3)
    body = render_email_html(message, max_body=EMAIL_MAX_BODY)
    drawn = body.count('class="p-ink2" style="width:100px')
    assert f"And {12 - drawn + 3} more sources." in body
    one = render_email_html(replace(glance(), more_lanes=1), max_body=EMAIL_MAX_BODY)
    assert len(cells(one)) == 48 and "And 1 more source." in one
    assert "more source" not in render_email_html(glance(), max_body=EMAIL_MAX_BODY)


def test_when_no_strip_fits_the_head_card_says_so() -> None:
    message = replace(glance(lanes=wide(12, 72)), needs=long_needs(5), more_lanes=3)
    without = render_email_html(replace(message, lanes=(), more_lanes=0), max_body=EMAIL_MAX_BODY)
    limit = len(without) + 1_000
    body = render_email_html(message, max_body=limit)
    assert len(body) <= limit and parsed(body).open == []
    assert cells(body) == [] and "more source" not in body
    assert body.count('<b class="p-rank"') == 5
    said = html.escape("The hosts' strips did not fit in this email.", quote=True)
    assert body.index("2 need you.</h1>") < body.index(said) < body.index("need 0")
    assert re.search(rf'<div class="p-ink2" style="font-size:13px;color:#585d66">{said}', body)
    assert "did not fit" not in render_email_html(glance(), max_body=EMAIL_MAX_BODY)
    bare = render_email_html(replace(glance(), lanes=()), max_body=EMAIL_MAX_BODY)
    assert "did not fit" not in bare


def test_an_axis_without_a_middle_is_drawn_empty() -> None:
    message = replace(glance(lanes=wide(2, 1)), lanes_axis=("1 h ago", "", "now"))
    body = render_email_html(message, max_body=EMAIL_MAX_BODY)
    assert parsed(body).open == []
    assert '<td>1 h ago</td><td align="center"></td><td align="right">now</td>' in body


def test_alerts_get_the_dark_version_too() -> None:
    m = Message("worker: it broke", (Section("Summary", "It broke.", True),), f"{BASE}/issues/1")
    body = render_email_html(m, max_body=EMAIL_MAX_BODY)
    assert parsed(body).styles == [email_html.DARK]
    assert body.count('class="p-card"') == 1 and "<td bgcolor=" not in body
    assert re.search(rf'<a href="{BASE}/issues/1" class="p-link"[^>]*>Open in Panoptes →</a>', body)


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
    assert body.endswith("</body></html>")


@pytest.mark.parametrize(
    ("label", "colour"),
    [
        ("What broke", email_html.AMBER_MARK),
        ("Still broken", email_html.AMBER_MARK),
        ("Can wait", email_html.GREY_MARK),
        ("New", email_html.AMBER_MARK),
        ("Still open", email_html.AMBER_MARK),
    ],
)
def test_each_section_has_its_marker(label: str, colour: str) -> None:
    body = render_email_html(digest(), max_body=MAX_BODY)
    heading = re.search(rf"<h2[^>]*>(?:(?!</h2>).)*{label}</h2>", body)
    assert heading is not None
    assert f"background:{colour}" in heading.group(0)


def test_the_marker_colours_are_the_apps_tokens() -> None:
    assert (email_html.AMBER_MARK, email_html.GREY_MARK) == ("#c47a00", "#76787b")


def test_no_marker_is_red_which_is_kept_for_hard_rules_and_unreachable_hosts() -> None:
    assert email_html.MARKS["Problems"] == email_html.AMBER_MARK
    assert set(email_html.MARKS.values()) == {email_html.AMBER_MARK, email_html.GREY_MARK}
    m = Message(
        "2 problems on worker",
        (Section("Summary", "It broke.", True),),
        None,
        items=(("Problems", (Item("It broke.", "worker", "", f"{BASE}/issues/1"),)),),
    )
    body = render_email_html(m, max_body=EMAIL_MAX_BODY)
    assert email_html.RED not in body and f"background:{email_html.AMBER_MARK}" in body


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
    m = Message("Host out of reach", (Section(None, "nas cannot be read.", True),), None)
    body = render_email_html(m, max_body=MAX_BODY)
    assert re.search(r"<h1[^>]*>Host out of reach</h1>", body) is not None
    assert body.count("Host out of reach") == 1
    assert "Open in Panoptes" not in body


def test_next_step_sits_on_the_wash() -> None:
    m = Message("worker: it broke", (Section("Next step", "Restart it.", True),), None)
    body = render_email_html(m, max_body=MAX_BODY)
    assert re.search(rf'style="[^"]*background:{email_html.WASH}[^"]*">Restart it\.', body)
    assert email_html.WASH == "#f3f3f3"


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


@pytest.mark.parametrize("limit", [MAX_BODY, 6_000])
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


def test_the_layout_has_no_box_shadow() -> None:
    for message in (digest(), glance()):
        body = render_email_html(message, max_body=EMAIL_MAX_BODY)
        assert "box-shadow" not in body
        assert f"color:{email_html.LINK}" in body and "#1552e0" not in body
