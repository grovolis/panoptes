import pytest

from panoptes.notify.message import (
    MAX_BODY,
    MAX_TITLE,
    Format,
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


def test_html_sections_are_paragraphs_with_a_bold_label() -> None:
    m = Message("T", (Section("Cause", "a & b", True), Section(None, "Ours.", False)), None)
    assert render(m, "html")[1] == "<p><b>Cause</b><br>a &amp; b</p><p>Ours.</p>"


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
    assert len(body) <= MAX_BODY == 8_000
    # The link is kept even when the text is cut.
    assert "https://example.org/x" in body
    assert body.count("…") == 1


def test_a_cut_never_splits_an_escape() -> None:
    m = Message("T", (Section(None, "&" * 9_000, True),), None)
    body = render(m, "html")[1]
    assert body.endswith("&amp;…</p>")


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
    assert render(m, "html")[1] == "<p>one<br>two</p>"


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        ("text", "Body\n\nhttps://example.org/issues/7"),
        ("html", '<p>Body</p><p><a href="https://example.org/issues/7">Open in Panoptes</a></p>'),
        ("markdown", "Body\n\n[Open in Panoptes](<https://example.org/issues/7>)"),
    ],
)
def test_the_link(fmt: Format, expected: str) -> None:
    m = Message("T", (Section(None, "Body", False),), "https://example.org/issues/7")
    assert render(m, fmt)[1] == expected


def test_a_link_cannot_break_out_of_its_markup() -> None:
    link = 'https://example.org/a"><script>x</script> )>'
    html_body = render(Message("T", (), link), "html")[1]
    assert "<script" not in html_body and html_body.count('"') == 2
    markdown_body = render(Message("T", (), link), "markdown")[1]
    target = markdown_body.split("](<", 1)[1]
    assert target.endswith(">)")
    assert not any(ch in target[:-2] for ch in ' <>"')


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        ("text", "Disk <b>full</b>\nBody"),
        ("html", "<p><b>Disk &lt;b&gt;full&lt;/b&gt;</b></p><p>Body</p>"),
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
