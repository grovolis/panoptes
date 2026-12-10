"""A hub's configuration as a `Document`, read from the database and never from a secret.

Nothing here opens the secrets table, and a source's stored `config` is read only for the fields
the file holds, so that a certificate or an address cannot reach the file by being stored beside
them.
"""

import dataclasses
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.agent.protocol import AGENT_PORT
from panoptes.api.routines import name_problem as routine_name_problem
from panoptes.db.schema import channels as channel_rows
from panoptes.db.schema import ignore_rules, issues, pending_streams, sources, streams
from panoptes.learning import alone
from panoptes.pipeline.bursts import WHOLE
from panoptes.pipeline.types import Level
from panoptes.rebuild.document import (
    MAX_TOLERANCE,
    ROUTINE_PERIODS,
    ChannelEntry,
    DependencyEntry,
    Document,
    DocumentRefused,
    FactEntry,
    HostEntry,
    HostKind,
    Problem,
    QuietEntry,
    RoutineEntry,
    RuleEntry,
    RuleKind,
    StreamEntry,
    read_document,
    write_document,
)
from panoptes.store import dependencies as dependency_store
from panoptes.store import facts as fact_store
from panoptes.store import quiet_hours as quiet
from panoptes.store import routines as routine_store
from panoptes.store.heartbeat import SECRET as HEARTBEAT_SECRET
from panoptes.store.model import get_model_settings
from panoptes.store.notify import WEBPUSH, get_notification_settings, list_channels
from panoptes.store.pipeline import AGENT_KIND, HA_KIND, LOCAL_KIND
from panoptes.store.routines import ON_MISS
from panoptes.store.secrets import has_secret
from panoptes.store.settings import get_pipeline_settings

SAME_NAME = "Two hosts are called {name}. Rename one before exporting."
UNREADABLE = (
    "This hub's configuration would not read back from a file ({place}: {sentence}). "
    "Change it on its page before exporting."
)

_HOST_KINDS: dict[str, HostKind] = {
    LOCAL_KIND: "docker_local",
    AGENT_KIND: "docker_agent",
    HA_KIND: "home_assistant",
}
# A rule's stored kind is the file's, except a fingerprint, which the file cannot hold since a
# fingerprint means nothing on another hub; it is written as the title it stands for.
_RULE_KINDS: tuple[RuleKind, ...] = ("stream", "regex", "title")
_MAX_TITLE = 2_000


@dataclass(frozen=True)
class ExportSummary:
    hosts: int
    channels: int
    rules: int
    rules_left_out: int


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def summary_text(summary: ExportSummary) -> str:
    line = (
        f"Exported {_count(summary.hosts, 'host', 'hosts')}, "
        f"{_count(summary.channels, 'channel', 'channels')} and "
        f"{_count(summary.rules, 'rule', 'rules')}"
    )
    if summary.rules_left_out:
        verb = "was" if summary.rules_left_out == 1 else "were"
        issue = "issue is" if summary.rules_left_out == 1 else "issues are"
        line += f"; {summary.rules_left_out} {'rule' if summary.rules_left_out == 1 else 'rules'}"
        line += f" whose {issue} gone {verb} left out"
    return line + "."


