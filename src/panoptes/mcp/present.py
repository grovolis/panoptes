"""Every result a program is given passes here: labelled, hidden and bounded.

Text from outside Panoptes is redacted again on the way out, whatever stage it passed before, and
stripped of control and bidirectional-override characters, which can rewrite what a terminal or
an assistant's window shows. Under Strict, for the hub or for the grant, it is hidden as Strict
hides a request to the model, behind the grant's own aliases. Panoptes's own words are stripped
too. The summary beside a result is written from the result with its untrusted text emptied, so
it can only count and point, then handled as the rest is.

A budget counts the structured result and the summary together, as compact JSON. A list is cut at
whole items and says how many it left out; an item alone over the budget, or a result with no
list to cut, has its longest texts cut short and says so.
"""

import dataclasses
import itertools
import json
import math
import re
import unicodedata
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Annotated, Any, cast, get_args, get_origin

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from panoptes.auth.grants import Privacy, Scope
from panoptes.mcp import models
from panoptes.mcp.aliases import Aliases, Names
from panoptes.mcp.models import (
    HiddenName,
    Item,
    OpaqueText,
    Origin,
    OwnSentence,
    Refusal,
    Result,
    Untrusted,
    check_opaque,
)
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.pipeline.redaction.text import IGNORABLE
from panoptes.store.grants import Grant
from panoptes.triage.request import redact_for_model

__all__ = [
    "ACT_BYTES",
    "DOCTOR_BYTES",
    "ERROR_BYTES",
    "GET_BYTES",
    "KEY_BYTES",
    "LIST_BYTES",
    "LOGS_BYTES",
    "OVERVIEW_BYTES",
    "PROMPT_BYTES",
    "RESOURCE_BYTES",
    "OverBudget",
    "Presentation",
    "cut",
    "effective_privacy",
    "present",
    "size_of",
    "strip_controls",
]

OVERVIEW_BYTES = 6 * 1024
LIST_BYTES = 8 * 1024
GET_BYTES = 8 * 1024
LOGS_BYTES = 16 * 1024
DOCTOR_BYTES = 4 * 1024
ACT_BYTES = 2 * 1024
RESOURCE_BYTES = 8 * 1024
PROMPT_BYTES = 1024
ERROR_BYTES = 512

# A key of a mapping is a label, never a body of text; a longer one is cut here, before any budget.
KEY_BYTES = 256
ELLIPSIS = "\u2026"
_ELLIPSIS_BYTES = len(ELLIPSIS.encode())
# Each cut shortens the longest text left, so a result converges in a few; this only stops a bug
# from spinning.
_MAX_CUTS = 10_000
# Texts cut shorter than this say too little to be worth keeping each; a list of them loses its
# last entries instead.
_READABLE = 64
_ORIGINS = frozenset((*get_args(Origin), None))

# C0 and C1 controls but the line feed and the tab, which text keeps; the bidirectional marks,
# embeddings, overrides and isolates; the line and paragraph separators; and lone surrogates,
# which cannot be encoded at all. Characters drawn as nothing (`IGNORABLE`, and every other format
# character) go too: one inside a secret, an address or a source's name would hide it from the
# redactor and from Strict, and a run of tag characters spells a sentence no one sees.
_CONTROLS = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]"
)


def strip_controls(text: str) -> str:
    text = _CONTROLS.sub("", text)
    if text.isascii():
        return text
    # Every other character of category C (format, private use, unassigned) splits a word as
    # surely as a control does, and none of it is drawn as text.
    return "".join(
        char
        for char in IGNORABLE.sub("", text)
        if char in "\n\t" or not unicodedata.category(char).startswith("C")
    )


def effective_privacy(hub: Privacy, grant: Privacy) -> Privacy:
    # Anything but two standards is strict, so a level this version does not know hides more.
    return "standard" if (hub, grant) == ("standard", "standard") else "strict"


def privacy_of(hub: Privacy, grant: Grant) -> Privacy:
    """The level a grant's results are presented under. The owner's own app sees what the web
    app shows: Strict keeps the owner's names from assistants, not from the owner."""
    if Scope.OWNER in grant.scopes:
        return "standard"
    return effective_privacy(hub, grant.privacy)


