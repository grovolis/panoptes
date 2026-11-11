"""XML and HTML: the text of an element with a sensitive name, and `name`/`value` attributes.

An element is sensitive by its own name (`<password>x</password>`) or by the name it is given
in an attribute (`<param name="password">x</param>`); a tag that gives a name in one attribute
and a value in another (`<property name="password" value="x"/>`) loses the value.
"""

import re

from panoptes.pipeline.redaction.text import (
    BLANK,
    REDACTED,
    Edit,
    apply,
    is_marked,
    lower_ascii,
)
from panoptes.pipeline.redaction.words import (
    IF_RANDOM,
    NOT_SENSITIVE,
    SECRET,
    classify,
    is_null,
    looks_random,
)

# An opening tag, with its attributes. A tag that closes itself (`<a/>`) has no text.
_OPENING = re.compile(rf"<([A-Za-z_][\w.:-]*+)((?:{BLANK}[^<>\n]*+)?)>", re.ASCII)
_CLOSING = re.compile(rf"</([A-Za-z_][\w.:-]*+){BLANK}*+>", re.ASCII)
_TAG = re.compile(r"<[A-Za-z_][^<>\n]*+>", re.ASCII)
# One attribute. The name starts where no name character stands before it, so that a long run
# of such characters (an unquoted data URI, say) is read once and not again from each of its
# characters.
_ATTRIBUTE = re.compile(
    rf"(?<![\w:-])([\w:-]++){BLANK}*+={BLANK}*+(\"[^\"\n]*+\"|'[^'\n]*+')", re.ASCII
)
_NAMING_ATTRIBUTES = ("name", "key", "id")
_CDATA = ("<![CDATA[", "]]>")


def _keeps(kind: int, content: str) -> bool:
    if kind == NOT_SENSITIVE or not content or is_marked(content) or is_null(content):
        return True
    return kind == IF_RANDOM and REDACTED not in content and not looks_random(content)


def _named_kind(attributes: str) -> int:
    """The strongest class among the names a tag's attributes give: a secret, prose, a bare key."""
    if "=" not in attributes:
        return NOT_SENSITIVE
    given = {lower_ascii(name): value[1:-1] for name, value in _ATTRIBUTE.findall(attributes)}
    if lower_ascii(given.get("type", "")) == "password":
        return SECRET
    kinds = [classify(given.get(name, "")).kind for name in _NAMING_ATTRIBUTES]
    return min((kind for kind in kinds if kind != NOT_SENSITIVE), default=NOT_SENSITIVE)


def _redact_elements(text: str) -> str:
    """Redact the text of each sensitive element that has no child elements.

    The text runs to the first closing tag, which has to be the element's own (in any case),
    and may hold a `<` or a CDATA section; with no closing tag after it, to the end of the
    text. The closing tag found for one element is remembered for the next, so that a run of
    opening tags with no close is searched once.
    """
    edits: list[Edit] = []
    position = 0
    closing: re.Match[str] | None = None
    searched = False
    while (opening := _OPENING.search(text, position)) is not None:
        position = opening.end()
        name, attributes = opening.group(1), opening.group(2)
        if attributes.endswith("/"):
            continue
        kind = classify(name.rpartition(":")[2]).kind
        if kind == NOT_SENSITIVE:
            kind = _named_kind(attributes)
        if kind == NOT_SENSITIVE:
            continue
        if not searched or (closing is not None and closing.start() < position):
            closing, searched = _CLOSING.search(text, position), True
        if closing is None:
            # Never closed: the event ended inside the element, often because a joiner ended it
            # at the unindented closing tag, so what follows the tag is its text.
            if not _keeps(kind, text[position:].strip()):
                edits.append(Edit(position, len(text), REDACTED))
            break
        if lower_ascii(closing.group(1)) != lower_ascii(name):
            continue
        if _OPENING.search(text, position, closing.start()) is not None:
            continue  # it has child elements, which are read on their own
        content = text[position : closing.start()].strip()
        if content.startswith(_CDATA[0]) and content.endswith(_CDATA[1]):
            content = content[len(_CDATA[0]) : -len(_CDATA[1])].strip()
        if not _keeps(kind, content):
            edits.append(Edit(position, closing.start(), REDACTED))
            position = closing.end()
    return apply(text, edits)


def _tag(found: re.Match[str]) -> str:
    tag = found.group(0)
    if "value" not in tag.lower():
        return tag
    kind = _named_kind(tag)

    def value(attribute: re.Match[str]) -> str:
        quoted = attribute.group(2)
        if lower_ascii(attribute.group(1)) != "value" or _keeps(kind, quoted[1:-1]):
            return attribute.group(0)
        lead = attribute.group(0)[: attribute.start(2) - attribute.start()]
        return f"{lead}{quoted[0]}{REDACTED}{quoted[0]}"

    return _ATTRIBUTE.sub(value, tag)


def redact_markup(text: str) -> str:
    return _TAG.sub(_tag, _redact_elements(text))
