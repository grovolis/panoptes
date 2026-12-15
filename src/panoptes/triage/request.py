"""Build the request for one stream's problems.

Everything that comes from a log or from the systems watched is untrusted, so each string that
goes into the data section is redacted again here, whatever stage it passed before, and then
hidden by the privacy level; the fixed part carries none of it. That includes the names of a
change's details, and the context lines of a sample, which are redacted together since a secret can
span lines. The strings that are Panoptes's own words (a group's kind and reason, a change's
kind) are not.

One more rule runs here than in the redactor: a long run of base64 with upper case, lower case
and a digit in it goes. A key block logged by a logger that puts its own level on every line
becomes one event a line, and a line of its body alone has nothing redaction knows it by."""

import json
import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from panoptes.model.base import THINKING_TOKENS, ModelRequest
from panoptes.pipeline.maintenance import event_words
from panoptes.pipeline.normalise import TRUNCATED
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.triage.privacy import find_private
from panoptes.triage.prompt import FIXED, SCHEMA

if TYPE_CHECKING:
    # The store imports this module, so the type is only named here.
    from panoptes.store.maintenance import EventRef

SAMPLE_BYTES = 2_048
# The most a request's data section may hold, about 50 000 tokens: a stream with more is split
# across requests, well within what a provider takes in one.
REQUEST_BYTES = 200_000
# A topic is a model's short phrase; one longer than this is not one.
TOPIC_BYTES = 256
# A fact is at most 300 characters, so only hiding that lengthens it could reach this.
FACT_SENT_BYTES = 1_200
_ABOUT_BYTES = 8_192
_BASE_TOKENS = 400
_TOKENS_PER_GROUP = 300
_MAX_TOKENS = 8_192
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# A run rather than a whole word, since a title's masks can split a line of a key. Hex digests
# and container ids have no upper case, and are kept.
# The masks a title's template writes for digits and hex runs are read as part of the run, since
# a key line masked that way would otherwise reach the request in pieces too short to match.
_BASE64_RUN = re.compile(r"(?:[A-Za-z0-9+/]|<n>|<hex>|<id>){12,}+={0,2}+")
# A run of a key on its own is long; one cut by a mask can leave a tail of a few characters, so
# a masked run is read as a key from a shorter length.
_KEY_RUN = 40
_MASKED_KEY_RUN = 16
_MASKED_DIGITS = ("<n>", "<hex>", "<id>")
_UPPER = re.compile(r"[A-Z]")
_LOWER = re.compile(r"[a-z]")
_DIGIT = re.compile(r"[0-9]")
# Characters of the private use area, which stand for a name in a topic while it is hidden.
_MARK_BASE = 0xF0000
_MARKS = re.compile("[\U000f0000-\U000ffffd]")


@dataclass(frozen=True)
class Sample:
    at_ms: int
    text: str
    context: Sequence[str] = ()


@dataclass(frozen=True)
class Change:
    at_ms: int
    kind: str
    detail: Mapping[str, str]


@dataclass(frozen=True)
class Nearby:
    """A change linked to an issue on another stream of its host or on a host it names, by
    `pipeline/linked.py`'s rule. Here so that the store can make one without importing it."""

    at_ms: int
    kind: str
    relation: Literal["host", "named"]
    host: str
    stream: str | None
    detail: Mapping[str, str]


@dataclass(frozen=True)
class SpikeRef:
    """The spike the issue's stream was in when it began: Panoptes's own counts, no text."""

    lines: int
    usual: int
    times_usual: int


@dataclass(frozen=True)
class Before:
    """What happened the earlier times an issue appeared, as counts of those times. Panoptes's
    own record and no text from outside, so nothing in it is redacted or hidden. Here so that
    the store can make one without importing it."""

    episodes: int
    # Of the earlier times: those an alert was delivered in, and those the owner muted or ignored.
    alerted: int
    muted: int
    ignored: int
    # How they ended: by the owner's resolve, or by themselves.
    resolved_by_owner: int
    cleared_alone: int
    # How long one usually lasted before it was resolved, the median.
    usual_minutes: int
    # How long the time going on now has lasted, to set against the usual.
    this_time_minutes: int
    # Of the earlier times, how many the owner gave each reason at one tap for: it was expected,
    # it was noise, they knew and would fix it, it was not theirs to fix. Fixed choices, so the
    # owner's answers reach a later verdict without any words of theirs.
    said_expected: int = 0
    said_noise: int = 0
    said_will_fix: int = 0
    said_not_mine: int = 0


