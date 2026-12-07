"""The email layout: a message as Panoptes's own HTML, in the web app's look, verdict first.

Mail clients keep inline styles and little else, so the layout is tables in a 600 px column with
every colour inline, the system fonts, no images, no remote resources and no script. Those inline
colours are the light version. The dark version is one fixed `<style>` block, `DARK`, a media
query of class rules that each win with `!important`; a client that ignores the block, as many do,
still has every colour inline and shows the light version whole. Nothing from a message reaches the
block, a class name or a colour: a strip's cell picks its colour and class from fixed maps, and an
unknown cell is drawn empty. Untrusted text is made safe as in every format, by `message.py`'s
`clean_text` and `escape`, and only the markup written here is HTML.

The body keeps to its bound by leaving out whole pieces, never cutting inside a tag: the document
and its style block, the verdict, the lane notes, the link and the footer always stay; the needs
come next, and those that do not fit become one "And N more." line; then as many whole strips as
fit, from the top, so that no need is ever left out for them, with the sources left out counted
under them, or a line in the head card saying that none fitted; a section's text is cut with the
mark as in every format, the counts stay whole or go, and the items that do not fit become one
"And N more." line. When the frame leaves too little room, as under a service's own small limit,
the message is written as the plain paragraphs of before.
"""

import html

from panoptes.notify.message import (
    CUT,
    EMAIL_MAX_BODY,
    LINK_TEXT,
    Item,
    ItemGroup,
    LaneRow,
    Message,
    Section,
    clean_text,
    clean_title,
    escape,
    fitted,
    paragraphs,
    safe_link,
)

# Night Watch's light tokens, kept here so that a message does not change when the web app's look
# does. The web app's typefaces are not sent (no remote resources), so the system fonts stand in
# for them.
PAGE = "#f6f6f7"
WINDOW = "#ffffff"
EDGE = "#e6e7ea"
LINE = "#e8e9eb"
INK = "#121417"
INK2 = "#585d66"
LINK = "#1f5fd1"
AMBER = "#8a4b00"  # amber for text
AMBER_MARK = "#c47a00"  # amber for a mark
RED = "#b93026"
SHADES = ("#f3f3f3", "#dedfe0", "#b8b9bb", "#76787b")
GREY_MARK = SHADES[3]
WASH = SHADES[0]
FONT = "system-ui,-apple-system,'Segoe UI',Roboto,'Helvetica Neue',sans-serif"

# A strip's cell, by its value: the light colour inline and the class that the dark version
# recolours. The alerted outline is drawn by its own style.
CELL_COLOURS: dict[str | None, str] = {
    "0": SHADES[0],
    "1": SHADES[1],
    "2": SHADES[2],
    "3": SHADES[3],
    "now": AMBER_MARK,
    "earlier": "#efd9b3",
    "down": RED,
    # The dashboard hatches maintenance; mail cannot draw stripes reliably.
    "maintenance": "#c9ccd2",
    "alerted": SHADES[0],
    None: WINDOW,
}
_CELL_CLASSES: dict[str | None, str] = {
    **{shade: f"p-c{shade}" for shade in "0123"},
    **{mark: f"p-{mark}" for mark in ("now", "earlier", "down", "maintenance", "alerted")},
    None: "p-none",
}

# The dark version, Night Watch's dark tokens. Only these classes appear in the markup.
_DARK_RULES = (
    ("p-page", "background:#0a0b0d;color:#eef0f2"),
    ("p-card", "background:#0f1013;border-color:#1f2125"),
    ("p-ink", "color:#eef0f2"),
    ("p-ink2", "color:#a2a7af"),
    ("p-rule", "border-color:#1d1f23"),
    ("p-rank", "color:#ffc266"),
    ("p-link", "color:#8fb2ff"),
    ("p-ring", "border-color:#f5a524"),
    ("p-c0", "background:#1a1b1e"),
    ("p-c1", "background:#2d2e32"),
    ("p-c2", "background:#505256"),
    ("p-c3", "background:#8d9094"),
    ("p-earlier", "background:#6b4c1a"),
    ("p-now", "background:#f5a524"),
    ("p-down", "background:#ff6b5e"),
    ("p-maintenance", "background:#3a3d44"),
    ("p-alerted", "background:#1a1b1e;border-color:#8d9094"),
    ("p-none", "background:#0f1013"),
)
DARK = (
    "@media (prefers-color-scheme: dark){"
    + "".join(
        f".{name}{{{';'.join(d + '!important' for d in rules.split(';'))}}}"
        for name, rules in _DARK_RULES
    )
    + "}"
)