async def export_document(conn: AsyncConnection) -> tuple[Document, ExportSummary]:
    hosts, names = await _hosts(conn)
    streams_by_id = await _stream_names(conn, names)
    rules, left_out, named = await _rules(conn, streams_by_id)
    host_hours, stream_hours = await _quiet_hours(conn, names, streams_by_id)
    hosts = tuple(dataclasses.replace(h, quiet_hours=host_hours.get(h.name, ())) for h in hosts)
    held_facts = await _facts(conn, names, streams_by_id)
    pending_streams_held, pending_rules, pending_facts = await _pending(conn, names)
    held_facts += pending_facts
    stream_routines = await _routines(conn, streams_by_id)
    held_streams = (
        await _streams(
            conn,
            streams_by_id,
            named
            | set(stream_hours)
            | set(stream_routines)
            | {(f.host, f.stream) for f in held_facts if f.host and f.stream},
            stream_hours,
            stream_routines,
        )
        + pending_streams_held
    )
    rules += pending_rules

    # As for a host: a restored channel is off until its address is typed, and the file's own
    # choice is what the next restore of this export should keep.
    held = select(channel_rows.c.id, channel_rows.c.restore_enabled).where(
        channel_rows.c.restore_enabled.is_not(None)
    )
    restore_enabled = {row.id: row.restore_enabled for row in await conn.execute(held)}
    channels = tuple(
        ChannelEntry(
            c.name,
            c.kind,
            c.alerts,
            c.digest,
            c.notices,
            bool(restore_enabled.get(c.id, c.enabled)),
        )
        for c in await list_channels(conn)
        # A browser's subscription is made in that browser, which no file can bring back.
        if c.kind != WEBPUSH
    )
    document = Document(
        pipeline={
            name: int(value) if isinstance(value, Level) else value
            for name, value in dataclasses.asdict(await get_pipeline_settings(conn)).items()
        },
        model=dict((await get_model_settings(conn)).model_dump(mode="json")),
        notifications=dict((await get_notification_settings(conn)).model_dump()),
        hosts=hosts,
        streams=held_streams,
        channels=channels,
        rules=rules,
        heartbeat=await has_secret(conn, HEARTBEAT_SECRET),
        changes_alone=(await alone.state(conn)).on,
        # A hub holds MAX_FACTS in all, but the facts a restore is still holding for streams not
        # yet listed are not counted until they are; the excess would be refused then, and would
        # make a file that its own restore refuses now.
        facts=tuple(held_facts[: fact_store.MAX_FACTS]),
        dependencies=tuple(
            DependencyEntry(names[d.source_id], names[d.on_source_id])
            for d in await dependency_store.every(conn)
            if d.source_id in names and d.on_source_id in names
        ),
    )
    return document, ExportSummary(len(hosts), len(channels), len(rules), left_out)


def export_text(document: Document, *, exported: date, version: str) -> str:
    """The file, read back as a restore would read it, so that a hub never hands out a file its
    own restore refuses, when the disk is gone and nothing can be changed any more."""
    text = write_document(document, exported=exported, version=version)
    try:
        read_document(text)
    except DocumentRefused as refused:
        first = refused.problems[0]
        sentence = UNREADABLE.format(place=first.place, sentence=first.sentence.rstrip("."))
        raise DocumentRefused((Problem(first.place, sentence),)) from None
    return text


async def _hosts(conn: AsyncConnection) -> tuple[tuple[HostEntry, ...], dict[int, str]]:
    rows = await conn.execute(
        select(
            sources.c.id,
            sources.c.kind,
            sources.c.name,
            sources.c.network,
            sources.c.config,
            sources.c.enabled,
            sources.c.restore_enabled,
        )
        .where(sources.c.kind.in_(_HOST_KINDS))
        .order_by(sources.c.id)
    )
    hosts: list[HostEntry] = []
    names: dict[int, str] = {}
    seen: set[str] = set()
    for row in rows:
        name = str(row.name).strip()
        if name in seen:
            raise DocumentRefused((Problem("hosts", SAME_NAME.format(name=name)),))
        seen.add(name)
        names[row.id] = name
        config: dict[str, Any] = row.config if isinstance(row.config, dict) else {}
        kind = _HOST_KINDS[row.kind]
        address: str | None = None
        port: int | None = None
        url: str | None = None
        # Only the fields the file holds: `cert` is never read.
        if kind == "docker_agent":
            held_address, held_port = config.get("address"), config.get("port")
            address = held_address if isinstance(held_address, str) else None
            port = held_port if type(held_port) is int else AGENT_PORT
        elif kind == "home_assistant":
            held_url = config.get("url")
            url = held_url if isinstance(held_url, str) else None
        # A restored source is held off until its secret is typed; the file's own choice is
        # what the owner meant, and what a restore of this export should keep.
        enabled = row.enabled if row.restore_enabled is None else row.restore_enabled
        hosts.append(HostEntry(kind, name, bool(enabled), row.network, address, port, url))
    return tuple(hosts), names


