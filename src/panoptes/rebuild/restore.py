"""A configuration file written into a fresh hub, all or nothing, and what it left needing a
secret.

Everything restored that needs a secret is stored off, with whether the file had it on, until the
owner types its secret again through the route its page uses.
"""

import dataclasses
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.sources import DEFAULT_NAME as HA_DEFAULT_NAME
from panoptes.crypto import SecretBox
from panoptes.db.schema import channels, ignore_rules, secrets, settings, sources, streams
from panoptes.learning import alone
from panoptes.model.presets import PRESETS
from panoptes.pipeline.routines import Schedule
from panoptes.rebuild.document import (
    Document,
    DocumentRefused,
    Problem,
    QuietEntry,
    RoutineEntry,
)
from panoptes.store import dependencies as dependency_store
from panoptes.store import facts as fact_store
from panoptes.store import quiet_hours as quiet
from panoptes.store import routines
from panoptes.store.actions import add_rule, set_stream_pin
from panoptes.store.auth import setup_completed
from panoptes.store.heartbeat import SECRET as HEARTBEAT_SECRET
from panoptes.store.model import get_model_settings, key_name, set_model_settings
from panoptes.store.notify import Assignment, add_channel, secret_name, set_notification_settings
from panoptes.store.pipeline import (
    AGENT_KIND,
    HA_KIND,
    LOCAL_KIND,
    PendingQuietHours,
    PendingRule,
    add_pending_stream,
    add_restored_source,
    get_local_source,
    ha_token_name,
    host_config,
    set_source_enabled,
    set_source_network,
)
from panoptes.store.secrets import has_secret
from panoptes.store.settings import (
    InvalidSettings,
    set_pipeline_settings,
    set_setting,
)

DONE_KEY = "import.done_ms"
HEARTBEAT_KEY = "import.heartbeat"

NeedKind = Literal["model_key", "channel", "home_assistant", "heartbeat", "host"]


class NotFresh(Exception):
    """The hub has been set up, or has something in it, so a file is not restored into it."""


@dataclass(frozen=True)
class Need:
    kind: NeedKind
    id: int | None
    name: str
    preset: str | None
    channel_kind: str | None
    # For a channel or Home Assistant, whether giving its secret turns it on, as the file had it.
    turns_on: bool | None
    # Where the secret will be sent, which the file chose: the owner checks it before typing.
    address: str | None = None


@dataclass(frozen=True)
class Destination:
    """An address the file sets, named for the owner to check."""

    what: str
    address: str


@dataclass(frozen=True)
class RestoreSummary:
    hosts: int
    streams: int
    channels: int
    rules: int
    left_out: int
    addresses: tuple[Destination, ...] = ()


def destinations(document: Document) -> tuple[Destination, ...]:
    """Every address the file chooses, which a secret typed after the restore goes to or a link
    in a notification points at, so that a file from someone else cannot choose them unseen."""
    found: list[Destination] = []
    for job, what in (("triage", "Triage model"), ("digest", "Digest model")):
        settings_ = document.model.get(job)
        address = settings_.get("base_url") if isinstance(settings_, dict) else None
        if isinstance(address, str):
            found.append(Destination(what, address))
    link = document.notifications.get("base_url")
    if isinstance(link, str):
        found.append(Destination("Links in notifications", link))
    for host in document.hosts:
        if host.kind == "home_assistant" and host.url is not None:
            found.append(Destination(f"Home Assistant {host.name}", host.url))
        elif host.kind == "docker_agent" and host.address is not None:
            found.append(Destination(f"Docker host {host.name}", host.address))
    return tuple(found)


async def _any(conn: AsyncConnection, query: Select[Any]) -> bool:
    return (await conn.execute(query.limit(1))).first() is not None


async def is_fresh(conn: AsyncConnection) -> bool:
    """Untouched, not only unfinished: a restore after the owner added something by hand, or
    after an earlier restore, would have to merge, which it never does."""
    if await setup_completed(conn):
        return False
    checks = (
        select(sources.c.id).where(sources.c.kind != LOCAL_KIND),
        select(channels.c.id),
        select(ignore_rules.c.id),
        # The key check is kept in `settings`, so any row here is a key, token or address.
        select(secrets.c.name),
        select(settings.c.key).where(settings.c.key == DONE_KEY),
    )
    for query in checks:
        if await _any(conn, query):
            return False
    return True