# The marker before each label Panoptes writes: amber for what needs attention, grey for what
# can wait or is over. It is keyed on the label because a message carries no tone of its own, and
# without one a hard-rule alert cannot be told from another, so no label takes red, which the web
# app keeps for hard rules and hosts that cannot be read.
MARKS = {
    "What broke": AMBER_MARK,
    "Problems": AMBER_MARK,
    "Still broken": AMBER_MARK,
    "New": AMBER_MARK,
    "Worse": AMBER_MARK,
    "Still open": AMBER_MARK,
    "Can wait": GREY_MARK,
    "Fixed": GREY_MARK,
}
_MARK_CLASSES = {AMBER_MARK: "p-now", GREY_MARK: "p-c3"}
# The label whose text is the one action recommended, on the wash.
_ACTION = "Next step"
MAX_HEADLINE = 200
# Below this much room for what the frame holds, the layout would show too little of it.
MIN_ROOM = 1_000

_TABLE = 'role="presentation" cellpadding="0" cellspacing="0" border="0"'
_OPEN = (
    "<!DOCTYPE html><html><head>"
    '<meta name="color-scheme" content="light dark">'
    '<meta name="supported-color-schemes" content="light dark">'
    f"<style>{DARK}</style></head>"
    f'<body class="p-page" style="margin:0;background:{PAGE}">'
    f'<table {_TABLE} width="100%" class="p-page" style="background:{PAGE}">'
    '<tr><td align="center" style="padding:24px 8px">'
    f'<table {_TABLE} width="600" class="p-ink" style="width:100%;max-width:600px;'
    f"font-family:{FONT};font-size:15px;"
    f'line-height:1.5;color:{INK};text-align:left">'
)
_CLOSE = "</table></td></tr></table></body></html>"
_CARD_OPEN = (
    f'<tr><td class="p-card" style="background:{WINDOW};border:1px solid {EDGE};'
    f'border-radius:16px;padding:12px 22px"><table {_TABLE} width="100%">'
)
_CARD_CLOSE = "</table></td></tr>"
_GAP = '<tr><td style="height:12px;font-size:0;line-height:0"></td></tr>'
_SMALL_STYLE = f"font-size:13px;color:{INK2}"
_SMALL = f'class="p-ink2" style="{_SMALL_STYLE}"'


def _row(content: str, style: str = "padding:8px 0", css_class: str = "") -> str:
    attr = f' class="{css_class}"' if css_class else ""
    return f'<tr><td{attr} style="{style}">{content}</td></tr>'


def _untrusted(text: str) -> str:
    return escape(clean_text(Section(None, text, True), "html"), "html")


def _head(message: Message, title: str) -> str:
    heading, beside = title, message.kicker or ""
    if message.headline:
        beside = message.kicker or title
        heading = clean_text(Section(None, message.headline[:MAX_HEADLINE], True), "html")
    # The ring mark, drawn as a bordered cell since mail takes no images, in a table of its own
    # so that the row's height does not stretch it.
    ring = (
        f'<td style="width:16px"><table {_TABLE}><tr><td class="p-ring" style="width:10px;'
        f'height:10px;border:3px solid {INK};border-radius:50%;font-size:0;line-height:0">'
        "</td></tr></table></td>"
    )
    brand = (
        f'<table {_TABLE} width="100%"><tr>{ring}'
        '<td style="padding-left:8px;font-weight:700">Panoptes</td>'
        f'<td align="right" {_SMALL}>{escape(beside, "html")}</td></tr></table>'
    )
    h1 = (
        '<h1 style="margin:14px 0 0;font-size:24px;font-weight:650;line-height:1.2;'
        f'letter-spacing:-0.025em">{escape(heading, "html")}</h1>'
    )
    sub = ""
    if message.subline:
        sub = f"<div {_SMALL}>{escape(message.subline.strip(), 'html')}</div>"
    return _row(brand + h1 + sub, "padding:8px 0")