@dataclass(frozen=True)
class Presentation:
    """What a result is presented under: whose it is, the hub's privacy level, the hub's redactor
    (with the secrets it holds), the grant's aliases, the source names Strict hides whole, and
    the tool's budget in bytes."""

    grant: Grant
    hub_privacy: Privacy
    redactor: Redactor
    aliases: Aliases
    known_names: Collection[str]
    budget: int
    # Hidden only as words of their own; `known_names` are hidden wherever they run into others.
    stream_names: Collection[str] = ()

    @property
    def privacy(self) -> Privacy:
        return privacy_of(self.hub_privacy, self.grant)

    def clean(self, text: str) -> str:
        """Outside text as a program may see it."""
        # Controls go first, since one inside a secret would hide it from the redactor and then
        # be stripped, leaving the secret whole. Redacted as for the model, key lines included.
        text = redact_for_model(strip_controls(text), self.redactor)
        if self.privacy == "strict":
            text = self.aliases.hide(text, self._names)
        return text

    def name(self, value: str) -> str:
        """A host's or stream's name as a program may see it: whole as the grant's alias under
        Strict, whether or not the hub still knows the name, and as outside text otherwise."""
        if self.privacy != "strict":
            return self.clean(value)
        stripped = strip_controls(value)
        return self.aliases.name(stripped) if stripped else ""

    @cached_property
    def _names(self) -> Names:
        # Stripped as the text is, or a name holding a character the text loses (a variation
        # selector after an emoji) would never be found in it; one stripped to nothing is gone.
        # Prepared once, since a hub may hold thousands of streams and a result many texts.
        return Names(map(strip_controls, self.known_names), map(strip_controls, self.stream_names))


# The modules whose models a reply may be made of: the contract alone, so that a subclass made
# elsewhere cannot add to what is sent.
CONTRACTS = frozenset({models.__name__})


class OverBudget(Exception):
    """A result too large for its budget in Panoptes's own words alone, which is a bug in the
    tool: there is nothing outside to cut."""


def present(model: Result, ctx: Presentation) -> CallToolResult:
    """The reply a program is sent for `model`, handled and within its budget: a refusal within
    the error budget and marked as an error, whatever the tool's own budget is."""
    if type(model).__module__ not in CONTRACTS:
        raise TypeError(f"{type(model).__name__} is not a result of the contract.")
    refused = isinstance(model, Refusal)
    if ctx.privacy == "strict":
        # Every name the result marks is hidden in its free text too, the names of hosts the hub
        # no longer knows among them, and before any cut, so that a name cut from its own field
        # is still found in a title.
        hosts, streams = _marked_names(model)
        ctx = dataclasses.replace(
            ctx,
            known_names=[*ctx.known_names, *hosts],
            stream_names=[*ctx.stream_names, *streams],
        )
    structured, summary = _present(model, ctx, ERROR_BYTES if refused else ctx.budget)
    return CallToolResult(
        content=[TextContent(type="text", text=summary)],
        structured_content=structured,
        is_error=refused,
    )


def size_of(structured: dict[str, Any], summary: str) -> int:
    """What a budget counts: both parts as compact JSON, the summary as the string it is sent as."""
    return _encoded(structured) + _encoded(summary)


def cut[T](
    items: Sequence[T], budget: int, measure: Callable[[T], int] | None = None
) -> tuple[list[T], int]:
    """The items from the first that fit in `budget` bytes together, and how many were left out.
    `measure` is an item's size, by default its compact JSON and a separator; it is not called
    past the first item that does not fit."""
    size = measure or _item_size
    kept: list[T] = []
    used = 0
    for item in items:
        used += size(item)
        if used > budget:
            break
        kept.append(item)
    return kept, len(items) - len(kept)


def _present(model: Result, ctx: Presentation, budget: int) -> tuple[dict[str, Any], str]:
    if model.cut_at is not None:
        result = _fit_list(model, model.cut_at, ctx, budget)
    else:
        result = _handled(_trimmed(model, budget), ctx)
    if _excess(result, ctx, budget) > 0:
        shrunk = _shrink(result, lambda part: _excess(part, ctx, budget), budget)
        if shrunk is None:
            raise OverBudget(f"{type(model).__name__} is over its budget in its own words.")
        result = shrunk
    return _parts(result, ctx)