@dataclass(frozen=True)
class TriageGroup:
    issue_id: int
    kind: str
    title: str
    level: str | None
    count: int
    first_seen_ms: int
    last_seen_ms: int
    rate_vs_baseline: float | None
    reason: Literal[
        "new", "worse", "returned", "untriaged", "baseline", "hard_rule", "asked", "topic", "retry"
    ]
    samples: Sequence[Sample]
    changes: Sequence[Change]
    # None for an issue with no earlier time on record.
    before: Before | None = None
    nearby: Sequence[Nearby] = ()
    spike: SpikeRef | None = None


@dataclass(frozen=True)
class TidyTopic:
    """A topic for the tidy-up, here so that the store can make one without importing it."""

    topic: str
    # One title of an issue with the topic, so that the model can tell what the topic is about.
    example: str


@dataclass(frozen=True)
class StreamRef:
    source: str
    stream: str | None
    image: str | None


@dataclass(frozen=True)
class BuiltRequest:
    request: ModelRequest
    # Group label to issue id, which is how the answer finds its issues again.
    ids: Mapping[str, int]
    # The encoded size of each group's part of the data, so that a request can be split.
    group_bytes: Sequence[int] = ()
    # The facts it carries, by id, which are marked as used once a provider has answered it.
    fact_ids: tuple[int, ...] = ()
    # Issue id to how many earlier times its group told of, kept with the verdict so that the
    # owner is shown what the model was given and not what there is by then.
    episodes: Mapping[int, int] = field(default_factory=dict)

    @property
    def data_bytes(self) -> int:
        return len(self.request.data.encode("utf-8"))


def hidden_with_names(
    text: str,
    names: Collection[str],
    redacted: Callable[[str], str],
    hide: Callable[[str], str],
    hide_name: Callable[[str], str] | None,
    limit: int = TOPIC_BYTES,
) -> str:
    """Text as sent that can hold any source's name, which only `hide_name` knows to hide, cut
    to `limit` bytes. A topic is such text: a model wrote it from text it saw hidden, and Strict
    maps it back."""
    value = redacted(text)
    by_lower = {name.lower(): name for name in names if name}
    if hide_name is None or not by_lower:
        return _cut(hide(value), limit)
    # Each name found is held by a mark of its own while `hide` runs, so that `hide` reads the
    # same text in the build that gathers what to number and in the one that sends; a name
    # written out first would be read the second time as part of a hostname never numbered.
    value = _MARKS.sub("\ufffd", value)
    found: list[str] = []
    parts: list[str] = []
    position = 0
    # Names inside an address or hostname are left to `hide`, which hides the whole of it.
    for _, _, start, end in find_private(value):
        parts.append(_marked(value[position:start], by_lower, found))
        parts.append(value[start:end])
        position = end
    parts.append(_marked(value[position:], by_lower, found))
    hidden = hide("".join(parts))
    return _cut(
        _MARKS.sub(lambda mark: hide_name(found[ord(mark.group(0)) - _MARK_BASE]), hidden),
        limit,
    )


def _marked(text: str, by_lower: Mapping[str, str], found: list[str]) -> str:
    """`text` with each name in it, longest first and in any case, as the mark of its place in
    `found`. A name is matched as a run of characters, so that one run into other words still
    goes."""
    if not text:
        return text
    ordered = sorted(by_lower, key=len, reverse=True)
    # One group for each name, so that what matched is known by its group and not by its case,
    # which IGNORECASE folds further than `lower` does (the long s matches `s`).
    pattern = re.compile("|".join(f"({re.escape(name)})" for name in ordered), re.IGNORECASE)

    def mark(match: re.Match[str]) -> str:
        # Every alternative is a group, so a match always has one.
        name = by_lower[ordered[(match.lastindex or 1) - 1]]
        if name not in found:
            found.append(name)
        return chr(_MARK_BASE + found.index(name))

    return pattern.sub(mark, text)