async def _stream_names(conn: AsyncConnection, names: dict[int, str]) -> dict[int, tuple[str, str]]:
    rows = await conn.execute(select(streams.c.id, streams.c.source_id, streams.c.key))
    return {row.id: (names[row.source_id], row.key) for row in rows if row.source_id in names}


async def _rules(
    conn: AsyncConnection, stream_names: dict[int, tuple[str, str]]
) -> tuple[tuple[RuleEntry, ...], int, set[tuple[str, str]]]:
    """The stored rules as the file's, how many fingerprint rules had no issue to take a title
    from, and the streams the rules name."""
    c = ignore_rules.c
    # The issue a fingerprint rule is for: a log issue of its stream whose key is the fingerprint.
    titles = await conn.execute(
        select(issues.c.stream_id, issues.c.key, issues.c.title)
        .join(ignore_rules, (issues.c.stream_id == c.stream_id) & (issues.c.key == c.value))
        .where(issues.c.kind == "log", c.kind == "fingerprint")
        .order_by(issues.c.id)
    )
    title_of: dict[tuple[int, str], str] = {}
    for stream_id, key, title in titles:
        title_of.setdefault((stream_id, key), title)

    rules: list[RuleEntry] = []
    seen: set[tuple[str | None, str | None, str, str]] = set()
    named: set[tuple[str, str]] = set()
    left_out = 0
    for rule in await conn.execute(select(c.kind, c.stream_id, c.value, c.note).order_by(c.id)):
        place = stream_names.get(rule.stream_id) if rule.stream_id is not None else None
        kind, value = rule.kind, rule.value
        if kind == "fingerprint":
            title = title_of.get((rule.stream_id, value))
            if place is None or title is None or not _title_fits(title):
                left_out += 1
                continue
            kind, value = "title", title
        elif kind not in _RULE_KINDS:
            continue
        elif kind == "stream":
            # A stream rule has no text.
            value = ""
        # A rule on a stream names it, and a stream that is not there leaves the rule nothing to
        # name; only a pattern may be for every stream.
        if place is None and (kind != "regex" or rule.stream_id is not None):
            continue
        host, stream = place if place is not None else (None, None)
        if (host, stream, kind, value) in seen:
            continue
        seen.add((host, stream, kind, value))
        if place is not None:
            named.add(place)
        rules.append(RuleEntry(kind, host, stream, value, rule.note))
    return tuple(rules), left_out, named


def _title_fits(title: str) -> bool:
    return 0 < len(title) <= _MAX_TITLE and title.isprintable()


def _entry_of(hours: quiet.QuietHours) -> QuietEntry:
    return QuietEntry(
        quiet.day_names(hours.weekdays), quiet.clock_of(hours.start_minute), hours.minutes
    )


# Who set what the file may carry as the owner's. A pin with no origin is from before origins
# were kept, when only the owner could pin.
_OWNERS_PIN = (None, "owner")
_OWNERS_HOURS = ("owner", "suggestion")


async def _quiet_hours(
    conn: AsyncConnection, names: dict[int, str], stream_names: dict[int, tuple[str, str]]
) -> tuple[dict[str, tuple[QuietEntry, ...]], dict[tuple[str, str], tuple[QuietEntry, ...]]]:
    """Every set of quiet hours by its host or its stream, the owner's and those of a suggestion
    the owner accepted alike: they act the same, and a rebuilt hub should keep them. A restore
    makes them the owner's, which is why hours on trial are left out: Panoptes set those alone
    and has not kept them, and as the owner's they would hold an issue that got worse, with no
    trial left to end them."""
    by_host: dict[str, list[QuietEntry]] = defaultdict(list)
    by_stream: dict[tuple[str, str], list[QuietEntry]] = defaultdict(list)
    for hours in await quiet.listing(conn):
        if hours.origin not in _OWNERS_HOURS:
            continue
        if hours.source_id is not None and hours.source_id in names:
            by_host[names[hours.source_id]].append(_entry_of(hours))
        elif hours.stream_id is not None and hours.stream_id in stream_names:
            by_stream[stream_names[hours.stream_id]].append(_entry_of(hours))
    return (
        {host: tuple(held) for host, held in by_host.items()},
        {place: tuple(held) for place, held in by_stream.items()},
    )