def _fit_list(model: Result, field: str, ctx: Presentation, budget: int) -> Result:
    """The result with as many whole items as fit, each handled only once it may be kept, so
    that a long list costs only what is sent."""
    if "omitted" not in type(model).model_fields:
        raise TypeError(f"{type(model).__name__} cuts its {field} but cannot say how many.")
    raw: list[Item] = list(getattr(model, field))
    already: int = getattr(model, "omitted", 0)
    base = _handled(_trimmed(model.model_copy(update={field: []}), budget), ctx)
    handled: dict[int, Item] = {}

    def item(index: int) -> Item:
        if index not in handled:
            handled[index] = _handled(_trimmed(raw[index], budget), ctx)
        return handled[index]

    def with_items(items: list[Item]) -> Result:
        kept = base.model_copy(update={field: items, "omitted": already + len(raw) - len(items)})
        # Inside the fitting, so that a cursor made from the items kept is counted too.
        return kept.after_cut(items)

    room = budget - _size(with_items([]), ctx)
    kept, _ = cut(range(len(raw)), room, lambda index: _item_size(item(index)))
    count = len(kept)
    while count > 0 and _excess(with_items([item(i) for i in range(count)]), ctx, budget) > 0:
        count -= 1
    if count == 0 and raw:
        first = _shrink(item(0), lambda part: _excess(with_items([part]), ctx, budget), budget)
        if first is not None:
            return with_items([first])
        # The outside text beside the list leaves no room even for the item cut short: the whole
        # result is cut, that text with it, keeping the one item.
        whole = _shrink(with_items([item(0)]), lambda part: _excess(part, ctx, budget), budget)
        if whole is None:
            raise OverBudget(f"An item of {type(model).__name__} is over its budget by itself.")
        return whole
    return with_items([item(i) for i in range(count)])


def _parts(result: Result, ctx: Presentation) -> tuple[dict[str, Any], str]:
    return _scrubbed(result.model_dump(mode="json")), _summary(result, ctx)


def _scrubbed(value: Any) -> Any:
    """Every string of the JSON, keys included, stripped once more: the last word whatever type
    a model declared."""
    if isinstance(value, str):
        return strip_controls(value)
    if isinstance(value, list):
        return [_scrubbed(item) for item in value]
    if isinstance(value, dict):
        return {_scrubbed(key): _scrubbed(item) for key, item in value.items()}
    return value


def _summary(result: Result, ctx: Presentation) -> str:
    blind = cast(Result, _rebuild(result, _blinded, _same))
    return ctx.clean(blind.summary())


def _size(result: Result, ctx: Presentation) -> int:
    return size_of(*_parts(result, ctx))


def _excess(result: Result, ctx: Presentation, budget: int) -> int:
    return _size(result, ctx) - budget