def redact_for_model(value: str, redactor: Redactor) -> str:
    """Text from outside as it may go to a model: redacted, with key lines taken out."""
    return _without_key_lines(redactor.redact(_encodable(value)))


def cut_bytes(value: str, limit: int) -> str:
    """At most `limit` bytes of UTF-8, with the mark of a cut when anything was left off."""
    return _cut(value, limit)


def iso_utc(ms: int) -> str:
    return _iso(ms)


def build_request(
    stream: StreamRef,
    groups: Sequence[TriageGroup],
    *,
    about: str,
    model: str,
    timeout_s: float,
    redactor: Redactor,
    hide: Callable[[str], str] = lambda text: text,
    hide_name: Callable[[str], str] | None = None,
    topics: Sequence[str] = (),
    hide_names: Collection[str] = (),
    maintenance: Sequence[EventRef] = (),
    facts: Sequence[str] = (),
) -> BuiltRequest:
    """`hide_name`, when given, hides the source's name whole in place of `hide`. `topics` are
    the topics in use on the hub, which a model wrote after reading the logs of any source and
    so are treated as any other string from outside; under `hide_name` every name in
    `hide_names`, and the source's own, is hidden in each. `facts` are hidden the same way, since
    a model may have proposed one and the owner may name a host in one."""
    if not groups:
        raise ValueError("A triage request needs at least one group.")

    def redacted(value: str) -> str:
        return redact_for_model(value, redactor)

    def clean(value: str) -> str:
        # Redaction first, so that the hiding sees no secret.
        return hide(redacted(value))

    def text(value: str, limit: int = SAMPLE_BYTES) -> str:
        # The cut comes last, so that the limit holds for what is actually sent.
        return _cut(clean(value), limit)

    def lines(values: Sequence[str]) -> list[str]:
        # The rules read across lines (a key block, a key whose value is on the next line), so
        # lines that belong together are redacted together and only then told apart again.
        if not values:
            return []
        return [_cut(line, SAMPLE_BYTES) for line in clean("\n".join(values)).split("\n")]

    def optional(value: str | None) -> str | None:
        return None if value is None else text(value)

    def host(value: str) -> str:
        # Hidden whole under Strict, as the source's own name is.
        if hide_name is None:
            return text(value)
        return _cut(hide_name(redacted(value)), SAMPLE_BYTES)

    ids = {f"g{number}": group.issue_id for number, group in enumerate(groups, start=1)}
    data: dict[str, Any] = {}
    names = {stream.source, *hide_names}
    if about:
        data["about"] = text(about, _ABOUT_BYTES)
    if facts:
        data["facts"] = [
            hidden_with_names(fact, names, redacted, hide, hide_name, FACT_SENT_BYTES)
            for fact in facts
        ]
    data["stream"] = {
        "source": text(stream.source)
        if hide_name is None
        else _cut(hide_name(redacted(stream.source)), SAMPLE_BYTES),
        "stream": optional(stream.stream),
        "image": optional(stream.image),
    }
    if topics:
        data["topics"] = [
            hidden_with_names(topic, names, redacted, hide, hide_name) for topic in topics
        ]
    # Always present, so that a model never reads a missing key as a reason to doubt the rest.
    data["maintenance"] = [
        {
            "what": hidden_with_names(
                event_words(event.kind, event.detail, event.host),
                names,
                redacted,
                hide,
                hide_name,
                SAMPLE_BYTES,
            ),
            "at": _iso(event.at_ms),
        }
        for event in maintenance
    ]
    data["groups"] = [
        _group(label, group, text, lines, host) for label, group in zip(ids, groups, strict=True)
    ]
    sizes = tuple(len(_json(group).encode("utf-8")) for group in data["groups"])
    return BuiltRequest(
        ModelRequest(
            model=model,
            fixed=FIXED,
            data=_json(data),
            schema=SCHEMA,
            max_tokens=min(_MAX_TOKENS, _BASE_TOKENS + _TOKENS_PER_GROUP * len(groups))
            + THINKING_TOKENS,
            timeout_s=timeout_s,
        ),
        ids,
        sizes,
        episodes={
            group.issue_id: group.before.episodes for group in groups if group.before is not None
        },
    )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