async def needs(conn: AsyncConnection) -> list[Need]:
    found: list[Need] = []
    model = await get_model_settings(conn)
    for job in (model.triage, model.digest):
        if job.preset is None:
            continue
        preset = PRESETS[job.preset]
        if preset.auth == "none" or any(need.preset == preset.id for need in found):
            continue
        if not await has_secret(conn, key_name(preset.id)):
            address = job.base_url or preset.base_url
            found.append(Need("model_key", None, preset.name, preset.id, None, None, address))

    rows = await conn.execute(
        select(
            channels.c.id, channels.c.name, channels.c.kind, channels.c.restore_enabled
        ).order_by(channels.c.id)
    )
    for row in rows.all():
        if not await has_secret(conn, secret_name(row.id)):
            found.append(
                Need("channel", row.id, row.name, None, row.kind, bool(row.restore_enabled))
            )

    rows = await conn.execute(
        select(sources.c.id, sources.c.name, sources.c.restore_enabled, sources.c.config)
        .where(sources.c.kind == HA_KIND)
        .order_by(sources.c.id)
    )
    for row in rows.all():
        if not await has_secret(conn, ha_token_name(row.id)):
            url = row.config.get("url") if isinstance(row.config, dict) else None
            found.append(
                Need(
                    "home_assistant",
                    row.id,
                    row.name,
                    None,
                    None,
                    bool(row.restore_enabled),
                    url if isinstance(url, str) else None,
                )
            )

    if await _setting(conn, HEARTBEAT_KEY) is True and not await has_secret(conn, HEARTBEAT_SECRET):
        found.append(Need("heartbeat", None, "Heartbeat", None, None, None))

    ids = await conn.execute(
        select(sources.c.id).where(sources.c.kind == AGENT_KIND).order_by(sources.c.id)
    )
    for source_id in list(ids.scalars()):
        host = await host_config(conn, source_id)
        if host is not None and not host.paired:
            found.append(Need("host", host.id, host.name, None, None, None, host.address))
    return found


async def _setting(conn: AsyncConnection, key: str) -> object:
    found = await conn.execute(select(settings.c.value).where(settings.c.key == key))
    return found.scalar()


@dataclass(frozen=True)
class _Plan:
    """What a file writes into this hub: the streams by (host, key) with their pin and rules, and
    what is left out because its host is the local Docker this hub does not have."""

    streams: dict[tuple[str, str], tuple[str | None, list[PendingRule], tuple[QuietEntry, ...]]]
    global_rules: list[PendingRule]
    host_hours: dict[str, tuple[QuietEntry, ...]]
    # The texts of the facts, by what they are about.
    hub_facts: list[str]
    host_facts: dict[str, list[str]]
    stream_facts: dict[tuple[str, str], list[str]]
    hosts: int
    left_out: int
    stream_routines: dict[tuple[str, str], tuple[RoutineEntry, ...]] = dataclasses.field(
        default_factory=dict
    )

    def summary(self, channels: int) -> RestoreSummary:
        rules = len(self.global_rules) + sum(len(held[1]) for held in self.streams.values())
        return RestoreSummary(self.hosts, len(self.streams), channels, rules, self.left_out)


def _plan(document: Document, has_local: bool) -> _Plan:
    local = {host.name for host in document.hosts if host.kind == LOCAL_KIND}
    skipped = set() if has_local else local
    pins: dict[tuple[str, str], str | None] = {}
    hours: dict[tuple[str, str], tuple[QuietEntry, ...]] = {}
    kept: dict[tuple[str, str], tuple[RoutineEntry, ...]] = {}
    held: dict[tuple[str, str], list[PendingRule]] = defaultdict(list)
    global_rules: list[PendingRule] = []
    left_out = 0
    for stream in document.streams:
        if stream.host in skipped:
            left_out += 1
            continue
        pins[(stream.host, stream.key)] = stream.pin
        hours[(stream.host, stream.key)] = stream.quiet_hours
        kept[(stream.host, stream.key)] = stream.routines
    for rule in document.rules:
        pending = PendingRule(rule.kind, rule.value, rule.note)
        if rule.host is None or rule.stream is None:
            global_rules.append(pending)
            continue
        if rule.host in skipped:
            left_out += 1
            continue
        held[(rule.host, rule.stream)].append(pending)
    hub_facts: list[str] = []
    host_facts: dict[str, list[str]] = defaultdict(list)
    stream_facts: dict[tuple[str, str], list[str]] = defaultdict(list)
    for fact in document.facts:
        if fact.host is None:
            hub_facts.append(fact.text)
        elif fact.host in skipped:
            left_out += 1
        elif fact.stream is None:
            host_facts[fact.host].append(fact.text)
        else:
            stream_facts[(fact.host, fact.stream)].append(fact.text)
    places = {
        place: (pins.get(place), held.get(place, []), hours.get(place, ()))
        for place in dict.fromkeys([*pins, *held, *stream_facts])
    }
    host_hours: dict[str, tuple[QuietEntry, ...]] = {}
    for host in document.hosts:
        if host.name in skipped:
            left_out += len(host.quiet_hours)
        elif host.quiet_hours:
            host_hours[host.name] = host.quiet_hours
    hosts = sum(1 for host in document.hosts if host.name not in skipped)
    return _Plan(
        places,
        global_rules,
        host_hours,
        hub_facts,
        host_facts,
        stream_facts,
        hosts,
        left_out,
        {place: found for place, found in kept.items() if found},
    )


