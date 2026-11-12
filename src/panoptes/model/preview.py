"""What triage would send and cost: the last 24 hours replayed under each volume preset, and the
patterns a source learned, were they all triaged.

These are estimates. They count what the issue events and the pattern index recorded, and leave
out what a pass decides from text alone, such as a low-level problem that reads badly, and the
first read of a new stream.
"""

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import LargeBinary, and_, cast, func, literal, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    issue_events,
    issue_samples,
    issues,
    model_calls,
    patterns,
    runs,
    sources,
    streams,
)
from panoptes.model.base import Usage
from panoptes.model.presets import Price
from panoptes.model.spend import cost_micro, triage_choice, usd_text
from panoptes.store.model import ModelSettings, unpriced_call
from panoptes.store.pipeline import OVERFLOW
from panoptes.store.settings import VOLUME_PRESETS, PipelineSettings
from panoptes.store.views import learned_filter
from panoptes.triage.prompt import FIXED
from panoptes.triage.request import SAMPLE_BYTES

CostUnknown = Literal["no_provider", "unpriced"]

WINDOW_HOURS = 24
_HOUR_MS = 3_600_000
_SENT_TYPES = ("created", "escalated", "returned")
_SILENT = "obs:silent"
_IGNORE = "ignore"
# Rough sizes of a request, in bytes and tokens: a group's labels and fields around its
# samples, a sample's size when none is stored, a verdict's length, and bytes to a token.
_GROUP_BYTES = 400
_DEFAULT_SAMPLE_BYTES = 200
_OUTPUT_TOKENS = 120
_BYTES_PER_TOKEN = 4
_FIXED_TOKENS = math.ceil(len(FIXED.encode()) / _BYTES_PER_TOKEN)


@dataclass(frozen=True)
class Sending:
    """One problem a pass would have had to settle: an issue's event, or a first sighting."""

    at_ms: int
    stream: str
    kind: str
    level: int | None
    hard_rule: bool
    first_sighting: bool
    sample_bytes: int | None


@dataclass(frozen=True)
class Estimate:
    groups: int
    requests: int
    cost_micro: int | None


def triage_price(settings: ModelSettings) -> tuple[Price | None, CostUnknown | None]:
    preset, model, price = triage_choice(settings)
    if preset is None or model is None:
        return None, "no_provider"
    return (None, "unpriced") if price is None else (price, None)


def _is_sent(sending: Sending, values: Mapping[str, object]) -> bool:
    below = sending.level is not None and sending.level < _int(values, "triage_min_level")
    if sending.first_sighting:
        # One at the level is already an issue's own `created` event.
        return below and bool(values["triage_first_sightings"])
    return sending.hard_rule or sending.kind != "log" or not below


def _int(values: Mapping[str, object], name: str) -> int:
    value = values[name]
    if not isinstance(value, int):
        raise TypeError(name)
    return value


def _cost(
    groups: int,
    requests: int,
    sample_bytes: Sequence[int | None],
    values: Mapping[str, object],
    price: Price | None,
) -> int | None:
    if price is None:
        return None
    known = [size for size in sample_bytes if size is not None]
    sample = math.ceil(sum(known) / len(known)) if known else _DEFAULT_SAMPLE_BYTES
    group_bytes = _GROUP_BYTES + _int(values, "triage_samples") * sample * (
        1 + 2 * _int(values, "triage_context_lines")
    )
    input_tokens = groups * math.ceil(group_bytes / _BYTES_PER_TOKEN)
    fixed = requests * _FIXED_TOKENS
    # The fixed part is the same bytes in every request, which a provider with a cache prices
    # as a read of it.
    cached = price.cache_read is not None
    usage = Usage(
        input_tokens=input_tokens + (0 if cached else fixed),
        output_tokens=groups * _OUTPUT_TOKENS,
        cache_read_tokens=fixed if cached else 0,
    )
    return cost_micro(usage, price)[0]