def _cell(value: str | None) -> str:
    # A value the layout does not know is drawn as an hour without a source.
    if value not in CELL_COLOURS:
        value = None
    colour = CELL_COLOURS[value]
    # The colour and the class alone, since a strip of many hours must stay small: the dark
    # class wins over `bgcolor` without an inline style. Only the outline needs one.
    style = ""
    if value == "alerted":
        style = f' style="background:{colour};border:1.5px solid {SHADES[3]}"'
    return f'<td bgcolor="{colour}" class="{_CELL_CLASSES[value]}"{style}></td>'


_STRIP_TABLE = 'role="presentation" cellpadding="0" cellspacing="2" border="0" width="100%"'
_NAME_STYLE = (
    f"width:100px;font-size:12.5px;line-height:14px;color:{INK2};"
    "white-space:nowrap;overflow:hidden;text-overflow:ellipsis"
)


def _strip(row: LaneRow) -> str:
    cells = "".join(_cell(value) for value in row.cells)
    name = f'<td width="100" class="p-ink2" style="{_NAME_STYLE}">{_untrusted(row.name)}</td>'
    return (
        f'<table {_STRIP_TABLE} style="table-layout:fixed;margin:0 0 3px">'
        f"<tr>{name}{cells}</tr></table>"
    )


def _axis(message: Message) -> str:
    if message.lanes_axis is None:
        return ""
    left, middle, right = (escape(words, "html") for words in message.lanes_axis)
    return (
        f'<table {_STRIP_TABLE} class="p-ink2" style="table-layout:fixed;font-size:12px;'
        f'line-height:1.4;color:{INK2}"><tr><td width="100" style="width:100px"></td>'
        f"<td>{left}</td>"
        f'<td align="center">{middle}</td><td align="right">{right}</td></tr></table>'
    )


def _small(text: str) -> str:
    return f"<div {_SMALL}>{escape(text, 'html')}</div>"


def _more_sources(count: int) -> str:
    return _small(f"And {count:,} more {'source' if count == 1 else 'sources'}.")


NO_STRIPS = _row(_small("The hosts' strips did not fit in this email."), "padding:0 0 8px")


def _strips(message: Message, room: int) -> str:
    """As many whole strips as fit in `room`, from the top, with the axis and the count of the
    sources left out; or nothing when not one fits."""
    if not message.lanes:
        return ""
    axis = _axis(message)
    total = len(message.lanes) + message.more_lanes
    # The widest count the line could need, so that a strip never takes the line's room.
    reserve = len(_more_sources(total))
    used = len(_row("", "padding:8px 0")) + len(axis)
    rows: list[str] = []
    for n, lane in enumerate(message.lanes, 1):
        strip = _strip(lane)
        counted = n < len(message.lanes) or message.more_lanes > 0
        if used + len(strip) + (reserve if counted else 0) > room:
            break
        rows.append(strip)
        used += len(strip)
    if not rows:
        return ""
    left = total - len(rows)
    more = _more_sources(left) if left else ""
    return _row("".join(rows) + axis + more, "padding:8px 0")


# A lane note is short; one that is not is cut, so that the head stays small.
MAX_LANE_NOTE = 300


def _lane_notes(notes: tuple[str, ...]) -> str:
    """What changed on the hosts, as small lines in the head card, whether or not the strips fit,
    since they are short and say what changed."""
    lines = [
        fitted(clean_text(Section(None, n, True), "html"), "html", MAX_LANE_NOTE) for n in notes
    ]
    joined = "".join(f"<div {_SMALL}>{kept}</div>" for kept, _ in lines)
    return _row(joined, "padding:0 0 8px") if joined else ""


def _label(label: str) -> str:
    mark = MARKS.get(label)
    dot = ""
    if mark is not None:
        dot = (
            f'<span class="{_MARK_CLASSES[mark]}" style="display:inline-block;width:8px;'
            f'height:8px;margin-right:8px;border-radius:2px;background:{mark}"></span>'
        )
    return (
        '<h2 style="margin:0 0 4px;font-size:15px;font-weight:600">'
        f"{dot}{escape(label, 'html')}</h2>"
    )


def _section_frame(section: Section) -> tuple[str, str]:
    attrs = ""
    if section.label == _ACTION:
        attrs = f' class="p-c0" style="padding:8px 12px;border-radius:8px;background:{WASH}"'
    label = "" if section.label is None else _label(section.label)
    return f'<tr><td style="padding:8px 0">{label}<div{attrs}>', "</div></td></tr>"