def _encoded(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _item_size(item: object) -> int:
    value = item.model_dump(mode="json") if isinstance(item, BaseModel) else item
    return _encoded(value) + 1


def _same(text: str) -> str:
    return text


def _handled[M: BaseModel](model: M, ctx: Presentation) -> M:
    def pair(key: str, value: str, cleaned: str) -> str:
        # A mapping's key says what its value is (`password`), which the value alone does not.
        key, value = strip_controls(key), strip_controls(value)
        together = redact_for_model(f"{key}={value}", ctx.redactor)
        apart = f"{redact_for_model(key, ctx.redactor)}={redact_for_model(value, ctx.redactor)}"
        return cleaned if together == apart else REDACTED

    def group(value: Untrusted) -> Untrusted:
        return _group_texts(
            value, ctx.clean, lambda key, _index: _key(ctx.clean(key)), pair, ctx.name
        )

    return cast(M, _rebuild(model, group, _own_words, ctx.clean))


def _own_words(text: str) -> str:
    stripped = strip_controls(text)
    # The same object when nothing changed, so that an enum's member stays one.
    return text if stripped == text else stripped


def _key(text: str) -> str:
    encoded = text.encode()
    if len(encoded) <= KEY_BYTES:
        return text
    return encoded[: KEY_BYTES - _ELLIPSIS_BYTES].decode(errors="ignore") + ELLIPSIS


def _blinded(group: Untrusted) -> Untrusted:
    # Keys become their places, so that a summary can still count a mapping's entries.
    return _group_texts(group, lambda _text: "", lambda _key, index: str(index))


def _marked(field: FieldInfo, kind: type) -> bool:
    def marked(annotation: Any) -> bool:
        if get_origin(annotation) is Annotated and any(
            isinstance(mark, kind) for mark in annotation.__metadata__
        ):
            return True
        return any(marked(arg) for arg in get_args(annotation))

    return any(isinstance(mark, kind) for mark in field.metadata) or marked(field.annotation)


def _opaque(text: str) -> str:
    # Again here, since a model copied or constructed without validation skips the check.
    try:
        return check_opaque(text)
    except ValueError:
        raise ValueError("A result holds an opaque value outside its characters.") from None


def _rebuild(
    value: Any,
    group: Callable[[Untrusted], Untrusted],
    own: Callable[[str], str],
    sentence: Callable[[str], str] | None = None,
) -> Any:
    """`value` with each untrusted group replaced by `group`'s, each sentence of Panoptes's by
    `sentence`'s (by `own`'s when it is None) and each other text by `own`'s."""
    if isinstance(value, Untrusted):
        return group(value)
    if isinstance(value, BaseModel):
        update = {}
        for name, field in type(value).model_fields.items():
            text: Callable[[str], str]
            if _marked(field, OpaqueText):
                text = _opaque
            elif sentence is not None and _marked(field, OwnSentence):
                text = sentence
            else:
                text = own
            update[name] = _rebuild(getattr(value, name), group, text, sentence)
        return value.model_copy(update=update)
    if isinstance(value, list | tuple):
        return type(value)(_rebuild(item, group, own, sentence) for item in value)
    if isinstance(value, dict):
        return {
            (own(key) if isinstance(key, str) else key): _rebuild(item, group, own, sentence)
            for key, item in value.items()
        }
    if isinstance(value, str):
        return own(value)
    return value


def _group_texts(
    group: Untrusted,
    text: Callable[[str], str],
    key: Callable[[str, int], str],
    pair: Callable[[str, str, str], str] | None = None,
    name: Callable[[str], str] | None = None,
) -> Untrusted:
    """`group` with each text passed through `text`, or through `name` for a field marked as a
    name, each key through `key` and each text under a key judged with it by `pair`."""

    def texts(value: Any, each: Callable[[str], str]) -> Any:
        if isinstance(value, str):
            return each(value)
        if isinstance(value, list | tuple):
            return type(value)(texts(item, each) for item in value)
        if isinstance(value, dict):
            mapped: dict[str, Any] = {}
            for index, (label_of, item) in enumerate(value.items()):
                label = key(label_of, index)
                # Two keys that read the same once handled, both redacted say, are both kept.
                while label in mapped:
                    label = f"{label} ({index})"
                kept = texts(item, each)
                if pair is not None:
                    kept = _paired(label_of, item, kept, pair)
                mapped[label] = kept
            return mapped
        return value

    update = {}
    for field_name, field in type(group).model_fields.items():
        if field_name == "origin":
            continue
        each = name if name is not None and _name_kind(field) is not None else text
        update[field_name] = texts(getattr(group, field_name), each)
    # Neither cleaned nor cut, so only one of the contract's own words is kept.
    if group.origin not in _ORIGINS:
        update["origin"] = None
    return group.model_copy(update=update)


def _name_kind(field: FieldInfo) -> str | None:
    def found(annotation: Any) -> str | None:
        if get_origin(annotation) is Annotated:
            for mark in annotation.__metadata__:
                if isinstance(mark, HiddenName):
                    return mark.kind
        for arg in get_args(annotation):
            if (kind := found(arg)) is not None:
                return kind
        return None

    for mark in field.metadata:
        if isinstance(mark, HiddenName):
            return mark.kind
    return found(field.annotation)


def _marked_names(value: Any) -> tuple[list[str], list[str]]:
    """Every host's and every stream's name `value` marks, anywhere in it."""
    hosts: list[str] = []
    streams: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, Untrusted):
            for field_name, field in type(item).model_fields.items():
                kind = _name_kind(field)
                if kind is None:
                    continue
                held = getattr(item, field_name)
                for text in held if isinstance(held, list | tuple) else [held]:
                    if isinstance(text, str):
                        (hosts if kind == "host" else streams).append(text)
        elif isinstance(item, BaseModel):
            for field_name in type(item).model_fields:
                walk(getattr(item, field_name))
        elif isinstance(item, list | tuple):
            for part in item:
                walk(part)
        elif isinstance(item, dict):
            for part in item.values():
                walk(part)

    walk(value)
    return hosts, streams


def _paired(key: str, raw: Any, kept: Any, pair: Callable[[str, str, str], str]) -> Any:
    """`kept` with each text under `key`, in a list however deep, judged with the key; a mapping
    within is judged by its own keys."""
    if isinstance(raw, str):
        return pair(key, raw, kept)
    if isinstance(raw, list | tuple):
        return type(kept)(_paired(key, r, k, pair) for r, k in zip(raw, kept, strict=True))
    return kept


def _shrink[M: BaseModel](part: M, excess: Callable[[M], int], budget: int) -> M | None:
    """`part`, marked as cut short, cut until `excess` is no longer above nothing, or None if
    nothing outside is left to cut. Its longest untrusted texts go first and alike, so that what
    is kept of each is as much as the budget allows; but where that would leave texts too short
    to read, a list or mapping of them loses its last entries instead."""
    part = part.model_copy(update={"truncated": True})
    for _ in range(_MAX_CUTS):
        over = excess(part)
        if over <= 0:
            return part
        lengths = _lengths(part)
        level = _level(lengths, over) if any(lengths) else 0
        entries = _entries(part)
        biggest = max(range(len(entries)), key=lambda i: entries[i][0], default=-1)
        count, size = entries[biggest] if entries else (0, 0)
        if (count > 1 and level < _READABLE) or (count and not any(lengths)):
            # As many entries as their share of the size says are over, and at least one.
            keep = min(count - 1, count - math.ceil(over * count / max(size, 1)))
            part = _dropped(part, biggest, max(0, keep))
        elif any(lengths):
            part = _texts_in(part, _shortened_to(level))
        else:
            return None
    return None


