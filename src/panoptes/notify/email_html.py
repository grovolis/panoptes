"""The email layout: a message as Panoptes's own HTML, in the web app's look and verdict first.

Mail clients keep inline styles and little else, so the layout is tables in a 600 px column with
every style inline, the system fonts, no images, no remote resources and no script. It has no dark
theme of its own, which would need a `<style>` block; a client that darkens mail does it from
these colours. Untrusted text is made safe as in every format, by `message.py`'s `clean_text` and
`escape`, and only the markup written here is HTML.

The body keeps to its bound by leaving out whole pieces, never cutting inside a tag: the verdict,
the link and the footer always stay, a section's text is cut with the mark as in every format,
the counts stay whole or go, and the items that do not fit become one "And N more." line. When
the frame leaves too little room, as under a service's own small limit, the message is written as
the plain paragraphs of before.
"""

import html

from panoptes.notify.message import (
    CUT,
    EMAIL_MAX_BODY,
    LINK_TEXT,
    Item,
    ItemGroup,
    Message,
    Section,
    clean_text,
    clean_title,
    escape,
    fitted,
    paragraphs,
    safe_link,
)

# The light theme's tokens in web/src/style.css.
INK = "#111827"  # --ink
MUTED = "#5b6270"  # --muted
PAGE = "#f3f4f6"  # --bg
PANEL = "#ffffff"  # --panel
RULE = "#e3e5e8"  # --border
ACCENT = "#2f4fb5"  # --accent
ACCENT_BG = "#eef2fc"  # --accent-bg
ON_ACCENT = "#ffffff"  # --on-accent
# --att-bar: the ochre for a mark, where --att is the ochre for text.
OCHRE = "#c47a00"
SLATE = "#4b5260"  # --neu
FONT = "system-ui,-apple-system,'Segoe UI',Roboto,'Helvetica Neue',sans-serif"  # --sans

# The marker before each label Panoptes writes: ochre for what needs attention, slate for what
# can wait or is over. It is keyed on the label because a message carries no tone of its own, and
# without one a hard-rule alert cannot be told from another, so no label takes brick, which the web
# app keeps for hard rules and hosts that cannot be read.
MARKS = {
    "What broke": OCHRE,
    "Problems": OCHRE,
    "Still broken": OCHRE,
    "New": OCHRE,
    "Worse": OCHRE,
    "Still open": OCHRE,
    "Can wait": SLATE,
    "Fixed": SLATE,
}
# The label whose text is the one action recommended, on the indigo wash as in the web app.
_ACTION = "Next step"
MAX_HEADLINE = 200
# Below this much room for what the frame holds, the layout would show too little of it.
MIN_ROOM = 1_000

_TABLE = 'role="presentation" cellpadding="0" cellspacing="0" border="0"'
_OPEN = (
    f'<table {_TABLE} width="100%" style="background:{PAGE}">'
    '<tr><td align="center" style="padding:24px 8px">'
    f'<table {_TABLE} width="600" style="width:100%;max-width:600px;background:{PANEL};'
    f"border:1px solid {RULE};border-radius:6px;font-family:{FONT};font-size:15px;"
    f'line-height:1.5;color:{INK};text-align:left">'
)
_CLOSE = "</table></td></tr></table>"
_SMALL = f"font-size:13px;color:{MUTED}"


def _row(content: str, style: str = "padding:8px 24px") -> str:
    return f'<tr><td style="{style}">{content}</td></tr>'


def _untrusted(text: str) -> str:
    return escape(clean_text(Section(None, text, True), "html"), "html")


def _head(title: str, headline: str | None) -> str:
    heading, kicker = title, ""
    if headline:
        kicker = f'<div style="{_SMALL}">{escape(title, "html")}</div>'
        heading = clean_text(Section(None, headline[:MAX_HEADLINE], True), "html")
    h1 = (
        '<h1 style="margin:0;font-size:20px;line-height:1.3;font-weight:600">'
        f"{escape(heading, 'html')}</h1>"
    )
    return _row(kicker + h1, "padding:24px 24px 8px")