def estimate(
    sendings: Sequence[Sending],
    values: Mapping[str, object],
    price: Price | None,
    *,
    window_start_ms: int,
) -> Estimate:
    """What the sendings would have made, with `values` holding the settings a volume preset
    sets. Each pass covers one interval and takes at most the limit on groups, hard rules first,
    in one request for each stream."""
    interval_ms = _int(values, "interval_seconds") * 1000
    passes: dict[int, list[Sending]] = defaultdict(list)
    for sending in sendings:
        if _is_sent(sending, values):
            passes[(sending.at_ms - window_start_ms) // interval_ms].append(sending)
    limit = _int(values, "triage_max_groups")
    kept: list[Sending] = []
    requests = 0
    for found in passes.values():
        taken = sorted(found, key=lambda s: (not s.hard_rule, s.at_ms))[:limit]
        kept.extend(taken)
        requests += len({s.stream for s in taken})
    cost = _cost(len(kept), requests, [s.sample_bytes for s in kept], values, price)
    return Estimate(len(kept), requests, cost)


def _sample_sizes(issue_ids: Any) -> Any:
    """The mean size of each issue's stored samples, as a request cuts them, for `issue_ids`."""
    s = issue_samples.c
    size = func.min(func.length(cast(s.text, LargeBinary)), SAMPLE_BYTES)
    return (
        select(s.issue_id, func.avg(size).label("bytes"))
        .where(s.issue_id.in_(issue_ids))
        .group_by(s.issue_id)
        .subquery("sizes")
    )


def _stream_label(stream_id: int | None, source_id: int) -> str:
    return f"source:{source_id}" if stream_id is None else str(stream_id)


def _bytes(average: float | None) -> int | None:
    return None if average is None else math.ceil(average)


async def sendings_since(conn: AsyncConnection, since_ms: int, now_ms: int) -> list[Sending]:
    c, e = issues.c, issue_events.c
    in_window = (e.type.in_(_SENT_TYPES), e.at_ms >= since_ms, e.at_ms <= now_ms)
    sizes = _sample_sizes(select(e.issue_id).where(*in_window))
    pin = func.coalesce(c.pin, streams.c.pin)
    rows = await conn.execute(
        select(
            e.at_ms,
            c.stream_id,
            c.source_id,
            c.kind,
            c.level,
            c.hard_rule,
            sizes.c.bytes,
        )
        .select_from(issue_events)
        .join(issues, issues.c.id == e.issue_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .outerjoin(sizes, sizes.c.issue_id == c.id)
        .where(
            *in_window,
            # A pass settles what is muted without the model; forever is a far-off time.
            or_(c.muted_until_ms.is_(None), c.muted_until_ms <= now_ms),
            not_(and_(c.kind == "observation", c.key == _SILENT)),
            not_(and_(c.kind == "log", c.during_learning)),
            or_(pin.is_(None), pin != _IGNORE),
        )
        .order_by(e.at_ms, e.id)
    )
    found = [
        Sending(
            row.at_ms,
            _stream_label(row.stream_id, row.source_id),
            row.kind,
            row.level,
            bool(row.hard_rule),
            False,
            _bytes(row.bytes),
        )
        for row in rows
    ]
    p = patterns.c
    sightings = await conn.execute(
        select(p.first_seen_ms, p.stream_id, p.level)
        .join(streams, streams.c.id == p.stream_id)
        .join(sources, sources.c.id == streams.c.source_id)
        .where(
            p.fingerprint != OVERFLOW,
            p.level.is_not(None),
            p.first_seen_ms >= since_ms,
            p.first_seen_ms <= now_ms,
            streams.c.first_seen_ms < since_ms,
            sources.c.learning_until_ms <= p.first_seen_ms,
        )
        .order_by(p.first_seen_ms)
    )
    found += [
        Sending(row.first_seen_ms, str(row.stream_id), "log", row.level, False, True, None)
        for row in sightings
    ]
    return found


def _body(found: Estimate) -> dict[str, Any]:
    cost = None if found.cost_micro is None else usd_text(found.cost_micro)
    return {"groups": found.groups, "requests": found.requests, "cost_usd": cost}


def _current_values(pipeline: PipelineSettings) -> dict[str, object]:
    """The settings a preset sets, as they are now."""
    return {name: getattr(pipeline, name) for name in VOLUME_PRESETS["balanced"]}


async def volume_preview(
    conn: AsyncConnection, settings: ModelSettings, pipeline: PipelineSettings, now_ms: int
) -> dict[str, Any]:
    since_ms = now_ms - WINDOW_HOURS * _HOUR_MS
    price, unknown = triage_price(settings)
    sendings = await sendings_since(conn, since_ms, now_ms)

    def body(values: Mapping[str, object]) -> dict[str, Any]:
        return _body(estimate(sendings, values, price, window_start_ms=since_ms))

    r = runs.c
    in_window = (r.started_ms >= since_ms, r.started_ms <= now_ms)
    recorded = (
        await conn.execute(
            select(
                func.count(),
                func.coalesce(func.sum(r.triaged), literal(0)),
                func.coalesce(func.sum(r.model_cost_micro), literal(0)),
                unpriced_call(model_calls.c.run_id.in_(select(r.id).where(*in_window))),
            ).where(*in_window)
        )
    ).one()
    return {
        "window_hours": WINDOW_HOURS,
        "recorded": {
            "runs": int(recorded[0]),
            "triaged": int(recorded[1]),
            "cost_usd": usd_text(int(recorded[2])),
            "cost_known": not recorded[3],
        },
        "current": body(_current_values(pipeline)),
        "presets": {name: body(values) for name, values in VOLUME_PRESETS.items()},
        "cost_unknown": unknown,
    }


async def baseline_estimate(
    conn: AsyncConnection, settings: ModelSettings, pipeline: PipelineSettings, now_ms: int
) -> dict[str, Any]:
    """What triaging the patterns the sources learned and triage has not yet settled would cost,
    as one pass without a limit on groups, leaving out what a pass settles without the model."""
    c = issues.c
    pin = func.coalesce(c.pin, streams.c.pin)
    waiting = (
        *learned_filter(),
        c.triaged_ms.is_(None),
        # What a pass settles without the model, as the volume preview leaves it out.
        or_(c.muted_until_ms.is_(None), c.muted_until_ms <= now_ms),
        or_(pin.is_(None), pin != _IGNORE),
        or_(c.hard_rule, c.level.is_(None), c.level >= pipeline.triage_min_level),
    )
    sizes = _sample_sizes(
        select(c.id).outerjoin(streams, streams.c.id == c.stream_id).where(*waiting)
    )
    rows = (
        await conn.execute(
            select(c.stream_id, c.source_id, sizes.c.bytes)
            .select_from(issues)
            .outerjoin(streams, streams.c.id == c.stream_id)
            .outerjoin(sizes, sizes.c.issue_id == c.id)
            .where(*waiting)
        )
    ).all()
    requests = len({_stream_label(row.stream_id, row.source_id) for row in rows})
    price, unknown = triage_price(settings)
    values = _current_values(pipeline)
    cost = _cost(len(rows), requests, [_bytes(row.bytes) for row in rows], values, price)
    return {
        "groups": len(rows),
        "requests": requests,
        "cost_usd": None if cost is None else usd_text(cost),
        "cost_unknown": unknown,
    }
