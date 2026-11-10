"""XML and HTML: the text of an element with a sensitive name, and `name`/`value` attributes."""

import re

from panoptes.pipeline.redaction.text import BLANK, REDACTED, is_marked, lower_ascii, sub_declining
from panoptes.pipeline.redaction.words import (
    IF_RANDOM,
    NOT_SENSITIVE,
    SECRET,
    classify,
    is_null,
    looks_random,
)

# An element with its text when it has no child elements. The text may run over lines, as it
# does in a pretty-printed file.
_ELEMENT = re.compile(rf"<([A-Za-z_][\w.:-]*+)(?:{BLANK}[^<>\n]*+)?>([^<]*+)</\1>", re.ASCII)
# A tag that names a setting in one attribute and gives its value in another: `<property
# name="password" value="x"/>`, `<add key="password" value="x"/>`, `<input name="token"
# value="x">`. A password input says so in its type.
_TAG = re.compile(r"<[A-Za-z_][^<>\n]*+>", re.ASCII)
_ATTRIBUTE = re.compile(rf"([\w:-]++){BLANK}*+={BLANK}*+(\"[^\"\n]*+\"|'[^'\n]*+')", re.ASCII)
_NAMING_ATTRIBUTES = ("name", "key", "id")


def _keeps(kind: int, content: str) -> bool:
    if kind == NOT_SENSITIVE or not content or is_marked(content) or is_null(content):
        return True
    return kind == IF_RANDOM and REDACTED not in content and not looks_random(content)


def _element(found: re.Match[str]) -> str | None:
    name, content = found.group(1), found.group(2)
    if _keeps(classify(name.rpartition(":")[2]).kind, content.strip()):
        return None
    return found.group(0)[: found.start(2) - found.start()] + REDACTED + f"</{name}>"


def _tag_kind(attributes: dict[str, str]) -> int:
    """The strongest class among the names a tag gives: a secret, a prose word, or a bare key."""
    if lower_ascii(attributes.get("type", "")) == "password":
        return SECRET
    kinds = [classify(attributes.get(name, "")).kind for name in _NAMING_ATTRIBUTES]
    return min((kind for kind in kinds if kind != NOT_SENSITIVE), default=NOT_SENSITIVE)


def _tag(found: re.Match[str]) -> str:
    tag = found.group(0)
    if "value" not in tag.lower():
        return tag
    kind = _tag_kind({lower_ascii(name): value[1:-1] for name, value in _ATTRIBUTE.findall(tag)})

    def value(attribute: re.Match[str]) -> str:
        quoted = attribute.group(2)
        if lower_ascii(attribute.group(1)) != "value" or _keeps(kind, quoted[1:-1]):
            return attribute.group(0)
        lead = attribute.group(0)[: attribute.start(2) - attribute.start()]
        return f"{lead}{quoted[0]}{REDACTED}{quoted[0]}"

    return _ATTRIBUTE.sub(value, tag)


def redact_markup(text: str) -> str:
    return _TAG.sub(_tag, sub_declining(_ELEMENT, text, _element))
