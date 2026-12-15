"""Build the digest's request, and read its answer as data and nothing more.

The titles, summaries and names in a digest came from the logs, the systems watched or an earlier
answer of a model, so each string is redacted again, hidden by the privacy level and cut, as in a
triage request; the fixed part carries none of it. The answer is treated as hostile, as a triage
answer is: bounded before it is parsed, exactly the schema's keys, its text tidied and cut, and
refused in Panoptes's own words without quoting it."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from panoptes.digest.content import DigestInput, DigestItem, DigestWindow
from panoptes.digest.prompt import FIELD_LIMIT, FIXED, SCHEMA
from panoptes.model.base import THINKING_TOKENS, Effort, ModelRequest
from panoptes.pipeline.maintenance import event_words
from panoptes.pipeline.redact import Redactor
from panoptes.triage.request import (
    SAMPLE_BYTES,
    BuiltRequest,
    cut_bytes,
    hidden_with_names,
    iso_utc,
    redact_for_model,
)
from panoptes.triage.response import strict_json, tidy, too_deep

# About 50 000 tokens, as for a triage request: the items past it are counted, not sent.
DATA_BYTES = 200_000
_MAX_REPLY = 64 * 1024
# The answer is one object; the room is for a provider that wraps it.
_MAX_DEPTH = 4
_KEYS = ("broke", "still_broken", "can_wait")
# A flapping host cannot make the request grow past these; the rest is counted.
MAX_WINDOWS = 10
MAX_EVENTS = 5


class InvalidSummary(ValueError):
    """The reply is not a digest summary."""


@dataclass(frozen=True)
class DigestSummary:
    broke: str
    still_broken: str
    can_wait: str

    def to_json(self) -> dict[str, str]:
        return {"broke": self.broke, "still_broken": self.still_broken, "can_wait": self.can_wait}

    def mapped(self, change: Callable[[str], str]) -> DigestSummary:
        return DigestSummary(
            tidy(change(self.broke), FIELD_LIMIT),
            tidy(change(self.still_broken), FIELD_LIMIT),
            tidy(change(self.can_wait), FIELD_LIMIT),
        )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def build_digest_request(
    digest: DigestInput,
    *,
    model: str,
    max_tokens: int,
    effort: Effort,
    timeout_s: float,
    redactor: Redactor,
    hide: Callable[[str], str] = lambda text: text,
    hide_name: Callable[[str], str] | None = None,
) -> BuiltRequest:
    """`hide_name`, when given, hides a source's name whole in place of `hide`, as a triage
    request hides it."""

    def text(value: str) -> str:
        # Redaction first, so that the hiding sees no secret; the cut last, so that the limit
        # holds for what is sent.
        return cut_bytes(hide(redact_for_model(value, redactor)), SAMPLE_BYTES)

    def source(value: str) -> str:
        if hide_name is None:
            return text(value)
        return cut_bytes(hide_name(redact_for_model(value, redactor)), SAMPLE_BYTES)

    def entry(item: DigestItem) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "category": item.category,
            "severity": item.severity,
            "title": text(item.title),
            "summary": text(item.summary),
            "source": source(item.source),
            "stream": None if item.stream is None else text(item.stream),
            "count": item.count,
            "flapping": item.flapping,
            "already_there": item.already_there,
        }
        # An observation is not counted by the hour: what it has is how often it began and how
        # long it held, which tell one that keeps coming back from one that stays.
        if item.kind == "observation":
            del fields["count"]
            fields["episodes"] = item.count
            fields["longest_minutes"] = item.longest_ms // 60_000
            fields["held_minutes"] = item.held_ms // 60_000
        # A line of several issues of one topic says so; one of a single issue is sent as it was.
        if item.issues > 1:
            fields |= {
                "topic": None if item.topic is None else text(item.topic),
                "issues": item.issues,
                "hosts": item.hosts,
                "streams": item.streams,
            }
        return fields

    def window(found: DigestWindow) -> dict[str, Any]:
        names = {*digest.source_names, *(event.host for event in found.events)}
        part: dict[str, Any] = {
            # Host names are hidden whole, as a source's own name is, wherever they stand in the
            # words.
            "events": [
                hidden_with_names(
                    event_words(event.kind, event.detail, event.host),
                    names,
                    lambda value: redact_for_model(value, redactor),
                    hide,
                    hide_name,
                    SAMPLE_BYTES,
                )
                for event in found.events[:MAX_EVENTS]
            ],
            "began": found.began,
            "stopped": found.stopped,
            "still": found.still,
        }
        if len(found.events) > MAX_EVENTS:
            part["more_events"] = len(found.events) - MAX_EVENTS
        return part

    counts: dict[str, dict[str, dict[str, int]]] = {}
    for source_name, streams in digest.counts.items():
        by_stream = counts.setdefault(source(source_name), {})
        for stream_name, by_category in streams.items():
            # Two names that redact to the same one add up rather than drop each other.
            into = by_stream.setdefault(text(stream_name) if stream_name else "", {})
            for category, count in by_category.items():
                into[category] = into.get(category, 0) + count
    data: dict[str, Any] = {
        "period": {"start": iso_utc(digest.start_ms), "end": iso_utc(digest.end_ms)},
    }
    if digest.maintenance:
        # Before the items, which is the order the instructions ask the digest to follow.
        data["maintenance"] = [window(found) for found in digest.maintenance[:MAX_WINDOWS]]
        if len(digest.maintenance) > MAX_WINDOWS:
            data["more_maintenance"] = len(digest.maintenance) - MAX_WINDOWS
    data |= {
        "items": [],
        "more": len(digest.items),
        "counts": counts,
        "muted": digest.muted,
        "ignored": digest.ignored,
    }
    # The frame with the largest "more" it can have, so that the items added after it fit.
    used = len(_json(data).encode("utf-8"))
    if used > DATA_BYTES:
        # Counts for thousands of streams; the items say as much, so they go first.
        del data["counts"]
        used = len(_json(data).encode("utf-8"))
    kept: list[dict[str, Any]] = []
    # Every item is worked on, those past the bound too, so that the strings a first build
    # gathers for hiding are all those a second build can send, whatever the hiding does to the
    # sizes.
    for part in [entry(item) for item in digest.items]:
        size = len(_json(part).encode("utf-8")) + (2 if kept else 0)
        if used + size > DATA_BYTES:
            break
        kept.append(part)
        used += size
    data["items"] = kept
    more = len(digest.items) - len(kept)
    if more:
        data["more"] = more
    else:
        del data["more"]
    return BuiltRequest(
        ModelRequest(
            model=model,
            fixed=FIXED,
            data=_json(data),
            schema=SCHEMA,
            max_tokens=max_tokens + THINKING_TOKENS,
            timeout_s=timeout_s,
            effort=effort,
        ),
        {},
    )


def parse_summary(text: str) -> DigestSummary:
    if len(text) > _MAX_REPLY:
        raise InvalidSummary("The reply is too long to be a digest.")
    if too_deep(text, _MAX_DEPTH):
        raise InvalidSummary("The reply is nested more deeply than a digest is.")
    try:
        document = strict_json(text)
    except ValueError, RecursionError:
        raise InvalidSummary("The reply is not valid JSON.") from None
    if not isinstance(document, dict) or set(document) != set(_KEYS):
        raise InvalidSummary("The reply does not have exactly the keys of the schema.")
    if not all(isinstance(document[key], str) for key in _KEYS):
        raise InvalidSummary("The reply has a value that is not a string.")
    found = DigestSummary(*(tidy(document[key], FIELD_LIMIT) for key in _KEYS))
    if not (found.broke or found.still_broken or found.can_wait):
        raise InvalidSummary("The reply says nothing.")
    return found