_SAID = ("said_expected", "said_noise", "said_will_fix", "said_not_mine")


def _told(before: Before) -> dict[str, int]:
    """The counts, with what the owner said only where they said something, so that a request
    for a problem they never answered is no longer for it."""
    counts = asdict(before)
    return {key: n for key, n in counts.items() if n or key not in _SAID}


def _group(
    label: str,
    group: TriageGroup,
    text: Callable[[str], str],
    lines: Callable[[Sequence[str]], list[str]],
    host: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    rate = group.rate_vs_baseline
    # Left out where there is none, so that a request with no history is the bytes it was.
    before = {} if group.before is None else {"before": _told(group.before)}
    named = host or text
    nearby = (
        {
            "nearby_changes": [
                {
                    "at": _iso(change.at_ms),
                    "kind": change.kind,
                    "where": "this host" if change.relation == "host" else "a host it names",
                    "host": named(change.host),
                    **({} if change.stream is None else {"stream": text(change.stream)}),
                    "detail": _detail(change.detail, text),
                }
                for change in group.nearby
            ]
        }
        if group.nearby
        else {}
    )
    return {
        "id": label,
        "kind": group.kind,
        "title": text(group.title),
        "level": group.level,
        "count": group.count,
        "first_seen": _iso(group.first_seen_ms),
        "last_seen": _iso(group.last_seen_ms),
        "rate_vs_baseline": None if rate is None or not math.isfinite(rate) else round(rate, 2),
        "reason": group.reason,
        "samples": [
            {
                "at": _iso(sample.at_ms),
                "text": text(sample.text),
                "context": lines(sample.context),
            }
            for sample in group.samples
        ],
        "changes": [
            {
                "at": _iso(change.at_ms),
                "kind": change.kind,
                "detail": _detail(change.detail, text),
            }
            for change in group.changes
        ],
        **nearby,
        **(
            {}
            if group.spike is None
            else {
                "during_spike": {
                    "lines_in_hour": group.spike.lines,
                    "usual_per_hour": group.spike.usual,
                    "times_usual": group.spike.times_usual,
                }
            }
        ),
        **before,
    }


def _detail(detail: Mapping[str, str], text: Callable[[str], str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, value in detail.items():
        # A name is text from outside like a value, and two that redact to the same name must
        # not drop one another's value.
        key = text(name)
        result[key] = f"{result[key]}; {text(value)}" if key in result else text(value)
    return result


def _iso(ms: int) -> str:
    moment = _EPOCH + timedelta(milliseconds=ms)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _without_key_lines(text: str) -> str:
    return _BASE64_RUN.sub(_key_line, text)


def _key_line(found: re.Match[str]) -> str:
    run = found.group()
    masked = any(mask in run for mask in _MASKED_DIGITS)
    if len(run) < (_MASKED_KEY_RUN if masked else _KEY_RUN):
        return run
    if _UPPER.search(run) and _LOWER.search(run) and (masked or _DIGIT.search(run)):
        return REDACTED
    return run


def _encodable(value: str) -> str:
    # A lone surrogate cannot be encoded, and would fail the request after it was built.
    return value.encode("utf-8", "replace").decode("utf-8")


def _cut(value: str, limit: int) -> str:
    raw = value.encode("utf-8")
    if len(raw) <= limit:
        return value
    room = limit - len(TRUNCATED.encode("utf-8"))
    return raw[:room].decode("utf-8", "ignore") + TRUNCATED