def _pending_hours(held: object) -> tuple[QuietEntry, ...]:
    found: list[QuietEntry] = []
    for item in held if isinstance(held, list) else []:
        if not isinstance(item, dict):
            continue
        weekdays, start, minutes = (
            item.get("weekdays"),
            item.get("start_minute"),
            item.get("minutes"),
        )
        # The ranges `quiet.add` holds, so that a row nothing but a restore wrote cannot make an
        # export that its own restore would refuse.
        if (
            type(weekdays) is int
            and type(start) is int
            and type(minutes) is int
            and 1 <= weekdays <= quiet.ALL_DAYS
            and 0 <= start < quiet.DAY_MINUTES
            and quiet.MIN_MINUTES <= minutes <= quiet.DAY_MINUTES
        ):
            found.append(
                _entry_of(quiet.QuietHours(0, None, None, weekdays, start, minutes, 0, ""))
            )
    return tuple(found)


async def _facts(
    conn: AsyncConnection, names: dict[int, str], stream_names: dict[int, tuple[str, str]]
) -> list[FactEntry]:
    """Every fact by its host and its stream, whatever made it: a fact says the same however it
    came to be, and a rebuilt hub should keep it. A restore makes them the owner's."""
    found: list[FactEntry] = []
    for fact in await fact_store.all_facts(conn):
        if fact.stream_id is not None:
            place = stream_names.get(fact.stream_id)
            if place is not None:
                found.append(FactEntry(place[0], place[1], fact.text))
        elif fact.source_id is not None:
            if fact.source_id in names:
                found.append(FactEntry(names[fact.source_id], None, fact.text))
        else:
            found.append(FactEntry(None, None, fact.text))
    # The hub's, then each host's, then each stream's, as the Tuning page lists them.
    return sorted(found, key=lambda f: (f.host is not None) + (f.stream is not None))


async def _pending(
    conn: AsyncConnection, names: dict[int, str]
) -> tuple[tuple[StreamEntry, ...], tuple[RuleEntry, ...], list[FactEntry]]:
    """The pins, rules, quiet hours and facts a restore holds for streams the source has not
    listed yet, which the next restore of this export must not lose."""
    held_streams: list[StreamEntry] = []
    held_rules: list[RuleEntry] = []
    held_facts: list[FactEntry] = []
    rows = await conn.execute(
        select(
            pending_streams.c.source_id,
            pending_streams.c.key,
            pending_streams.c.pin,
            pending_streams.c.rules,
            pending_streams.c.quiet_hours,
            pending_streams.c.facts,
            pending_streams.c.routines,
        ).order_by(pending_streams.c.source_id, pending_streams.c.key)
    )
    for row in rows:
        host = names.get(row.source_id)
        if host is None:
            continue
        kept = [
            entry
            for item in (row.routines if isinstance(row.routines, list) else [])[:1]
            if (entry := routine_entry(item)) is not None
        ]
        held_streams.append(
            StreamEntry(host, row.key, row.pin, _pending_hours(row.quiet_hours), tuple(kept))
        )
        # The texts `owner_problem` holds, so that a row nothing but a restore wrote cannot make
        # an export that its own restore would refuse.
        held_facts += [
            FactEntry(host, row.key, text)
            for text in (row.facts if isinstance(row.facts, list) else [])
            if isinstance(text, str) and fact_store.owner_problem(text) is None
        ]
        for rule in row.rules if isinstance(row.rules, list) else []:
            if not isinstance(rule, dict) or rule.get("kind") not in _RULE_KINDS:
                continue
            value = "" if rule["kind"] == "stream" else rule.get("value")
            note = rule.get("note")
            if isinstance(value, str):
                held_rules.append(
                    RuleEntry(
                        rule["kind"], host, row.key, value, note if isinstance(note, str) else None
                    )
                )
    return tuple(held_streams), tuple(held_rules), held_facts