def _entries(part: BaseModel) -> list[tuple[int, int]]:
    """The number of entries and the size of each list or mapping in an untrusted group."""
    found: list[tuple[int, int]] = []

    def measure(value: Any) -> Any:
        found.append((len(value), _encoded(value)))
        return value

    _collections_in(part, measure)
    return found


def _dropped[M: BaseModel](part: M, which: int, keep: int) -> M:
    seen = itertools.count()

    def drop(value: Any) -> Any:
        return value if next(seen) != which else _first(value, keep)

    return _collections_in(part, drop)


def _trimmed[M: BaseModel](part: M, budget: int) -> M:
    """`part` with no group holding more entries, nested ones counted, than could fit at three
    bytes each, marked as cut short when any went: done before anything is cleaned, so that a
    group of a million lines costs what can be sent, not what was read."""
    cap = max(1, budget // 3)
    cut_any = [False]

    def cap_one(held: Any) -> Any:
        capped = _capped(held, [cap])
        if _count(capped) != _count(held):
            cut_any[0] = True
        return capped

    trimmed = _collections_in(part, cap_one)
    return trimmed.model_copy(update={"truncated": True}) if cut_any[0] else part


def _count(held: Any) -> int:
    if isinstance(held, dict):
        return len(held) + sum(_count(value) for value in held.values())
    if isinstance(held, list | tuple):
        return len(held) + sum(_count(value) for value in held)
    return 0


def _capped(held: Any, left: list[int]) -> Any:
    """`held` with at most `left[0]` entries in all, nested ones counted, the first kept."""
    if isinstance(held, dict):
        kept_items = {}
        for key, value in held.items():
            if left[0] <= 0:
                break
            left[0] -= 1
            kept_items[key] = _capped(value, left)
        return kept_items
    if isinstance(held, list | tuple):
        kept: list[Any] = []
        for value in held:
            if left[0] <= 0:
                break
            left[0] -= 1
            kept.append(_capped(value, left))
        return type(held)(kept)
    return held


def _first(held: Any, keep: int) -> Any:
    if isinstance(held, dict):
        return dict(itertools.islice(held.items(), keep))
    return type(held)(itertools.islice(held, keep))


def _collections_in[M: BaseModel](part: M, collection: Callable[[Any], Any]) -> M:
    """`part` with each list or mapping held by an untrusted group passed through `collection`,
    in a fixed order."""

    def group(value: Untrusted) -> Untrusted:
        fields = [name for name in type(value).model_fields if name != "origin"]
        update = {}
        for name in fields:
            held = getattr(value, name)
            update[name] = collection(held) if isinstance(held, list | tuple | dict) else held
        return value.model_copy(update=update)

    return cast(M, _rebuild(part, group, _same))


def _lengths(part: BaseModel) -> list[int]:
    lengths: list[int] = []

    def measure(text: str) -> str:
        lengths.append(len(text.encode()))
        return text

    _texts_in(part, measure)
    return lengths


def _shortened_to(level: int) -> Callable[[str], str]:
    def shorten(text: str) -> str:
        encoded = text.encode()
        if len(encoded) <= level:
            return text
        if level == 0:
            return ""
        return encoded[:level].decode(errors="ignore") + ELLIPSIS

    return shorten


def _level(lengths: Sequence[int], over: int) -> int:
    """The length, in bytes before the mark of a cut, to cut every longer text to so that
    together they lose at least `over` bytes."""
    ordered = [*sorted(lengths, reverse=True), 0]
    total = 0
    for count, length in enumerate(ordered[:-1], start=1):
        total += length
        level = (total - count * _ELLIPSIS_BYTES - over) // count
        if level >= ordered[count]:
            return max(0, level)
    return 0


def _texts_in[M: BaseModel](part: M, text: Callable[[str], str]) -> M:
    """`part` with each untrusted text, keys apart, passed through `text` in a fixed order."""

    def group(value: Untrusted) -> Untrusted:
        return _group_texts(value, text, lambda name, _index: name)

    return cast(M, _rebuild(part, group, _same))