def _sections(sections: tuple[Section, ...], room: int) -> tuple[str, int]:
    parts: list[str] = []
    for section in sections:
        opening, closing = _section_frame(section)
        frame = len(opening) + len(closing)
        if room - frame <= len(CUT):
            break
        kept, cut = fitted(clean_text(section, "html"), "html", room - frame)
        parts.append(opening + kept + closing)
        room -= frame + len(kept)
        if cut:
            break
    return "".join(parts), room


def _href(link: str) -> str:
    return html.escape(safe_link(link), quote=True)


_LINK_STYLE = f"color:{LINK};font-weight:600"


def _linked_title(item: Item, *, css_class: str = "p-link", style: str = _LINK_STYLE) -> str:
    title = _untrusted(item.title)
    if item.link is None:
        return f"<b>{title}</b>"
    return f'<a href="{_href(item.link)}" class="{css_class}" style="{style}">{title}</a>'


def _meta(item: Item) -> str:
    where = [_untrusted(item.where)] if item.where else []
    sub = " · ".join([*where, *([escape(item.seen, "html")] if item.seen else [])])
    return f"<div {_SMALL}>{sub}</div>" if sub else ""


_NEED_STYLE = f"color:{INK};font-weight:600;text-decoration:none"


def _need(rank: int, item: Item) -> str:
    number = (
        '<td style="width:28px;vertical-align:top"><b class="p-rank" '
        f'style="color:{AMBER};font-size:18px;line-height:1.3">{rank}</b></td>'
    )
    # In ink, as the mockup has it: the ranked titles are the page, not links beside it.
    title = _linked_title(item, css_class="p-ink", style=_NEED_STYLE)
    content = f"<td>{title}{_meta(item)}</td>"
    return _row(
        f'<table {_TABLE} width="100%"><tr>{number}{content}</tr></table>',
        f"padding:12px 0;border-bottom:1px solid {LINE}",
        "p-rule",
    )


def _needs(needs: tuple[Item, ...], room: int) -> str:
    """As many needs as fit in `room`, whole and ranked, and the count of the rest, for which
    `room` must already hold the line."""
    reserve = len(_more(len(needs)))
    rows: list[str] = []
    for rank, item in enumerate(needs, 1):
        row = _need(rank, item)
        last = rank == len(needs)
        if len(row) + (0 if last else reserve) > room:
            break
        rows.append(row)
        room -= len(row)
    if len(rows) < len(needs):
        rows.append(_more(len(needs) - len(rows)))
    return "".join(rows)


def _item(item: Item) -> str:
    return _row(
        _linked_title(item) + _meta(item),
        f"padding:8px 0;border-top:1px solid {LINE}",
        "p-rule",
    )


def _group_open(label: str) -> str:
    heading = _label(label) if label else ""
    return f'<tr><td style="padding:8px 0">{heading}<table {_TABLE} width="100%">'


_GROUP_CLOSE = "</table></td></tr>"


def _more(count: int) -> str:
    return _row(f"<div {_SMALL}>And {count} more.</div>")


def _items(groups: tuple[ItemGroup, ...], room: int) -> str:
    """As many items as fit in `room`, whole, and the count of the rest, for which `room` must
    already hold the line."""
    total = sum(len(group) for _, group in groups)
    reserve = len(_more(total))
    parts: list[str] = []
    shown = 0
    for label, group in groups:
        opening = _group_open(label)
        rows: list[str] = []
        for item in group:
            row = _item(item)
            frame = 0 if rows else len(opening) + len(_GROUP_CLOSE)
            last = shown + 1 == total
            if len(row) + frame + (0 if last else reserve) > room:
                break
            rows.append(row)
            room -= len(row) + frame
            shown += 1
        if rows:
            parts.append(opening + "".join(rows) + _GROUP_CLOSE)
        if len(rows) < len(group):
            break
    if shown < total:
        parts.append(_more(total - shown))
    return "".join(parts)


def _counts(counts: tuple[tuple[str, ...], ...]) -> str:
    header, *rows = counts

    def cells(row: tuple[str, ...], tag: str, attrs: str = "") -> str:
        return "".join(
            f'<{tag} align="{"left" if n == 0 else "right"}"{attrs}>{_untrusted(text)}</{tag}>'
            for n, text in enumerate(row)
        )

    rule = f' class="p-rule" style="border-bottom:1px solid {LINE}"'
    table = (
        '<table width="100%" cellpadding="4" cellspacing="0" border="0" style="font-size:13px">'
        f'<tr class="p-ink2" style="color:{INK2}">{cells(header, "th", rule)}</tr>'
        + "".join(f"<tr>{cells(row, 'td')}</tr>" for row in rows if len(row) > 1)
        + "</table>"
    )
    return _row(table + _notes(counts))