async def _streams(
    conn: AsyncConnection,
    stream_names: dict[int, tuple[str, str]],
    named: set[tuple[str, str]],
    hours: dict[tuple[str, str], tuple[QuietEntry, ...]],
    kept: dict[tuple[str, str], tuple[RoutineEntry, ...]],
) -> tuple[StreamEntry, ...]:
    """The streams with a pin and those a rule or quiet hours name, which is all a restore needs
    to say of them; the rest are found again by the sources. Only a pin the owner set is
    written. One from an accepted suggestion is left out, since calibration may offer it again
    once the rebuilt hub has gathered enough evidence; one on trial is left out because a restore
    would make it the owner's own, which binds a hard rule and an issue that got worse."""
    pinned = {
        stream_id: pin
        for stream_id, pin, origin in await conn.execute(
            select(streams.c.id, streams.c.pin, streams.c.pin_origin).where(
                streams.c.pin.is_not(None)
            )
        )
        # Named for what is kept, so that an origin added later is left out until it is
        # decided here whether it is the owner's.
        if origin in _OWNERS_PIN
    }
    found: list[StreamEntry] = []
    for stream_id, (host, key) in stream_names.items():
        pin = pinned.get(stream_id)
        if pin is not None or (host, key) in named:
            found.append(
                StreamEntry(host, key, pin, hours.get((host, key), ()), kept.get((host, key), ()))
            )
    return tuple(found)


def routine_entry(row: object) -> RoutineEntry | None:
    """A routine as the file holds it, from the store's columns of one, or None when they would
    make a file its own restore refuses."""
    if not isinstance(row, dict):
        return None
    try:
        period, weekdays, phase = row["period_minutes"], row["weekdays"], row["phase_minute"]
        tolerance, usual, on_miss, name = (
            row["tolerance_minutes"],
            min(int(row["usual_minutes"]), quiet.DAY_MINUTES),
            row["on_miss"],
            row["name"],
        )
    except KeyError, TypeError, ValueError:
        return None
    if not (
        isinstance(period, int)
        and period in ROUTINE_PERIODS
        and isinstance(weekdays, int)
        and 1 <= weekdays <= quiet.ALL_DAYS
        and isinstance(phase, int)
        and 0 <= phase < min(period, quiet.DAY_MINUTES)
        and isinstance(tolerance, int)
        and 1 <= tolerance <= MAX_TOLERANCE
        and usual >= 1
        and on_miss in ON_MISS
        and isinstance(name, str)
        and routine_name_problem(name) is None
    ):
        return None
    frame, offset = row.get("frame") or "local", row.get("learned_offset_minutes")
    if frame not in ("local", "utc", "either") or (frame == "either") != isinstance(offset, int):
        return None
    return RoutineEntry(
        name,
        period,
        quiet.day_names(weekdays),
        quiet.clock_of(phase),
        tolerance,
        usual,
        on_miss,
        frame,
        offset if frame == "either" else None,
    )


async def _routines(
    conn: AsyncConnection, stream_names: dict[int, tuple[str, str]]
) -> dict[tuple[str, str], tuple[RoutineEntry, ...]]:
    """Each stream's routine, whatever made it: a rebuilt hub should keep watching what the owner
    accepted, from the restore on. Its runs are history and stay behind."""
    found: dict[tuple[str, str], tuple[RoutineEntry, ...]] = {}
    for routine in await routine_store.every(conn):
        place = stream_names.get(routine.stream_id)
        if place is None or routine.fingerprint != WHOLE:
            continue
        entry = routine_entry(
            routine_store.held(
                routine.name, routine.schedule, routine.usual_minutes, routine.on_miss
            )
        )
        if entry is not None:
            found[place] = (entry,)
    return found