def _label(label: str) -> str:
    mark = MARKS.get(label)
    dot = ""
    if mark is not None:
        dot = (
            '<span style="display:inline-block;width:8px;height:8px;border-radius:2px;'
            f'margin-right:8px;background:{mark}"></span>'
        )
    return (
        '<h2 style="margin:0 0 4px;font-size:15px;font-weight:600">'
        f"{dot}{escape(label, 'html')}</h2>"
    )


def _section_frame(section: Section) -> tuple[str, str]:
    style = ""
    if section.label == _ACTION:
        style = f' style="padding:8px 12px;border-radius:6px;background:{ACCENT_BG}"'
    label = "" if section.label is None else _label(section.label)
    return f'<tr><td style="padding:8px 24px">{label}<div{style}>', "</div></td></tr>"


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


def _item(item: Item) -> str:
    title = _untrusted(item.title)
    if item.link is not None:
        title = f'<a href="{_href(item.link)}" style="color:{ACCENT};font-weight:600">{title}</a>'
    else:
        title = f"<b>{title}</b>"
    where = [_untrusted(item.where)] if item.where else []
    sub = " · ".join([*where, *([escape(item.seen, "html")] if item.seen else [])])
    if sub:
        sub = f'<div style="{_SMALL}">{sub}</div>'
    return _row(title + sub, f"padding:8px 0;border-top:1px solid {RULE}")


def _group_open(label: str) -> str:
    heading = _label(label) if label else ""
    return f'<tr><td style="padding:8px 24px">{heading}<table {_TABLE} width="100%">'


_GROUP_CLOSE = "</table></td></tr>"


def _more(count: int) -> str:
    return _row(f'<div style="color:{MUTED}">And {count} more.</div>')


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

    def cells(row: tuple[str, ...], tag: str, style: str = "") -> str:
        return "".join(
            f'<{tag} align="{"left" if n == 0 else "right"}"{style}>{_untrusted(text)}</{tag}>'
            for n, text in enumerate(row)
        )

    rule = f' style="border-bottom:1px solid {RULE}"'
    table = (
        '<table width="100%" cellpadding="4" cellspacing="0" border="0" style="font-size:13px">'
        f'<tr style="color:{MUTED}">{cells(header, "th", rule)}</tr>'
        + "".join(f"<tr>{cells(row, 'td')}</tr>" for row in rows if len(row) > 1)
        + "</table>"
    )
    return _row(table + _notes(counts))


_NOTE_OPEN = f'<div style="{_SMALL};padding-top:8px">'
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


def _link(link: str) -> str:
    href = _href(link)
    button = (
        f'<a href="{href}" style="display:inline-block;padding:10px 16px;border-radius:6px;'
        f'background:{ACCENT};color:{ON_ACCENT};font-weight:600;text-decoration:none">'
        f"{LINK_TEXT}</a>"
    )
    # The address in words too, for the plain-text part, which keeps a link's words alone.
    address = f'<div style="{_SMALL};padding-top:8px;word-break:break-all">{href}</div>'
    return _row(button + address, "padding:16px 24px")


def _footer(footer: str) -> str:
    return _row(
        escape(footer.strip(), "html"), f"padding:16px 24px;border-top:1px solid {RULE};{_SMALL}"
    )


def render_email_html(message: Message, *, max_body: int) -> str:
    """The message in the email layout, within `max_body` and never more than
    `EMAIL_MAX_BODY`."""
    limit = min(max_body, EMAIL_MAX_BODY)
    title = clean_title(message.title)
    head = _OPEN + _head(title, message.headline)
    tail = "" if message.link is None else _link(message.link)
    tail += ("" if message.footer is None else _footer(message.footer)) + _CLOSE
    total = sum(len(group) for _, group in message.items)
    reserve = len(_more(total)) if total else 0
    room = limit - len(head) - len(tail) - reserve
    if room < MIN_ROOM:
        return paragraphs(message, "html", title, max_body)
    # What was left out is short and says what is missing, so its room is kept before anything
    # else, and it stays when the table does not fit.
    notes = _notes_row(message.counts, room)
    sections, room = _sections(message.sections, room - len(notes))
    room += len(notes)
    counts = _counts(message.counts) if message.counts else ""
    if len(counts) > room:
        counts = notes
    room -= len(counts)
    items = _items(message.items, room + reserve) if total else ""
    return head + sections + items + counts + tail