_NOTE_OPEN = f'<div class="p-ink2" style="{_SMALL_STYLE};padding-top:8px">'
_NOTE_CLOSE = "</div>"


def _notes(counts: tuple[tuple[str, ...], ...]) -> str:
    # A row of one cell, after the header.
    return "".join(
        _NOTE_OPEN + _untrusted(row[0]) + _NOTE_CLOSE for row in counts[1:] if len(row) == 1
    )


def _notes_row(counts: tuple[tuple[str, ...], ...], room: int) -> str:
    """The notes on their own row, cut like a section to fit `room`, or nothing."""
    room -= len(_row(""))
    parts: list[str] = []
    for row in counts[1:]:
        if len(row) != 1:
            continue
        frame = len(_NOTE_OPEN) + len(_NOTE_CLOSE)
        if room - frame <= len(CUT):
            break
        kept, cut = fitted(clean_text(Section(None, row[0], True), "html"), "html", room - frame)
        parts.append(_NOTE_OPEN + kept + _NOTE_CLOSE)
        room -= frame + len(kept)
        if cut:
            break
    return _row("".join(parts)) if parts else ""


def _link(link: str, words: str | None) -> str:
    href = _href(link)
    anchor = (
        f'<a href="{href}" class="p-link" style="color:{LINK};font-weight:600;'
        f'text-decoration:none">{escape(words or LINK_TEXT, "html")} →</a>'
    )
    # The address in words too, for the plain-text part Apprise writes from this, which keeps a
    # link's words alone.
    address = (
        f'<div class="p-ink2" style="font-size:12px;color:{INK2};padding-top:4px;'
        f'word-break:break-all">{href}</div>'
    )
    return _row(anchor + address, "padding:16px 0 12px")


def _footer(footer: str) -> str:
    return _row(
        escape(footer.strip(), "html"),
        f"padding:12px 24px;text-align:center;font-size:12px;color:{INK2}",
        "p-ink2",
    )


def render_email_html(message: Message, *, max_body: int) -> str:
    """The message in the email layout, within `max_body` and never more than
    `EMAIL_MAX_BODY`."""
    limit = min(max_body, EMAIL_MAX_BODY)
    title = clean_title(message.title)
    head = _OPEN + _CARD_OPEN + _head(message, title)
    notes_lines = _lane_notes(message.lane_notes)
    # The needs and what follows them sit in a card of their own; without needs, one card holds
    # everything.
    split = _CARD_CLOSE + _GAP + _CARD_OPEN if message.needs else ""
    tail = "" if message.link is None else _link(message.link, message.link_text)
    tail += _CARD_CLOSE + ("" if message.footer is None else _footer(message.footer)) + _CLOSE
    total = sum(len(group) for _, group in message.items)
    reserve = len(_more(total)) if total else 0
    need_reserve = len(_more(len(message.needs))) if message.needs else 0
    # Kept for saying that no strip fitted, so that strips never vanish without a word.
    unfitted = len(NO_STRIPS) if message.lanes else 0
    room = limit - len(head) - len(notes_lines) - len(split) - len(tail) - reserve - need_reserve
    room -= unfitted
    if room < MIN_ROOM:
        return paragraphs(message, "html", title, max_body)
    # An email is never short of a need for the sake of the strips: the needs are fitted first,
    # and the strips, drawn above them, take whole rows of the room that is left.
    needs = ""
    if message.needs:
        needs = _needs(message.needs, room + need_reserve)
        room += need_reserve - len(needs)
    strips = _strips(message, room + unfitted)
    if strips:
        room += unfitted - len(strips)
    elif message.lanes:
        strips = NO_STRIPS
    # What was left out is short and says what is missing, so its room is kept before anything
    # else after the needs, and it stays when the table does not fit.
    notes = _notes_row(message.counts, room)
    sections, room = _sections(message.sections, room - len(notes))
    room += len(notes)
    counts = _counts(message.counts) if message.counts else ""
    if len(counts) > room:
        counts = notes
    room -= len(counts)
    items = _items(message.items, room + reserve) if total else ""
    return head + strips + notes_lines + split + needs + sections + items + counts + tail