async def planned(conn: AsyncConnection, document: Document) -> RestoreSummary:
    """What `restore` would write into this hub, read without writing anything."""
    has_local = await get_local_source(conn) is not None
    summary = _plan(document, has_local).summary(len(document.channels))
    return dataclasses.replace(summary, addresses=destinations(document))


async def restore(
    conn: AsyncConnection, box: SecretBox, document: Document, now_ms: int
) -> RestoreSummary:
    summary, _ = await restore_sources(conn, box, document, now_ms)
    return summary


async def restore_sources(
    conn: AsyncConnection, box: SecretBox, document: Document, now_ms: int
) -> tuple[RestoreSummary, list[int]]:
    """Write the file inside the caller's transaction, which must have run nothing yet; with the
    ids of the sources written, for the hub to open again. Raises `NotFresh`, or `DocumentRefused`
    when a check only the database can make refuses something, and either leaves the caller to
    roll back."""
    # The writer lock from the first statement, so that the freshness check still holds when the
    # file is written, and a pass cannot list a stream between its pending row being looked for
    # and written.
    await conn.exec_driver_sql("BEGIN IMMEDIATE")
    if not await is_fresh(conn):
        raise NotFresh

    await _settings(conn, box, document)

    local = await get_local_source(conn)
    plan = _plan(document, local is not None)
    ids: dict[str, int] = {}
    for host in document.hosts:
        if host.kind == LOCAL_KIND:
            if local is None:
                continue
            # Matched by kind, never by name, and its first read is left as the hub had it.
            await set_source_enabled(conn, local.id, host.enabled, now_ms)
            await set_source_network(conn, local.id, host.network)
            ids[host.name] = local.id
        elif host.kind == AGENT_KIND:
            source_id = await add_restored_source(
                conn,
                box,
                kind=AGENT_KIND,
                name=host.name,
                network=host.network,
                config={"port": host.port},
                restore_enabled=host.enabled,
                now_ms=now_ms,
            )
            if host.address is not None:
                # Kept so that the owner pairs it where it was; no certificate, so still waiting.
                await conn.execute(
                    update(sources)
                    .where(sources.c.id == source_id)
                    .values(config={"address": host.address, "port": host.port, "cert": None})
                )
            ids[host.name] = source_id
        else:
            ids[host.name] = await add_restored_source(
                conn,
                box,
                kind=HA_KIND,
                name=host.name,
                network=host.network,
                config={"url": host.url},
                restore_enabled=host.enabled,
                now_ms=now_ms,
            )

    for host_name, host_hours in plan.host_hours.items():
        for entry in host_hours:
            await _add_quiet_hours(conn, entry, now_ms, source_id=ids[host_name])

    await _add_facts(conn, plan.hub_facts, now_ms)
    for needed in document.dependencies:
        # A host the file names but this hub does not have, the local Docker it lacks, is left out.
        if needed.host in ids and needed.on in ids:
            await dependency_store.add(conn, ids[needed.host], ids[needed.on], now_ms)
    for host_name, texts in plan.host_facts.items():
        await _add_facts(conn, texts, now_ms, source_id=ids[host_name])

    for (host_name, key), (pin, rules, stream_hours) in plan.streams.items():
        source_id = ids[host_name]
        stream_id = (
            await conn.execute(
                select(streams.c.id).where(streams.c.source_id == source_id, streams.c.key == key)
            )
        ).scalar()
        if stream_id is None:
            await add_pending_stream(
                conn,
                source_id,
                key,
                pin,
                rules,
                [
                    PendingQuietHours(
                        quiet.weekdays_of(h.days), quiet.start_minute_of(h.start), h.minutes
                    )
                    for h in stream_hours
                ],
                plan.stream_facts.get((host_name, key), []),
                [_held(r) for r in plan.stream_routines.get((host_name, key), ())],
            )
            continue
        # Listed by a pass before the restore: the pin and rules land on it at once, the rules
        # resolving what they ignore as the rules page does.
        if pin is not None:
            await set_stream_pin(conn, stream_id, pin, now_ms)
        for rule in rules:
            await add_rule(
                conn,
                kind=rule.kind,
                stream_id=stream_id,
                value=rule.value,
                note=rule.note,
                now_ms=now_ms,
            )
        for entry in stream_hours:
            await _add_quiet_hours(conn, entry, now_ms, stream_id=stream_id)
        await _add_facts(
            conn, plan.stream_facts.get((host_name, key), []), now_ms, stream_id=stream_id
        )
        for routine in plan.stream_routines.get((host_name, key), ()):
            await routines.create_held(conn, _held(routine), source_id, stream_id, now_ms)
    for rule in plan.global_rules:
        await add_rule(
            conn, kind=rule.kind, stream_id=None, value=rule.value, note=rule.note, now_ms=now_ms
        )

    for index, channel in enumerate(document.channels):
        try:
            await add_channel(
                conn,
                box,
                name=channel.name,
                kind=channel.kind,
                assignment=Assignment(channel.alerts, channel.digest, channel.notices),
                url=None,
                now_ms=now_ms,
                restore_enabled=channel.enabled,
            )
        except InvalidSettings as refused:
            raise _refused(f"channels[{index}]", refused) from None

    await set_setting(conn, DONE_KEY, now_ms)
    if document.heartbeat:
        await set_setting(conn, HEARTBEAT_KEY, True)
    if not document.changes_alone:
        # Only the owner's "off" is carried over. When the rebuilt hub's first night comes it
        # still only says what it would begin, should the owner turn this on again.
        await alone.set_on(conn, False)
    return plan.summary(len(document.channels)), sorted(set(ids.values()))


def _held(entry: RoutineEntry) -> dict[str, object]:
    return routines.held(
        entry.name,
        Schedule(
            entry.every_minutes,
            quiet.weekdays_of(entry.days),
            quiet.start_minute_of(entry.at),
            entry.tolerance_minutes,
            entry.clock,
            entry.offset_minutes,
        ),
        entry.usual_minutes,
        entry.on_miss,
    )


async def _add_quiet_hours(
    conn: AsyncConnection,
    entry: QuietEntry,
    now_ms: int,
    *,
    source_id: int | None = None,
    stream_id: int | None = None,
) -> None:
    # The owner's, whatever made them on the hub the file came from.
    await quiet.add(
        conn,
        source_id=source_id,
        stream_id=stream_id,
        weekdays=quiet.weekdays_of(entry.days),
        start_minute=quiet.start_minute_of(entry.start),
        minutes=entry.minutes,
        now_ms=now_ms,
        origin="owner",
    )


async def _add_facts(
    conn: AsyncConnection,
    texts: list[str],
    now_ms: int,
    *,
    source_id: int | None = None,
    stream_id: int | None = None,
) -> None:
    for text in texts:
        # The owner's, whatever made them on the hub the file came from.
        await fact_store.add(
            conn, text=text, source_id=source_id, stream_id=stream_id, now_ms=now_ms, origin="owner"
        )


async def _settings(conn: AsyncConnection, box: SecretBox, document: Document) -> None:
    sections = (
        ("settings.pipeline", lambda: set_pipeline_settings(conn, document.pipeline)),
        ("settings.model", lambda: set_model_settings(conn, document.model, box=box)),
        (
            "settings.notifications",
            lambda: set_notification_settings(conn, document.notifications),
        ),
    )
    for place, write in sections:
        try:
            await write()
        except InvalidSettings as refused:
            raise _refused(place, refused) from None


def _refused(place: str, refused: InvalidSettings) -> DocumentRefused:
    return DocumentRefused(
        tuple(Problem(f"{place}.{field}", sentence) for field, sentence in refused.fields.items())
    )


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def summary_text(summary: RestoreSummary) -> str:
    line = (
        f"Restored {_count(summary.hosts, 'host', 'hosts')}, "
        f"{_count(summary.streams, 'stream', 'streams')}, "
        f"{_count(summary.channels, 'channel', 'channels')} and "
        f"{_count(summary.rules, 'rule', 'rules')}"
    )
    if summary.left_out:
        verb = "was" if summary.left_out == 1 else "were"
        line += f"; {summary.left_out} {verb} left out, since this hub watches no local Docker host"
    return line + "."


def _need_words(need: Need) -> str:
    if need.kind == "model_key":
        return f"the {need.name} key"
    if need.kind == "channel":
        return f"channel {need.name}"
    if need.kind == "home_assistant":
        return "Home Assistant" if need.name == HA_DEFAULT_NAME else f"Home Assistant {need.name}"
    return "the heartbeat"


def needs_text(found: list[Need]) -> str | None:
    """The needs as one line, or None when nothing is left to do."""
    parts = []
    # The names of what is still to be typed in, never a secret's value.
    waiting = [_need_words(need) for need in found if need.kind != "host"]
    if waiting:
        parts.append(f"Still needs a secret: {'; '.join(waiting)}.")
    waiting = [need.name for need in found if need.kind == "host"]
    if waiting:
        parts.append(f"Waiting for pairing: {', '.join(waiting)}.")
    return " ".join(parts) or None
