"""A hub's worth of made-up hosts, issues and history, for the documentation's screenshots. It
tells the story of the reference pages the redesign of 4 December 2026 was drawn from, since
removed: five hosts on two networks on a Thursday evening at 22:47, when the disk on `db-1`
needs the owner. Around the story stands what the owner has tuned in the hub's seven weeks:
facts, ignore rules, pins, quiet hours, routines, and the suggestions last night's step left.
The same evening can be told two other ways: with `build-1` out of reach as well, and as a
quiet day, on which the backup ran as usual and nothing needs the owner. Every name, address
and line is synthetic. `now_ms` is that moment, and every time is counted back from it."""

import dataclasses
import functools
import hashlib
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.auth import passwords
from panoptes.auth.codes import code_hash, new_recovery_codes
from panoptes.auth.grants import Scope
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.db.migrate import head_revision
from panoptes.digest.schedule import date_text
from panoptes.doctor import Check, DoctorSnapshot
from panoptes.learning import calibration, decisions, rhythms, upgrades
from panoptes.learning.calibration import CALIBRATION
from panoptes.learning.forgetting import FORGETTING
from panoptes.learning.ignorable import IGNORABLE
from panoptes.learning.producers import Producer
from panoptes.learning.rhythms import RHYTHMS
from panoptes.learning.routines import ROUTINES
from panoptes.mcp import proposals
from panoptes.model.presets import PRESETS
from panoptes.notify.alerts import AlertIssue, alert_message
from panoptes.notify.message import Message
from panoptes.pipeline.fingerprint import fingerprint, template, title_of
from panoptes.pipeline.lifecycle import baseline
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.runner import TOO_SLOW
from panoptes.pipeline.stories import BEGINS_AGAIN_MS, TOGETHER_MS
from panoptes.pipeline.types import Level
from panoptes.sources.docker import AGENT_UNREACHABLE
from panoptes.store import actions
from panoptes.store import facts as facts_store
from panoptes.store import quiet_hours as hours_store
from panoptes.store import suggestions as suggestions_store
from panoptes.store import watches as watches_store
from panoptes.store.auth import create_account, mark_setup_completed, replace_recovery_codes
from panoptes.store.digests import insert_digest
from panoptes.store.grants import create_token_grant
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.notify import (
    Assignment,
    add_channel,
    channels_for,
    create_notification,
    set_notification_settings,
)
from panoptes.store.pipeline import ha_token_name
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_pipeline_settings, set_setting
from panoptes.store.stories import judge_began
from panoptes.store.suggestions import Proposed, offer
from panoptes.store.views import MUTED_FOREVER, source_label
from panoptes.triage.templates import hard_rule_summary
from seed import DAY, MIN, H, Seed

USERNAME = "owner"
PASSWORD = "a synthetic passphrase for the screenshots"  # noqa: S105  (made up)
# The account's authenticator secret, built so that no committed line looks like a secret.
TOTP_SECRET = "".join("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"[(n * 7) % 32] for n in range(32))

_MODEL = PRESETS["anthropic"].triage_model
# How long a pass takes, so that the last one ended at 22:47 and the next is 4:12 away.
_PASS_MS = 48_000
_INTERVAL_MS = 5 * MIN
_SINCE_MIDNIGHT = 22 * H + 47 * MIN
_DAYS_BACK = {"Thu": 0, "Wed": 1, "Tue": 2, "Mon": 3, "Sun": 4, "Sat": 5, "Fri": 6}


# How the evening is told: as the story has it, with the disk needing the owner; the same with
# `build-1` out of reach since 22:26; with the backup run as usual and nothing needing them; or
# that quiet day with the model stopped at the month's cap, so that the quiet is not to be trusted.
Day = Literal["bad", "unreachable", "quiet", "capped"]


@dataclass
class Scene:
    """The ids the screenshots and the tests go to: hosts by name, streams as `host/stream`,
    the named issues, the maintenance windows and the routines by name, the ignore rules by
    their notes and the open suggestions that are not facts by their kinds; and how the day is
    told, with the host that is out of reach on it."""

    day: Day = "bad"
    sources: dict[str, int] = field(default_factory=dict)
    streams: dict[str, int] = field(default_factory=dict)
    issues: dict[str, int] = field(default_factory=dict)
    windows: dict[str, int] = field(default_factory=dict)
    routines: dict[str, int] = field(default_factory=dict)
    rules: dict[str, int] = field(default_factory=dict)
    suggestions: dict[str, int] = field(default_factory=dict)
    out_of_reach: str | None = None


def _at(now_ms: int, moment: str) -> int:
    """A moment as the reference pages write it: `19:10` today, `Tue 02:10` on a day of the week
    before, `9d 00:00` so many days back, or `now`. Seconds are optional."""
    if moment == "now":
        return now_ms
    *day, clock = moment.split()
    back = 0
    if day:
        back = _DAYS_BACK[day[0]] if day[0] in _DAYS_BACK else int(day[0].removesuffix("d"))
    hours, minutes, *seconds = (int(part) for part in clock.split(":"))
    midnight = now_ms - _SINCE_MIDNIGHT - back * DAY
    return midnight + hours * H + minutes * MIN + (seconds[0] if seconds else 0) * 1000


def _hour(ms: int) -> int:
    return ms - ms % H


def _days_back(now_ms: int, ms: int) -> int:
    """How many midnights lie between a moment and now."""
    return max(0, -((now_ms - _SINCE_MIDNIGHT - ms) // -DAY))


def _noise(key: str) -> float:
    """From 0 to 1, the same for the same key: the scene is never random."""
    return int(hashlib.sha256(key.encode()).hexdigest()[:4], 16) / 0xFFFF


def _apportion(total: int, weights: list[float]) -> list[int]:
    """`total` shared out by weight, in whole numbers that add up to it."""
    whole = sum(weights)
    if whole <= 0:
        return [0] * len(weights)
    shares = [total * weight / whole for weight in weights]
    counts = [int(share) for share in shares]
    largest_first = sorted(range(len(shares)), key=lambda i: (counts[i] - shares[i], i))
    for i in largest_first[: total - sum(counts)]:
        counts[i] += 1
    return counts


def _spread(weights: list[float], n: int) -> int:
    """The index the `n`th of many takes, so that they fall by weight and evenly."""
    edges = list(accumulate(weights))
    point = (n * 0.618_033_988_75) % 1 * edges[-1]
    return next(i for i, edge in enumerate(edges) if point < edge)


async def build_scene(
    engine: AsyncEngine, box: SecretBox, now_ms: int, *, day: Day = "bad"
) -> Scene:
    seed = Seed(engine, now_ms)
    scene = Scene(day=day, out_of_reach=_DOWN.host if day == "unreachable" else None)
    await _account(engine, box, now_ms)
    phone = await _settings(engine, box, now_ms)
    if day == "capped":
        async with engine.begin() as conn:
            await set_model_settings(conn, {"monthly_cap_usd": "0.01"}, box=box)
    await _hosts(seed, scene)
    await _home_assistant_token(engine, box, scene, now_ms)
    await _routines(seed, scene)
    await _issues(seed, scene, phone)
    await _fillers(seed, scene)
    await _postgres(seed, scene)
    await _maintenance(seed, scene)
    await _history(seed, scene)
    await _digests(seed, scene)
    await _suggestions(seed, scene)
    await _tuning(seed, scene, phone)
    await _stories(seed, scene)
    return scene


async def _account(engine: AsyncEngine, box: SecretBox, now_ms: int) -> None:
    created = _at(now_ms, "50d 09:30")
    password_hash = await passwords.hash_password(PASSWORD)
    async with engine.begin() as conn:
        await create_account(
            conn,
            box,
            username=USERNAME,
            password_hash=password_hash,
            totp_secret=TOTP_SECRET,
            totp_step=now_ms // 30_000 - 10,
            now_ms=created,
        )
        codes = new_recovery_codes()
        await replace_recovery_codes(conn, [code_hash(code) for code in codes], now_ms)
        await mark_setup_completed(conn, created)
        # The owner last looked on Wednesday at 22:14, so that Today has a day of changes to
        # list since then.
        await conn.execute(
            sa.update(schema.account).values(issues_looked_ms=_at(now_ms, "Wed 22:14"))
        )
        # A passkey made at this hostname, so that sign-in leads with it. It is never used.
        await conn.execute(
            sa.insert(schema.passkeys).values(
                name="Laptop",
                credential_id=hashlib.sha256(b"screenshot passkey").digest(),
                public_key=hashlib.sha256(b"screenshot public key").digest(),
                sign_count=0,
                transports=["internal"],
                rp_id="localhost",
                created_ms=created + DAY,
                last_used_ms=now_ms - 2 * H,
            )
        )


async def _settings(engine: AsyncEngine, box: SecretBox, now_ms: int) -> int:
    """The settings, and the id of the channel that takes alerts."""
    created = _at(now_ms, "50d 09:30")
    async with engine.begin() as conn:
        # A cap the month is far under, so that Today and Spending have one to measure against.
        await set_model_settings(
            conn, {"triage": {"preset": "anthropic"}, "monthly_cap_usd": "10.00"}, box=box
        )
        await put_secret(conn, box, key_name("anthropic"), "made-up-key-for-screenshots", created)
        # The nights have kept a month of history since the hub's first, which the producers
        # that look back a month wait for before they suggest anything.
        for mark in (calibration.SINCE, rhythms.SINCE):
            await set_setting(conn, mark, created)
        # The story has issues at Info, and some that stopped days ago and are still listed,
        # which a hub with the settings it starts with would not hold.
        await set_pipeline_settings(
            conn,
            {
                "min_level": int(Level.INFO),
                "triage_min_level": int(Level.INFO),
                "resolve_after_hours": 240,
            },
        )
        # The zone the screenshots' browser is in, so that the digest is at 08:00 on any machine.
        await set_notification_settings(conn, {"digest_timezone": "Europe/London"})
        phone = await add_channel(
            conn,
            box,
            name="Phone",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=False, notices=True),
            url="ntfys://ntfy.example.test/panoptes",
            now_ms=created,
        )
        await add_channel(
            conn,
            box,
            name="Morning email",
            kind="apprise",
            assignment=Assignment(alerts=False, digest=True, notices=True),
            url="json://hooks.example.test/digest",
            now_ms=created,
        )
    return int(phone.id)


# --- hosts and streams -------------------------------------------------------------------------


@dataclass(frozen=True)
class _Host:
    name: str
    kind: str
    network: str
    created: str
    config: dict[str, Any] = field(default_factory=dict)
    facts: dict[str, str] | None = None


_AGENT = {"port": 7267, "cert": "made-up"}
_HOSTS = (
    _Host(
        "db-1",
        "docker_agent",
        "Office",
        "50d 10:00",
        _AGENT | {"address": "192.0.2.11"},
        {"docker": "27.3", "kernel": "6.12.8"},
    ),
    _Host(
        "web-1",
        "docker_agent",
        "Office",
        "50d 10:20",
        _AGENT | {"address": "192.0.2.12"},
        {"docker": "27.3", "kernel": "6.12.8"},
    ),
    _Host(
        "Home Assistant", "home_assistant", "Office", "31d 18:00", {"url": "http://192.0.2.20:8123"}
    ),
    _Host(
        "build-1",
        "docker_agent",
        "Warehouse",
        "44d 11:00",
        _AGENT | {"address": "192.0.2.31"},
        {"docker": "26.1", "kernel": "6.12.8"},
    ),
    _Host(
        "files-1",
        "docker_local",
        "Warehouse",
        "50d 09:40",
        facts={"docker": "27.3", "kernel": "6.12.8"},
    ),
)


@dataclass(frozen=True)
class _Stream:
    name: str
    # The image, or for Home Assistant the label of what the stream is.
    image: str
    # Lines an hour while it logs.
    rate: int
    # Its last line.
    last: str = "22:47"
    # Its volume on each day from Friday to today, as the hosts page shades its week.
    week: tuple[int, ...] = (1,) * 7
    # When it appeared, for one that is newer than its host.
    first: str | None = None
    # For one that logs only while a daily job runs: when that starts, and the minutes it takes.
    job: tuple[str, int] | None = None
    gone: bool = False
    # Home Assistant's log target and the version it runs.
    target: str | None = None
    version: str = ""

    @property
    def key(self) -> str:
        return f"name:{self.name}" if self.target is None else f"ha:{self.target}"


_STREAMS: dict[str, tuple[_Stream, ...]] = {
    "db-1": (
        _Stream("postgres", "postgres:17.7", 1480, "22:46", week=(5, 6, 5, 6, 7, 7, 9)),
        _Stream("backup", "backup:2.4", 310, "22:38:04", job=("19:10", 40)),
        _Stream("replica", "postgres:17.7", 520, "22:45", week=(4, 4, 4, 4, 4, 4, 5)),
        _Stream("wal-archiver", "wal-archiver:3.0", 60, "Fri 21:02"),
        _Stream("exporter", "postgres-exporter:0.15", 40, first="Mon 11:20"),
        _Stream("pgadmin", "pgadmin:8.12", 12, "Tue 16:40", gone=True),
        _Stream("pgbouncer", "pgbouncer:1.23", 96),
        # Eight lines in the minute it runs.
        _Stream("vacuum", "postgres:17.7", 480, "03:31", job=("03:30", 1)),
    ),
    "web-1": (
        _Stream("app", "app:4.12.1", 520, "22:45:10", week=(5, 5, 5, 6, 5, 5, 5)),
        _Stream("worker", "app:4.12.1", 140, "22:44"),
        _Stream("mailer", "mailer:1.3", 22, "22:40", first="Wed 09:00"),
        _Stream("caddy", "caddy:2.9", 180, week=(3, 3, 3, 3, 3, 3, 4)),
        _Stream("scheduler", "app:4.12.1", 12, "22:45"),
        _Stream("redis", "redis:7.4", 30, "22:31"),
    ),
    "Home Assistant": (
        _Stream(
            "core",
            "Home Assistant Core",
            150,
            "22:46",
            week=(4, 4, 4, 4, 4, 4, 6),
            target="core",
            version="2026.12.0",
        ),
        _Stream(
            "bluetooth proxy",
            "Bluetooth proxy",
            12,
            "22:41:55",
            target="addons/bluetooth_proxy",
            version="1.4.2",
        ),
        _Stream(
            "supervisor",
            "Supervisor",
            40,
            "22:30",
            week=(2, 2, 2, 2, 2, 2, 3),
            target="supervisor",
            version="2026.11.2",
        ),
        _Stream("zigbee", "Zigbee", 64, target="addons/zigbee", version="2.1.0"),
        _Stream("recorder", "Recorder", 18, "22:00", target="addons/recorder", version="1.2.0"),
    ),
    "build-1": (
        _Stream("runner-2", "runner:2.321", 14, "22:20", week=(1, 1, 1, 1, 1, 1, 2)),
        _Stream("runner-1", "runner:2.321", 16, "22:02", week=(1, 1, 1, 1, 3, 3, 1)),
        _Stream("registry", "registry:2.8", 9, "21:47"),
        _Stream("cache", "cache:1.9", 6, "20:10", week=(1, 1, 1, 1, 2, 2, 1)),
    ),
    "files-1": (
        _Stream("nextcloud", "nextcloud:30", 120, "22:46", week=(3, 4, 3, 3, 3, 3, 3)),
        _Stream("postgres", "postgres:17.7", 48, "22:40"),
        _Stream("redis", "redis:7.4", 20, "22:16"),
        _Stream("preview", "preview:6", 14, "21:58"),
        # A one-off job that went three weeks ago, which only its own address still shows. It is
        # the last stream, so that it takes no other's number.
        _Stream("importer", "importer:0.9", 8, "21d 02:14", gone=True),
    ),
}
_PLACES = {f"{host}/{s.name}": s for host, streams in _STREAMS.items() for s in streams}
_KINDS = {host.name: host.kind for host in _HOSTS}

# What changed in what is watched: the stream, when, the kind of change and what it says.
_CHANGES: tuple[tuple[str, str, str, dict[str, str]], ...] = (
    ("db-1/postgres", "Sun 03:02", "image_changed", {"previous_image": "postgres:17.6"}),
    ("db-1/exporter", "Mon 11:20", "created", {}),
    ("web-1/app", "Mon 14:38", "created", {}),
    ("web-1/mailer", "Wed 09:00", "created", {}),
    ("build-1/runner-2", "02:14", "created", {}),
    ("Home Assistant/core", "12:12", "updated", {"from": "2026.11.0", "to": "2026.12.0"}),
)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class _Down:
    host: str
    # The end of the last pass that read it, the pass that first could not, and the pass ten
    # minutes on, which raised its observation and alerted.
    last_ok: str
    since: str
    raised: str


# On the day it is told so, build-1 has not answered since the pass of 22:26, for the second
# time this week.
_DOWN = _Down("build-1", "22:22:00", "22:26:12", "22:36:12")


async def _hosts(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    added: dict[str, int] = {}
    for source in _HOSTS:
        added[source.name] = _at(now, source.created)
        reach: dict[str, Any] = {"last_ok_ms": now}
        if source.name == scene.out_of_reach:
            reach = {
                "last_ok_ms": _at(now, _DOWN.last_ok),
                "unreachable_since_ms": _at(now, _DOWN.since),
                "last_error": AGENT_UNREACHABLE,
            }
        scene.sources[source.name] = await seed.source(
            source.name,
            kind=source.kind,
            network=source.network,
            config=source.config,
            facts=source.facts,
            created_ms=added[source.name],
            first_read_ms=added[source.name],
            first_look_ms=added[source.name],
            **reach,
        )
    changed = {place: _at(now, moment) for place, moment, _, _ in _CHANGES}
    for place, spec in _told(scene.day).places.items():
        host = place.split("/")[0]
        # A stream as old as its host was found on the hub's first pass over it.
        first = added[host] + 10 * MIN if spec.first is None else _at(now, spec.first)
        last = _at(now, spec.last)
        # A host out of reach lists nothing: its streams are as its last read left them.
        listed = _at(now, _DOWN.last_ok) if host == scene.out_of_reach else now
        values: dict[str, Any] = {
            "key": spec.key,
            "image": spec.image,
            # A container was made at its newest change, and one never changed some weeks before
            # the hub first saw it.
            "created_ms": changed.get(place, first - 20 * DAY),
            "first_seen_ms": first,
            "last_listed_ms": last if spec.gone else listed,
            "last_event_ms": last,
            "gone": spec.gone,
            "status": "exited" if spec.gone else "running",
        }
        if spec.target is None:
            values |= {
                "container_id": _digest(f"{place} container"),
                "image_id": "sha256:" + _digest(spec.image),
                "started_ms": changed.get(place, first - 20 * DAY),
            }
        else:
            values |= {
                "container_id": spec.target,
                "image_id": spec.version,
                "log_driver": "journal",
                "created_ms": 0,
            }
        scene.streams[place] = await seed.stream(scene.sources[host], spec.name, **values)
    for place, moment, kind, said in _CHANGES:
        spec = _PLACES[place]
        detail = said
        if kind != "updated":
            detail = {"container_id": _digest(f"{place} container"), "image": spec.image}
        if kind == "image_changed":
            detail |= {
                "previous_image_id": "sha256:" + _digest(said["previous_image"]),
                "image_id": "sha256:" + _digest(spec.image),
            }
        await seed.insert(
            schema.stream_changes,
            stream_id=scene.streams[place],
            at_ms=_at(now, moment),
            kind=kind,
            detail=detail,
        )


async def _home_assistant_token(
    engine: AsyncEngine, box: SecretBox, scene: Scene, now_ms: int
) -> None:
    """Home Assistant is read with a token, as a real one is; it is sealed and never shown."""
    async with engine.begin() as conn:
        await put_secret(
            conn,
            box,
            ha_token_name(scene.sources["Home Assistant"]),
            "made-up-token-for-screenshots",
            now_ms,
        )


# --- the named issues --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Issue:
    name: str
    place: str
    # What the reference pages call it. For a log pattern that is the model's topic, and the
    # title is the pattern of its first line, as the hub would make it; an observation is titled
    # by it.
    called: str
    # None for an observation.
    level: int | None
    # When it was happening, each stretch from a moment to a moment.
    spans: tuple[tuple[str, str], ...]
    count: int
    summary: str
    cause: str = ""
    next_step: str = ""
    lines: tuple[tuple[str, str], ...] = ()
    severity: str = "digest"
    action: str = "none"
    action_reason: str = ""
    alerted: str | None = None
    resolved: str | None = None
    # What the owner said when they resolved it.
    reason: str | None = None
    # What the owner says fixed it, with the resolve above or, for one that came back with its
    # last span, with one at the moment given.
    fix: str | None = None
    fixed: str | None = None
    # For a routine's run that overran, the routine, whose observation it is.
    routine: str | None = None


_ISSUES = (
    _Issue(
        "disk",
        "db-1/postgres",
        "Disk nearly full",
        # Postgres's own warning, as a pass would make an issue of it.
        Level.WARNING,
        (("19:10", "now"),),
        44,
        "The data volume on db-1 is at 94 % and has grown by about 1 % an hour since 19:10, when "
        "tonight's backup began writing a second copy.",
        "At this rate it is full at about 04:00, and Postgres will stop accepting writes.",
        "Free space on the volume, or stop the backup's second copy, before about 04:00.",
        lines=(
            ("22:38:04", "WARNING: disk usage on /var/lib/postgresql at 94%"),
            ("21:38:02", "WARNING: disk usage on /var/lib/postgresql at 93%"),
        ),
        severity="alert",
        action="fix",
        action_reason="It will not stop by itself while the backup is still writing.",
        alerted="22:40",
    ),
    _Issue(
        "backup",
        "db-1/backup",
        # The routine's overrun, which the hub titles by its stream's name.
        "Backup running far longer than usual",
        None,
        (("19:10", "now"),),
        412,
        "Tonight's backup has run for 3 hours 37 minutes; it usually takes 40.",
        "It is writing a second full copy beside the first, which is what is filling the disk.",
        lines=(
            ("22:38:04", "writing base backup 2 of 2 to /var/lib/postgresql/backup"),
            ("19:10:11", "previous backup kept: retention is set to 2"),
        ),
        routine="Backup",
    ),
    _Issue(
        "lag",
        "db-1/replica",
        "Replication lag over 30 seconds",
        Level.WARNING,
        (("13:20", "13:50"), ("20:05", "20:40")),
        38,
        "The replica fell more than 30 seconds behind twice today, and the second time it caught "
        "up by itself.",
        "The second time overlaps the long backup.",
        lines=(
            ("20:05:41", "replication lag 34 s exceeds threshold 30 s"),
            ("20:40:02", "replication lag back under threshold"),
        ),
        fix="Restarted the replica.",
        fixed="13:50",
    ),
    _Issue(
        "billing",
        "web-1/app",
        "Upstream timeouts to the billing API",
        Level.WARNING,
        (("9d 00:00", "now"),),
        # Four an hour, which is every 15 minutes, where the reference counts 2,496.
        955,
        "The app times out reaching the billing API about every 15 minutes.",
        "It has done so at the same rate for nine days and is no worse today.",
        lines=(
            ("22:45:10", "upstream timed out (110) while connecting to billing.example.org"),
            ("22:30:09", "upstream timed out (110) while connecting to billing.example.org"),
        ),
        action="mute_week",
        action_reason="It is steady, and nothing has failed because of it.",
    ),
    _Issue(
        "bt",
        "Home Assistant/bluetooth proxy",
        "Bluetooth proxy transaction failures",
        Level.WARNING,
        (("30d 00:00", "now"),),
        3104,
        "A Bluetooth proxy keeps failing its transactions, about a hundred times a day, with no "
        "change in weeks.",
        lines=(("22:41:55", "transaction failed: device did not respond in 10 s"),),
        action="ignore_pattern",
        action_reason="It is a candidate for an ignore rule.",
    ),
    _Issue(
        "slow",
        "db-1/postgres",
        "Queries slower than 2 seconds",
        Level.WARNING,
        # An hour longer each day it came back, as Where it hurts counts whole hours.
        (
            ("Sat 14:00", "Sat 14:30"),
            ("Mon 10:00", "Mon 11:50"),
            ("Tue 15:00", "Tue 17:20"),
            ("Wed 09:30", "Wed 12:40"),
            ("14:00", "17:10"),
        ),
        186,
        "Slow queries have appeared on five of the last seven days, and for longer each time: "
        "half an hour on Saturday, three hours today.",
        "Nothing has failed yet.",
        lines=(("16:58:20", "duration: 2841.337 ms  statement: SELECT * FROM invoices WHERE ..."),),
    ),
    _Issue(
        "export",
        "web-1/worker",
        "Invoice export gave up after three tries",
        Level.ERROR,
        (("16:02", "16:08"), ("16:32", "16:38"), ("17:02", "17:08")),
        9,
        "The invoice export job failed three times this afternoon and has not run since 17:02.",
        "Nothing else depends on it tonight, so it is in tomorrow's digest.",
        lines=(
            ("17:02:44", "job invoice_export failed: retries exhausted (3 of 3)"),
            ("16:32:40", "job invoice_export failed: connection reset by peer"),
        ),
    ),
    _Issue(
        "renew",
        "web-1/caddy",
        "Certificate for files.example.org renews in 12 days",
        Level.INFO,
        (("06:00", "06:20"),),
        1,
        "Caddy will renew this certificate by itself.",
        "It is listed only because the mail certificate failed to renew this morning.",
        lines=(("06:00:03", "certificate for files.example.org: 12 days until renewal window"),),
    ),
    _Issue(
        "cert",
        "web-1/caddy",
        "Certificate for mail.example.org expires in 3 days",
        Level.WARNING,
        (("09:40", "10:05"),),
        6,
        "The certificate was three days from expiry and automatic renewal had failed twice.",
        "You were alerted at 09:40 and renewed it at 10:05, and the warning stopped.",
        lines=(
            (
                "09:40:02",
                "certificate for mail.example.org expires in 71h, renewal failed (attempt 2)",
            ),
            ("10:05:18", "certificate obtained successfully for mail.example.org"),
        ),
        severity="alert",
        alerted="09:40",
        resolved="10:05",
    ),
    _Issue(
        "refused",
        "web-1/app",
        "Database connection refused",
        Level.ERROR,
        (("Tue 02:10", "Tue 02:40"),),
        44,
        "The app could not reach Postgres for two minutes early on Tuesday.",
        lines=(("Tue 02:10:31", "could not connect to server: Connection refused (db-1:5432)"),),
        action="resolve",
        action_reason="It stopped when Postgres came back.",
    ),
    _Issue(
        "paused",
        "web-1/worker",
        "Jobs paused: database unavailable",
        Level.ERROR,
        (("Tue 02:10", "Tue 02:45"),),
        12,
        "The worker paused every queue while Postgres was away and resumed them by itself.",
        lines=(("Tue 02:10:33", "pausing all queues: database unavailable (db-1)"),),
        action="resolve",
        action_reason="The queues resumed by themselves.",
    ),
    _Issue(
        "missed",
        "web-1/scheduler",
        "Scheduler missed two runs",
        Level.WARNING,
        (("Tue 02:11", "Tue 02:50"),),
        4,
        "Two scheduled runs were skipped during the same two minutes and were not repeated.",
        lines=(("Tue 02:11:00", "skipped run nightly_cleanup: no database connection to db-1"),),
        action="resolve",
        action_reason="Every run since has gone through.",
    ),
    _Issue(
        "cache",
        "build-1/runner-1",
        "Build cache nearly full",
        Level.WARNING,
        (("Tue 08:00", "Wed 11:00"),),
        27,
        "The build cache passed 90 % on Tuesday morning and was pruned by its own schedule on "
        "Wednesday at 11:00.",
        lines=(("Tue 08:00:14", "cache volume at 91%, eviction will start at 95%"),),
        action="resolve",
        action_reason="The cache was pruned and the warning stopped.",
    ),
    _Issue(
        "logins",
        "files-1/nextcloud",
        "Login failures from one address",
        Level.WARNING,
        (("Sat 21:00", "Sat 23:30"),),
        212,
        "One address failed to sign in 212 times on Saturday evening and was blocked by the rate "
        "limiter.",
        "It has not returned.",
        lines=(("Sat 21:14:09", "Login failed: 'admin' (Remote IP: 192.0.2.44)"),),
        action="resolve",
        action_reason="The address was blocked and has not come back.",
    ),
    _Issue(
        "gc",
        "build-1/registry",
        "Garbage collection skipped",
        Level.INFO,
        (("03:00", "03:05"),),
        2,
        "The registry skipped its nightly garbage collection because a push was in progress.",
        "It will run tomorrow night.",
        lines=(("03:00:01", "garbage collection skipped: uploads in progress"),),
        severity="ignore",
    ),
    _Issue(
        "job",
        "files-1/nextcloud",
        "Background job took 14 minutes",
        Level.INFO,
        (("04:30", "04:44"),),
        4,
        "The nightly file scan took 14 minutes; it usually takes 5.",
        "It finished without errors.",
        lines=(("04:44:12", "background job files_scan finished in 841 s"),),
        severity="ignore",
    ),
    _Issue(
        "oom",
        "web-1/app",
        "Out of memory, container restarted",
        Level.ERROR,
        (("Mon 14:10", "Mon 14:40"),),
        61,
        "The app ran out of memory on Monday afternoon and Docker restarted it twice.",
        "You raised its limit at 14:38 and it has been steady since.",
        lines=(("Mon 14:10:22", "Killed process 4121 (node) total-vm:2146012kB, out of memory"),),
        severity="alert",
        alerted="Mon 14:10",
        resolved="Mon 14:40",
        fix="Raised the memory limit to 3 GB.",
        reason="Raised the memory limit to 3 GB. The nightly report needs more since 4.12.",
    ),
)

# Where it hurts draws 30 days. Earlier in the month some of the named issues' patterns had
# troubles of their own, each since resolved, which is all that is left of them.
_EARLIER = (
    _Issue(
        "oom-earlier",
        "web-1/app",
        "Out of memory, container restarted",
        Level.ERROR,
        (("12d 14:00", "12d 15:50"),),
        48,
        "The app ran out of memory during the monthly report and Docker restarted it.",
        lines=(
            ("12d 14:02:10", "Out of memory during the monthly report: killed process 2875 (node)"),
        ),
        resolved="12d 16:00",
    ),
    _Issue(
        "cache-earlier",
        "build-1/runner-1",
        "Build cache nearly full",
        Level.WARNING,
        (("21d 08:00", "21d 11:40"), ("14d 08:00", "14d 16:50"), ("13d 08:00", "13d 13:40")),
        71,
        "The build cache passed 90 % and was pruned by its own schedule.",
        lines=(("21d 08:00:12", "cache volume nearly full at 92%, pruning at the next schedule"),),
        # Alerted each of the three mornings, and muted by the owner each time: `_QUIETENED`.
        severity="alert",
        alerted="21d 08:10",
        resolved="13d 14:00",
    ),
    _Issue(
        "export-earlier",
        "web-1/worker",
        "Invoice export gave up after three tries",
        Level.ERROR,
        (("16d 16:02", "16d 16:38"), ("15d 16:02", "15d 16:38")),
        6,
        "The invoice export job failed on two afternoons and ran the next morning.",
        lines=(("16d 16:02:41", "job invoice_export failed: retries exhausted (3 of 3) at night"),),
        resolved="15d 17:00",
    ),
    _Issue(
        "logins-earlier",
        "files-1/nextcloud",
        "Login failures from one address",
        Level.WARNING,
        (("19d 21:00", "19d 21:50"),),
        64,
        "Another address failed to sign in for an hour and was blocked by the rate limiter.",
        lines=(("19d 21:04:33", "Too many failed logins from 198.51.100.7, address blocked"),),
        resolved="19d 22:00",
    ),
    _Issue(
        "lag-earlier",
        "db-1/replica",
        "Replication lag over 30 seconds",
        Level.WARNING,
        (("22d 20:05", "22d 20:30"), ("8d 13:20", "8d 13:45")),
        9,
        "The replica fell behind twice and caught up by itself.",
        lines=(("22d 20:05:12", "replica is 41 s behind the primary, catching up"),),
        resolved="8d 14:00",
    ),
)

# build-1 went out of reach on Monday at 09:20. The hub raises its observation ten minutes on,
# which is when it alerts, and resolves it when the host is back.
_OUTAGE = ("build-1", "Mon 09:20", "Mon 09:30", "Mon 10:00")


def _verdict(severity: str, at_ms: int, **said: Any) -> dict[str, Any]:
    return {
        "by": "model",
        "model": _MODEL,
        "note": None,
        "at_ms": at_ms,
        "model_severity": severity,
        "base": severity,
        "cause": "",
        "next_step": "",
        "action": "none",
        "action_reason": "",
    } | said


def _onset(now_ms: int, spec: _Issue) -> int:
    """When it last began: its first stretch, or a later one after a quiet the lifecycle counts as
    beginning again."""
    onset = _at(now_ms, spec.spans[0][0])
    for (_, ended), (begins, _) in zip(spec.spans, spec.spans[1:], strict=False):
        if _at(now_ms, begins) - _at(now_ms, ended) >= BEGINS_AGAIN_MS:
            onset = _at(now_ms, begins)
    return onset


def _seen(now_ms: int, spec: _Issue) -> int:
    """Its last sighting: where its last stretch ends, or for one still going its newest line,
    and an observation's last pass."""
    if spec.spans[-1][1] != "now":
        return _at(now_ms, spec.spans[-1][1])
    return now_ms if spec.level is None else max(_at(now_ms, moment) for moment, _ in spec.lines)


def _sightings(now_ms: int, spec: _Issue) -> dict[int, int]:
    """Its count by clock hour, shared out over the hours its stretches cover."""
    seen = _seen(now_ms, spec)
    minutes: dict[int, float] = {}
    for begins, ends in spec.spans:
        start, end = _at(now_ms, begins), min(seen, _at(now_ms, ends))
        for hour in range(_hour(start), end + 1, H):
            covered = min(end, hour + H) - max(start, hour)
            if covered > 0:
                minutes[hour] = minutes.get(hour, 0) + covered
    counts = _apportion(spec.count, list(minutes.values()))
    return {hour: count for hour, count in zip(minutes, counts, strict=True) if count}


async def _alert(
    seed: Seed,
    channel_id: int,
    at_ms: int,
    issue_id: int,
    place: tuple[int, int | None, str, str],
    words: tuple[str, str, str],
) -> None:
    """An alert as the notifier leaves one: the message, its delivery and the issue's event."""
    source_id, stream_id, name, host = place
    message = alert_message(name, host, [AlertIssue(issue_id, *words)], None)
    async with seed.engine.begin() as conn:
        sent = await create_notification(
            conn,
            "alert",
            message,
            now_ms=at_ms,
            channels=[channel_id],
            source_id=source_id,
            stream_id=stream_id,
            issues={issue_id: "sent"},
        )
        await conn.execute(
            sa.update(schema.deliveries)
            .where(schema.deliveries.c.notification_id == sent)
            .values(
                status="sent",
                attempts=1,
                last_attempt_ms=at_ms,
                sent_ms=at_ms,
                next_attempt_ms=None,
            )
        )
        await conn.execute(
            sa.insert(schema.issue_events).values(
                issue_id=issue_id,
                at_ms=at_ms,
                type="alert_sent",
                detail={"notification_id": sent},
            )
        )


async def _event(seed: Seed, issue_id: int, at_ms: int, type_: str, **detail: Any) -> None:
    await seed.insert(
        schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=type_, detail=detail
    )


async def _issues(seed: Seed, scene: Scene, phone: int) -> None:
    now = seed.now_ms
    for spec in (*_told(scene.day).issues, *_EARLIER):
        host = spec.place.split("/")[0]
        source_id, stream_id = scene.sources[host], scene.streams[spec.place]
        began, seen = _at(now, spec.spans[0][0]), _seen(now, spec)
        hours = {} if spec.level is None else _sightings(now, spec)
        # An alert follows the assessment that asked for it, which for the disk came hours in.
        triaged = began + MIN if spec.alerted is None else _at(now, spec.alerted)
        verdict = _verdict(
            spec.severity,
            triaged,
            summary=spec.summary,
            cause=spec.cause,
            next_step=spec.next_step,
            action=spec.action,
            action_reason=spec.action_reason,
        )
        values: dict[str, Any] = {
            "status": "open",
            "severity": spec.severity,
            "first_seen_ms": began,
            "last_seen_ms": seen,
            "episode_started_ms": began,
            "onset_ms": _onset(now, spec),
            "count": spec.count,
            "baseline_per_hour": baseline(list(hours.values())),
            "verdict": verdict,
            "triaged_ms": triaged,
        }
        if spec.resolved is not None:
            values |= {"status": "resolved", "resolved_ms": _at(now, spec.resolved)}
        again = None if spec.fixed is None else _at(now, spec.spans[-1][0])
        if again is not None:
            values |= {"episode_started_ms": again, "returns": [again]}
        if spec.level is None:
            key = spec.name
            if spec.routine is not None:
                key = f"routine_overran:{scene.routines[spec.routine]}"
            issue_id = await seed.observation(
                source_id, stream_id, key, title=spec.called, topic="", **values
            )
        else:
            shape = template(spec.lines[0][1])
            key = fingerprint(source_id, _PLACES[spec.place].key, shape)
            issue_id = await seed.issue(
                source_id,
                stream_id,
                title_of(shape),
                key=key,
                level=int(spec.level),
                topic=spec.called,
                **values,
            )
            await seed.put(
                schema.patterns,
                stream_id=stream_id,
                fingerprint=key,
                level=int(spec.level),
                count=spec.count,
                first_seen_ms=began,
                last_seen_ms=seen,
            )
        scene.issues[spec.name] = issue_id
        async with seed.engine.begin() as conn:
            if hours:
                await conn.execute(
                    sa.insert(schema.issue_hours),
                    [{"issue_id": issue_id, "hour_ms": h, "count": n} for h, n in hours.items()],
                )
            await conn.execute(
                sa.insert(schema.issue_samples),
                [
                    {
                        "issue_id": issue_id,
                        "at_ms": _at(now, moment),
                        "slot": "first" if _at(now, moment) < began + 10 * MIN else "recent",
                        "text": text,
                        "context": None,
                    }
                    for moment, text in spec.lines
                ],
            )
        await _event(seed, issue_id, began, "created")
        if spec.alerted is not None:
            label = source_label(_KINDS[host], host)
            place = (source_id, stream_id, _PLACES[spec.place].name, label)
            words = (spec.summary, spec.cause, spec.next_step)
            await _alert(seed, phone, _at(now, spec.alerted), issue_id, place, words)
        if spec.resolved is not None:
            said = {} if spec.reason is None else {"by": "owner", "reason": spec.reason}
            if spec.fix is not None:
                said["by"] = "owner"
            await _event(seed, issue_id, _at(now, spec.resolved), "resolved", **said)
        if spec.fixed is not None and again is not None:
            await _event(seed, issue_id, _at(now, spec.fixed), "resolved", by="owner")
            await _event(seed, issue_id, again, "returned")
        if spec.fix is not None:
            when = spec.fixed or spec.resolved
            assert when is not None
            fixed_ms = _at(now, when)
            await seed.insert(
                schema.fixes,
                issue_id=issue_id,
                resolved_ms=fixed_ms,
                at_ms=fixed_ms + MIN,
                text=spec.fix,
                returned_ms=again,
            )
    await _kept(seed, scene)
    await _outage(seed, scene, phone)
    await _silence(seed, scene)


# The replica's lines around each time it fell behind today, as a pass keeps them: when, and which
# of them the problem began with.
_LAGGED = (
    (
        (
            ("13:19:22", "restartpoint complete: wrote 212 buffers"),
            ("13:20:04", "replication lag 31 s exceeds threshold 30 s"),
            ("13:20:34", "replication lag 38 s exceeds threshold 30 s"),
        ),
        1,
    ),
    (
        (
            ("20:03:10", "restartpoint complete: wrote 4188 buffers"),
            ("20:05:02", "could not write to the archive: waiting for db-1 to free its disk"),
            ("20:05:41", "replication lag 34 s exceeds threshold 30 s"),
            ("20:06:11", "replication lag 47 s exceeds threshold 30 s"),
        ),
        2,
    ),
)


async def _kept(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    if "lag" not in scene.issues:
        return
    for lines, began in _LAGGED:
        at = [_at(now, moment) for moment, _ in lines]
        await seed.insert(
            schema.issue_windows,
            issue_id=scene.issues["lag"],
            stream_id=scene.streams["db-1/replica"],
            onset_ms=at[began],
            lines=[[ms, text] for ms, (_, text) in zip(at, lines, strict=True)],
            before=began,
            after=len(lines) - began - 1,
            last_ms=at[-1],
            created_ms=at[-1],
        )


async def _outage(seed: Seed, scene: Scene, phone: int) -> None:
    """The forty minutes build-1 was out of reach: the period, and the observation the hub raised
    ten minutes in."""
    now = seed.now_ms
    host, went, raised, back = _OUTAGE
    began, ended = _at(now, raised), _at(now, back)
    await seed.insert(
        schema.outages, source_id=scene.sources[host], start_ms=_at(now, went), end_ms=ended
    )
    title = "The host cannot be reached"
    detail = "It has not been reachable for 10 minutes or more. The agent did not answer."
    words = hard_rule_summary("obs:unreachable", title, detail)
    issue_id = await seed.observation(
        scene.sources[host],
        None,
        "unreachable",
        title=title,
        status="resolved",
        severity="alert",
        hard_rule=True,
        first_seen_ms=began,
        last_seen_ms=ended - _INTERVAL_MS,
        episode_started_ms=began,
        resolved_ms=ended,
        count=6,
        verdict=_verdict("alert", began, summary=words[0], cause=words[1], next_step=words[2])
        | {"by": "template", "model": None, "model_severity": None},
        triaged_ms=began,
    )
    scene.issues["outage"] = issue_id
    await _event(seed, issue_id, began, "created")
    label = source_label(_KINDS[host], host)
    place = (scene.sources[host], None, label, label)
    await _alert(seed, phone, began, issue_id, place, words)
    await _event(seed, issue_id, ended, "resolved")
    if host != scene.out_of_reach:
        return
    # Out of reach again tonight: the same observation, back after three days, seen by each of
    # the three passes since it was raised.
    again, seen = _at(now, _DOWN.raised), now - _PASS_MS
    await seed.insert(
        schema.outages, source_id=scene.sources[host], start_ms=_at(now, _DOWN.since), end_ms=None
    )
    await seed.update(
        schema.issues,
        issue_id,
        status="open",
        resolved_ms=None,
        episode_started_ms=again,
        last_seen_ms=seen,
        count=6 + (seen - again) // _INTERVAL_MS + 1,
        returns=[again],
        verdict=_verdict("alert", again, summary=words[0], cause=words[1], next_step=words[2])
        | {"by": "template", "model": None, "model_severity": None},
        triaged_ms=again,
    )
    await _event(seed, issue_id, again, "returned")
    await _alert(seed, phone, again, issue_id, place, words)


async def _silence(seed: Seed, scene: Scene) -> None:
    """wal-archiver's silence. The hub tells a silent stream by this observation, which would
    need the owner, so the owner has muted it: the story has one thing that needs them."""
    now = seed.now_ms
    quiet = _at(now, _PLACES["db-1/wal-archiver"].last)
    began = quiet + 3 * H
    issue_id = await seed.observation(
        scene.sources["db-1"],
        scene.streams["db-1/wal-archiver"],
        "silent",
        title="The container has gone quiet",
        status="open",
        severity="digest",
        first_seen_ms=began,
        last_seen_ms=now,
        episode_started_ms=began,
        count=(now - began) // _INTERVAL_MS,
        muted_until_ms=MUTED_FOREVER,
        topic="",
        verdict=_verdict(
            "digest",
            began + MIN,
            summary="wal-archiver logged every hour until Friday at 21:02 and has logged "
            "nothing since.",
            cause="The container is still running.",
        ),
        triaged_ms=began + MIN,
    )
    scene.issues["silent"] = issue_id
    await _event(seed, issue_id, began, "created")
    await _event(
        seed,
        issue_id,
        began + 9 * H,
        "muted",
        by="owner",
        until_ms=MUTED_FOREVER,
        reason="Retired. WAL is archived from files-1 now, and the container goes at the next "
        "maintenance.",
    )


# --- the rest of the list ----------------------------------------------------------------------

# What the reference pages only count: the issues that can wait behind the named ones, and what
# is set aside. Each is a part of its host that says something ordinary, so that no title is on
# two hosts, which the hub would fold into one row.
_PARTS = {
    "db-1": (
        "checkpointer",
        "autovacuum worker",
        "WAL sender",
        "connection pool",
        "base backup",
        "statistics collector",
        "replication slot",
        "metrics exporter",
    ),
    "web-1": (
        "request router",
        "session store",
        "job queue",
        "mail queue",
        "template cache",
        "TLS listener",
        "billing client",
        "upload handler",
    ),
    "Home Assistant": (
        "weather poll",
        "Zigbee radio",
        "Bluetooth scanner",
        "history recorder",
        "automation engine",
        "energy meter",
        "mobile app hook",
        "add-on watchdog",
    ),
    "build-1": (
        "job listener",
        "artifact store",
        "layer cache",
        "registry mirror",
        "git fetch",
        "toolchain download",
        "test shard",
        "workspace cleaner",
    ),
    "files-1": (
        "file scan",
        "preview generator",
        "share link",
        "WebDAV sync",
        "trash bin",
        "cron runner",
        "session lock",
        "search index",
    ),
}
_SAYINGS = (
    ("{}: retry <n> of <n> after <n> s", "The {} retried and went through each time."),
    ("{}: took <n> s, longer than usual", "The {} was slower than usual and finished."),
    ("{}: timed out after <n> s, will try again", "The {} timed out and tried again by itself."),
    ("{}: queue length <n> is above the soft limit", "The {} fell behind and caught up."),
    ("{}: deprecated option <str> is still set", "The {} warns of an old option when it starts."),
    ("{}: connection from <ip> was reset", "A client of the {} dropped its connection."),
    ("{}: slow answer from <ip> in <n> ms", "The {} waited on a slow answer."),
    ("{}: memory at <n> of its limit", "The {} ran close to its memory limit for a while."),
    ("{}: skipped, the previous run had not finished", "A run of the {} was skipped."),
    ("{}: clock is <n> ms behind the host", "The {} has a clock that drifts a little."),
)
# For each host, how many can wait, how many are set aside and how many of those its assessment
# suggests ignoring: 42, 225 and 72, which with the named issues make the 45 and the 228 the
# reference pages count, and the 72 ignore rules the Issues page offers.
_FILLERS = {
    # One fewer set aside on db-1, for the temporary files judged harmless.
    "db-1": (10, 49, 16),
    "web-1": (13, 60, 19),
    "Home Assistant": (9, 50, 16),
    "build-1": (4, 30, 10),
    "files-1": (6, 35, 11),
}


# Two of web-1's that can wait, both on app, which the model gave one topic: one problem of two
# patterns on the Issues page, where every other is a problem of its own.
_SHARED = {
    ("web-1", 0): "Requests retried after timeouts",
    ("web-1", 2): "Requests retried after timeouts",
}

# The services of each host that what can wait comes from.
_TROUBLED = {
    "db-1": ("postgres", "replica"),
    "web-1": ("app", "worker"),
    "Home Assistant": ("bluetooth proxy",),
    "build-1": ("runner-1",),
    "files-1": ("nextcloud",),
}


def _apart(onset: int, taken: list[int], latest: int) -> int:
    """The nearest onset from `onset` on that no other on its host began within the rule's five
    minutes of, so that the rule tells no story of what the reference keeps each on its own."""

    def clear(at: int) -> bool:
        return all(abs(at - other) > TOGETHER_MS + MIN for other in taken)

    step = TOGETHER_MS + 2 * MIN
    forward = range(onset, latest + 1, step)
    backward = range(latest, onset - 1, -step)
    return next((at for at in (*forward, *backward) if clear(at)), onset)


async def _fillers(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    today = now - _SINCE_MIDNIGHT
    hours: list[dict[str, int]] = []
    began_on: dict[str, list[int]] = {}
    for spec in (*_told(scene.day).issues, *_EARLIER):
        began_on.setdefault(spec.place.split("/")[0], []).append(_onset(now, spec))
    for host, (waiting, aside, ignorable) in _FILLERS.items():
        taken = began_on.setdefault(host, [])
        parts = _PARTS[host]
        # Each part with each saying once, and never the same of either twice running.
        said = [
            (part, _SAYINGS[(9 * turn + n) % len(_SAYINGS)])
            for turn in range(len(_SAYINGS))
            for n, part in enumerate(parts)
        ]
        # Only what logged today can have said any of it, and nothing is set aside on a stream
        # the owner pinned to alert, where every issue would alert.
        places = [
            p
            for p in scene.streams
            if p.startswith(host + "/") and _logs_today(now, p) and p not in _ALERTING
        ]
        # What can wait comes from services that had trouble earlier in the month, as small
        # trouble gathers where the large is, so that most services had none.
        troubled = [f"{host}/{name}" for name in _TROUBLED[host]]
        for n, (part, (title, summary)) in enumerate(said[: waiting + aside]):
            place = troubled[n % len(troubled)] if n < waiting else places[n % len(places)]
            action = "none"
            if n < waiting:
                # Seen today and quiet for an hour or more, which is what can wait, and before the
                # export's last failure at 17:08, so that the named issues lead their group.
                seen = now - (350 + n * 37 % 300) * MIN
                began = max(today, seen - (1 + n % 5) * 35 * MIN)
                severity, level, count = "digest", (30, 30, 40, 30)[n % 4], 3 + n % 9
            else:
                if n - waiting < ignorable:
                    action = "ignore_pattern"
                seen = now - (5 + n * 97 % (6 * 24 * 60)) * MIN
                began = seen - (3 + n % 20) * DAY
                severity, level, count = "ignore", (20, 10, 20, 30)[n % 4], 20 + n * 13 % 400
                # Neither from before its stream was there, nor last seen before it began, and
                # seen long enough after for each to have begun apart from the rest of a new
                # stream's.
                began = max(began, _at(now, _PLACES[place].first or "30d 00:00"))
                seen = max(seen, began + 3 * H)
            # Many first began at midnight, when what is counted today starts; each began again
            # apart from the others, as the hub's rule needs to keep them apart.
            onset = _apart(began, taken, seen)
            taken.append(onset)
            issue_id = await seed.issue(
                scene.sources[host],
                scene.streams[place],
                title.format(part),
                level=level,
                status="open",
                severity=severity,
                first_seen_ms=began,
                last_seen_ms=seen,
                episode_started_ms=began,
                onset_ms=onset,
                count=count,
                topic=_SHARED.get((host, n), ""),
                verdict=_verdict(
                    severity, began + MIN, summary=summary.format(part), action=action
                ),
                triaged_ms=began + MIN,
            )
            hours.append({"issue_id": issue_id, "hour_ms": _hour(seen), "count": min(count, 6)})
            if (host, n) in _SHARED:
                # The first of the two, which the Issues page leads their problem with.
                scene.issues.setdefault("retried", issue_id)
    async with seed.engine.begin() as conn:
        await conn.execute(sa.insert(schema.issue_hours), hours)


# What became of Postgres's lines, as the Logs page tells it: the rule that ignores its
# connections, the patterns seen since it was first read, and the temporary files a sort wrote
# since 21:14, which triage judged harmless. Each is the pattern a pass makes of the line
# `scene_logs.py` writes. Rules for the noise of two other streams stand beside it.
@dataclass(frozen=True)
class _Rule:
    # None for a rule over every stream.
    place: str | None
    pattern: str
    note: str
    created: str
    # The candidate lines it has taken, and when it last took one.
    matches: int = 0
    last: str | None = None
    # Why the passes pass it over.
    problem: str | None = None


# The owner's ignore rules: three that take lines every day, one that has taken none since the
# runner it was written for was replaced, which last night's step offers to remove, and one the
# passes pass over.
_RULES = (
    _Rule(
        "db-1/postgres",
        "^INFO: connection authorized:",
        "Routine connections",
        "29d 10:00",
        41_204,
        "22:45",
    ),
    _Rule(
        "web-1/app",
        "^\\[info\\] GET /api/\\S+ 200 ",
        "Successful requests",
        "29d 10:00",
        9_870,
        "22:41",
    ),
    _Rule(
        "Home Assistant/core",
        "Finished fetching weather data",
        "Weather polling",
        "29d 10:00",
        1_312,
        "19:47",
    ),
    _Rule(
        None, "deprecated.*will be removed", "From the old runner", "45d 11:00", 212, "31d 14:00"
    ),
    _Rule(
        "web-1/caddy",
        "(\\S+ ?)+handshake error$",
        "TLS handshake noise",
        "Mon 10:00",
        problem=TOO_SLOW,
    ),
)
_KNOWN = (
    "INFO: connection authorized: user=app database=prod application_name=web",
    'INFO: automatic vacuum of table "prod.public.invoices": index scans: 4',
    "INFO: checkpoint complete: wrote 12 buffers (4%); write=2100.200 ms",
)
_TEMPORARY = 'INFO: temporary file: path "base/pgsql_tmp/pgsql_tmp101.2", size 4'


async def _postgres(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    place = _PLACES["db-1/postgres"]
    source_id, stream_id = scene.sources["db-1"], scene.streams["db-1/postgres"]
    for rule in _RULES:
        scene.rules[rule.note] = await seed.insert(
            schema.ignore_rules,
            kind="regex",
            stream_id=None if rule.place is None else scene.streams[rule.place],
            value=rule.pattern,
            note=rule.note,
            created_ms=_at(now, rule.created),
            matches=rule.matches,
            last_matched_ms=None if rule.last is None else _at(now, rule.last),
            problem=rule.problem,
        )
    first = _at(now, place.first or "30d 00:00")
    rows = [
        {
            "stream_id": stream_id,
            "fingerprint": fingerprint(source_id, place.key, template(text)),
            "level": None,
            "count": 1 + n * 977 % 40_000,
            "first_seen_ms": first + n * H,
            "last_seen_ms": now - MIN,
        }
        for n, text in enumerate(_KNOWN)
    ]
    began, shape = _at(now, "21:14"), template(_TEMPORARY)
    key = fingerprint(source_id, place.key, shape)
    rows.append(
        {
            "stream_id": stream_id,
            "fingerprint": key,
            "level": None,
            "count": 9,
            "first_seen_ms": began,
            "last_seen_ms": now - 2 * MIN,
        }
    )
    async with seed.engine.begin() as conn:
        await conn.execute(sa.insert(schema.patterns), rows)
    summary = "Postgres wrote a temporary file for a large sort, as it does now and then."
    issue_id = await seed.issue(
        source_id,
        stream_id,
        title_of(shape),
        key=key,
        level=None,
        status="open",
        severity="ignore",
        first_seen_ms=began,
        last_seen_ms=now - 2 * MIN,
        episode_started_ms=began,
        count=9,
        topic="",
        verdict=_verdict("ignore", began + MIN, summary=summary),
        triaged_ms=began + MIN,
    )
    await seed.insert(schema.issue_hours, issue_id=issue_id, hour_ms=_hour(began), count=9)
    scene.issues["temporary"] = issue_id


def _logs_today(now_ms: int, place: str) -> bool:
    return _at(now_ms, _PLACES[place].last) >= now_ms - _SINCE_MIDNIGHT


# --- maintenance -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Window:
    name: str
    place: str
    kind: str
    # When it began, when the change itself happened and when it ended.
    start: str
    at: str
    end: str
    detail: dict[str, str]
    # What the issues that began and stopped with it said.
    summary: str
    # Their titles, each on the stream beside it.
    fallout: tuple[tuple[str, str], ...]


_ROOMS = ("office", "hall", "kitchen", "stairs", "workshop", "canteen", "store")
_SIDES = ("north", "south", "east")
_ENTITIES = ("light", "switch", "sensor", "binary_sensor", "climate", "cover")
_JOBS = ("build-web", "build-api", "test-web", "test-api", "lint", "package", "deploy", "docs")
_CLIENTS = ("app", "worker", "scheduler", "replica", "pgbouncer", "backup")
_UPDATED = ("Home Assistant/core", "Home Assistant/zigbee", "Home Assistant/bluetooth proxy")

_WINDOWS = (
    _Window(
        "pg-update",
        "db-1/postgres",
        "container_upgraded",
        "Sun 03:00",
        "Sun 03:02",
        # The reference draws it to 04:10; a window of the hub's never runs past an hour.
        "Sun 04:00",
        {"name": "postgres"},
        "Lost its connection while Postgres was updated.",
        tuple(
            (stream, saying.format(client))
            for stream, saying in (
                ("db-1/pgbouncer", "closing because: server conn crashed? (client {})"),
                ("db-1/replica", "could not receive data from WAL stream while {} was connected"),
                ("db-1/postgres", "terminating connection of {} due to administrator command"),
            )
            for client in _CLIENTS
        ),
    ),
    _Window(
        "runner",
        "build-1/runner-2",
        "container_recreated",
        "02:09",
        "02:14",
        "02:22",
        {"name": "runner-2"},
        "Began and stopped while runner-2 was created again.",
        tuple(
            (stream, saying.format(job))
            for stream, saying in (
                ("build-1/runner-2", "Job {} lost its runner and was queued again"),
                ("build-1/runner-1", "Job {} waited for a free runner"),
                ("build-1/cache", "cache for {} could not be restored: runner went away"),
            )
            for job in _JOBS
        ),
    ),
    _Window(
        "ha-update",
        "Home Assistant/core",
        "ha_updated",
        "12:08",
        "12:12",
        "12:26",
        {"name": "Home Assistant Core", "from": "2026.11.0", "to": "2026.12.0"},
        "Unavailable while Home Assistant updated, and back afterwards.",
        # 123 of them, as the reference counts.
        tuple(
            (_UPDATED[n % 3], f"Entity {kind}.{room}_{side} is unavailable")
            for n, (kind, room, side) in enumerate(
                (k, r, s) for r in _ROOMS for s in _SIDES for k in _ENTITIES
            )
        )[:123],
    ),
)


async def _maintenance(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    for spec in _WINDOWS:
        start, at, end = (_at(now, moment) for moment in (spec.start, spec.at, spec.end))
        # Ten minutes after it ended, which is the grace the hub gives a window before it settles.
        settled = end + 10 * MIN
        window = await seed.insert(
            schema.maintenance_windows,
            start_ms=start,
            end_ms=end,
            limit_ms=start + H,
            settled_ms=settled,
        )
        scene.windows[spec.name] = window
        host = spec.place.split("/")[0]
        await seed.insert(
            schema.maintenance_events,
            window_id=window,
            source_id=scene.sources[host],
            stream_id=scene.streams[spec.place],
            kind=spec.kind,
            at_ms=at,
            detected_ms=at + MIN,
            detail=spec.detail,
        )
        for n, (place, title) in enumerate(spec.fallout):
            began = at + MIN + n % 6 * 10_000
            await seed.issue(
                scene.sources[host],
                scene.streams[place],
                title,
                status="resolved",
                severity="digest",
                first_seen_ms=began,
                last_seen_ms=at + (4 + n % 3) * MIN,
                episode_started_ms=began,
                resolved_ms=settled,
                count=2 + n % 5,
                maintenance_id=window,
                topic="",
                verdict=_verdict("digest", began + MIN, summary=spec.summary),
                triaged_ms=began + MIN,
            )


# --- volume, passes and patterns ---------------------------------------------------------------

# Where the 24 hours the reference pages draw begin.
_DRAWN_FROM = "Wed 23:00"
# Lines read in each hour from 23:00 on Wednesday to 18:00 today, as the reference's strip draws
# them, less the bursts below. From 19:00 each stream logs at its own rate, so that the evening
# agrees with the lines an hour the hosts page gives, which the strip's last hours do not.
_LINES = (
    *(1700, 1480, 1350, 1340, 1320, 1340, 1450, 2100, 3600, 4800),
    *(5600, 5900, 6400, 6060, 5800, 5500, 5400, 5150, 4700, 4300),
)
# What a change added to its hour, and the backup to the two hours of its first copy, which
# brings those to the 6,300 and 6,600 the strip draws.
_BURSTS = {
    "Sun 03:00": ("db-1/postgres", 540),
    "02:00": ("build-1/runner-2", 1560),
    "12:00": ("Home Assistant/core", 2140),
    "19:00": ("db-1/backup", 2471),
    "20:00": ("db-1/backup", 2719),
}
# Sent to the model in each of the 24 hours from 23:00 on Wednesday, as the reference has them:
# 436 in all, of which 125 went to the digest, at a cost of 14 cents.
_SENT = (3, 2, 1, 24, 2, 1, 4, 3, 7, 11, 16, 10, 13, 131, 14, 9, 11, 24, 10, 8, 56, 31, 26, 19)
_DIGEST = 125
_COST_MICRO = 140_000
# The most an hour of an ordinary day sends, which has today's shape without its bursts.
_ORDINARY_SENT = 14
# Distinct patterns seen today.
_PATTERNS = 1_374


@dataclass(frozen=True)
class _Told:
    """What the way a day is told changes of the story: its named issues, where each stream
    stands, what added to an hour's lines and what each of the drawn hours sent to the model."""

    issues: tuple[_Issue, ...]
    places: dict[str, _Stream]
    bursts: dict[str, tuple[str, int]]
    sent: tuple[int, ...]


@functools.cache
def _told(day: Day) -> _Told:
    if day not in ("quiet", "capped"):
        return _Told(_ISSUES, _PLACES, _BURSTS, _SENT)
    # The backup ran its usual forty minutes and wrote one copy: the disk never filled, the
    # replica fell behind only in the afternoon, and the evening sent the model what an
    # ordinary evening does.
    lag = dataclasses.replace(
        next(issue for issue in _ISSUES if issue.name == "lag"),
        spans=(("13:20", "13:50"),),
        count=19,
        summary="The replica fell more than 30 seconds behind for half an hour this afternoon "
        "and caught up by itself.",
        cause="",
        lines=(
            ("13:20:41", "replication lag 34 s exceeds threshold 30 s"),
            ("13:50:02", "replication lag back under threshold"),
        ),
        fix=None,
        fixed=None,
    )
    issues = tuple(
        lag if issue.name == "lag" else issue
        for issue in _ISSUES
        if issue.name not in ("disk", "backup")
    )
    backup = dataclasses.replace(_PLACES["db-1/backup"], last="19:50:11")
    evening = len(_LINES)
    return _Told(
        issues,
        _PLACES | {"db-1/backup": backup},
        {moment: burst for moment, burst in _BURSTS.items() if burst[0] != "db-1/backup"},
        (*_SENT[:evening], *(min(sent, _ORDINARY_SENT) for sent in _SENT[evening:])),
    )


def _weight(now_ms: int, spec: _Stream, hour: int) -> float:
    """The lines an hour a stream that logs all day is good for in the hour starting at `hour`."""
    first = None if spec.first is None else _at(now_ms, spec.first)
    if (first is not None and hour + H <= first) or hour > _at(now_ms, spec.last):
        return 0
    return spec.rate * spec.week[6 - _days_back(now_ms, hour)] / spec.week[6]


def _job_lines(now_ms: int, spec: _Stream, hour: int) -> int:
    """What a daily job logged in the hour: its rate for the part of the hour it ran in. Today's
    run lasts to the stream's last line, which is how tonight's backup is still going."""
    if spec.job is None:
        return 0
    midnight = now_ms - _SINCE_MIDNIGHT
    day = midnight - _days_back(now_ms, hour) * DAY
    begins, minutes = spec.job
    start = day + _at(now_ms, begins) - midnight
    end = start + minutes * MIN
    if day == midnight:
        end = max(end, _at(now_ms, spec.last))
    return round(spec.rate * max(0, min(end, hour + H) - max(start, hour)) / H)


def _stream_hours(now_ms: int, told: _Told) -> dict[int, dict[str, int]]:
    """Every stream's lines in each clock hour from Friday to now."""
    current = _hour(now_ms)
    drawn_from = _at(now_ms, _DRAWN_FROM)
    bursts = {_hour(_at(now_ms, moment)): burst for moment, burst in told.bursts.items()}
    places = told.places
    steady = [place for place, spec in places.items() if spec.job is None]
    evening = sum(_weight(now_ms, places[place], current - H) for place in steady)
    # The part of the hour before that the last sixty minutes still cover, as the hub weighs it.
    covered = 1 - (now_ms % H) / H
    found: dict[int, dict[str, int]] = {}
    for hour in range(_hour(_at(now_ms, "Fri 00:00")), current + H, H):
        lines = {
            place: _job_lines(now_ms, spec, hour) for place, spec in places.items() if spec.job
        }
        weights = [_weight(now_ms, places[place], hour) for place in steady]
        column = (hour - drawn_from) // H
        if 0 <= column < len(_LINES):
            shared = _apportion(_LINES[column] - sum(lines.values()), weights)
        elif column >= len(_LINES):
            shared = [round(weight) for weight in weights]
        else:
            # An earlier day has today's shape, a little off for each stream.
            of_day = column % 24
            usual = _LINES[of_day] / evening if of_day < len(_LINES) else 1
            shared = [
                round(weight * usual * (0.9 + 0.2 * _noise(f"{place}:{hour}")))
                for place, weight in zip(steady, weights, strict=True)
            ]
        lines |= dict(zip(steady, shared, strict=True))
        if hour == current:
            # So that the hub's lines an hour, which adds the covered part of the hour before,
            # comes to each stream's rate.
            lines = {
                place: spec.rate - round(spec.rate * covered)
                if _at(now_ms, spec.last) >= current
                else 0
                for place, spec in places.items()
            }
        if hour in bursts:
            place, extra = bursts[hour]
            lines[place] += extra
        found[hour] = lines
    return found


# The scheduler's nightly clean-up, which warns of what it skips: a handful of lines worth a
# look in the hour from 02:00 every night, and next to none in any other. Tuesday's was the
# night it found no database.
_NIGHTLY = ("web-1/scheduler", 2, 5)
# How far back the hub knows which hours it read whole: the fortnight a daily job is judged
# over, and a day more.
_READ_DAYS = 15


def _nightly(now_ms: int, volume: dict[int, dict[str, int]]) -> dict[tuple[str, int], int]:
    """The lines worth a look of each night's clean-up, by stream and hour, with the hour's
    lines raised to hold them on the days before the one drawn, whose hours are pinned."""
    place, at, worth = _NIGHTLY
    drawn_from = _at(now_ms, _DRAWN_FROM)
    found = {}
    for hour, lines in volume.items():
        if (hour - (now_ms - _SINCE_MIDNIGHT)) % DAY != at * H:
            continue
        if hour < drawn_from:
            lines[place] = max(lines[place], worth)
        found[place, hour] = min(lines[place], worth)
    return found


async def _history(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    told = _told(scene.day)
    volume = _stream_hours(now, told)
    worth = _nightly(now, volume)
    async with seed.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.stream_hours),
            [
                {
                    "stream_id": scene.streams[place],
                    "hour_ms": hour,
                    "events": lines,
                    "candidates": worth.get((place, hour), lines // 25),
                }
                for hour, by_place in volume.items()
                for place, lines in by_place.items()
                if lines
            ],
        )
    await _read_hours(seed, scene)
    await _passes(
        seed, {hour: sum(by_place.values()) for hour, by_place in volume.items()}, told.sent
    )
    await _patterns(seed, scene)
    await _earlier_spend(seed)


async def _read_hours(seed: Seed, scene: Scene) -> None:
    """Every hour each stream was read whole, up to the last full one: all of them since the
    stream was first seen, but for a stream that has gone, and for a host's streams the hours
    it was out of reach in."""
    now = seed.now_ms
    told = _told(scene.day)
    host, went, _, back = _OUTAGE
    away = {host: [(_hour(_at(now, went)), _at(now, back))]}
    if scene.out_of_reach is not None:
        away.setdefault(scene.out_of_reach, []).append((_hour(_at(now, _DOWN.since)), now))
    rows = []
    for place, spec in told.places.items():
        first = _at(now, spec.first or f"{_READ_DAYS}d 00:00")
        until = _at(now, spec.last) if spec.gone else now
        gaps = away.get(place.split("/")[0], [])
        rows += [
            {"stream_id": scene.streams[place], "hour_ms": hour}
            for hour in range(
                _hour(max(first, _at(now, f"{_READ_DAYS}d 00:00")) + H), _hour(until), H
            )
            if not any(start <= hour < end for start, end in gaps)
        ]
    async with seed.engine.begin() as conn:
        await conn.execute(sa.insert(schema.stream_read_hours), rows)


# --- routines -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Routine:
    place: str
    # The owner's name for it, which for WAL archive is not the stream's.
    name: str
    period_minutes: int
    phase_minute: int
    tolerance_minutes: int
    usual_minutes: int
    # Lines in a run.
    lines: int


# db-1's three routines, as the hosts reference draws them, accepted three weeks ago: the backup
# every evening, still going tonight; the WAL archiver every hour, quiet since Friday at 21:02;
# and the vacuum every night at 03:30. Their runs come from the same jobs that write the streams'
# hours, so that the two agree.
_ROUTINES = (
    _Routine("db-1/backup", "Backup", 1440, 19 * 60 + 10, 10, 40, 207),
    _Routine("db-1/wal-archiver", "WAL archive", 60, 0, 2, 2, 60),
    _Routine("db-1/vacuum", "Vacuum", 1440, 3 * 60 + 30, 5, 1, 8),
)


def _routine_runs(
    now_ms: int, spec: _Routine, last: int
) -> list[tuple[int, int | None, int | None, str]]:
    """Each slot from Friday's midnight to the last one judged: (slot, start, end, state), for a
    stream whose last line came at `last`."""
    runs: list[tuple[int, int | None, int | None, str]] = []
    slot = _at(now_ms, "Fri 00:00") + spec.phase_minute * MIN
    while slot + (spec.tolerance_minutes + 15) * MIN <= now_ms:
        start = slot + 11_000
        later = slot + spec.period_minutes * MIN
        if start > last:
            runs.append((slot, None, None, "missed"))
        elif later > now_ms and now_ms - last < 20 * MIN:
            # Its last line is still within a run's gap of now.
            runs.append((slot, start, None, "running"))
        else:
            runs.append((slot, start, min(start + spec.usual_minutes * MIN, last), "ok"))
        slot = later
    return runs


async def _routines(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    for spec in _ROUTINES:
        stream = scene.streams[spec.place]
        routine = await seed.insert(
            schema.routines,
            source_id=scene.sources[spec.place.split("/")[0]],
            stream_id=stream,
            fingerprint="",
            members=[],
            name=spec.name,
            period_minutes=spec.period_minutes,
            weekdays=0b1111111,
            phase_minute=spec.phase_minute,
            tolerance_minutes=spec.tolerance_minutes,
            usual_minutes=spec.usual_minutes,
            long_minutes=spec.usual_minutes + 5,
            on_miss="digest",
            origin="suggestion",
            created_ms=_at(now, "21d 08:00"),
            judged_ms=now,
        )
        runs = _routine_runs(now, spec, _at(now, _told(scene.day).places[spec.place].last))
        async with seed.engine.begin() as conn:
            await conn.execute(
                sa.insert(schema.routine_runs),
                [
                    {
                        "routine_id": routine,
                        "slot_ms": slot,
                        "start_ms": start,
                        "end_ms": end,
                        "state": state,
                    }
                    for slot, start, end, state in runs
                ],
            )
            closed = [(start, end) for _, start, end, state in runs if state == "ok"]
            if closed:
                await conn.execute(
                    sa.insert(schema.bursts),
                    [
                        {
                            "stream_id": stream,
                            "fingerprint": "",
                            "start_ms": start,
                            "end_ms": end,
                            "lines": spec.lines,
                        }
                        for start, end in closed
                    ],
                )
            going = [start for _, start, _, state in runs if state == "running"]
            if going:
                await conn.execute(
                    sa.update(schema.streams)
                    .where(schema.streams.c.id == stream)
                    .values(burst_start_ms=going[0], burst_lines=spec.lines)
                )
        scene.routines[spec.name] = routine


def _sent(now_ms: int, hour: int, drawn: tuple[int, ...]) -> int:
    """What an hour sent to the model: the drawn hours as they are told, and an earlier day's
    as an ordinary day's."""
    column = (hour - _at(now_ms, _DRAWN_FROM)) // H
    return drawn[column] if column >= 0 else min(_SENT[column % 24], _ORDINARY_SENT)


async def _alerted(seed: Seed) -> list[int]:
    async with seed.engine.connect() as conn:
        found = await conn.execute(
            sa.select(schema.notifications.c.created_ms).where(
                schema.notifications.c.kind == "alert"
            )
        )
        return [int(at_ms) for at_ms in found.scalars()]


async def _passes(seed: Seed, lines: dict[int, int], drawn: tuple[int, ...]) -> None:
    """A pass every five minutes since Friday, which between them read every hour's lines and
    sent the model each hour's share."""
    now = seed.now_ms
    alerts = await _alerted(seed)
    by_hour: dict[int, list[int]] = {}
    for started in range(now - _PASS_MS, min(lines), -_INTERVAL_MS):
        by_hour.setdefault(_hour(started), []).insert(0, started)
    # Counted from 23:00 on Wednesday, so that the 24 hours the reference draws hold the whole
    # of its digest's items and of its cost, and today holds all but the first hour's.
    sent_so_far = -sum(_sent(now, hour, drawn) for hour in by_hour if hour < _at(now, _DRAWN_FROM))
    rows: list[dict[str, Any]] = []
    for hour in sorted(by_hour):
        starts = by_hour[hour]
        even = [1.0] * len(starts)
        shares = zip(
            starts,
            _apportion(lines[hour], even),
            _apportion(_sent(now, hour, drawn), even),
            strict=True,
        )
        for started, read, sent in shares:
            before, sent_so_far = sent_so_far, sent_so_far + sent
            patterns = 18 + int(8 * _noise(f"pass:{started}")) + sent
            # Of the lines worth a look, three of each pattern sent were new; the rest matched
            # an ignore rule or, for nearly two in five, were of a pattern with nothing new.
            routine = read // 25
            ignored = routine * 62 // 100
            rows.append(
                {
                    "started_ms": started,
                    "finished_ms": started + _PASS_MS,
                    "events_read": read,
                    "candidates": routine + 3 * sent,
                    "patterns": patterns,
                    "known_or_ignored": patterns - sent,
                    "ignored_events": ignored,
                    "known_events": routine - ignored,
                    "new_issues": sent,
                    "truncated_streams": 0,
                    "triaged": sent,
                    "model_cost_micro": _part(sent_so_far, _COST_MICRO)
                    - _part(before, _COST_MICRO),
                    "digest_items": _part(sent_so_far, _DIGEST) - _part(before, _DIGEST),
                    "alerts": sum(started <= at_ms < started + _INTERVAL_MS for at_ms in alerts),
                }
            )
    calls: list[dict[str, Any]] = []
    async with seed.engine.begin() as conn:
        for row in rows:
            run_id = (
                await conn.execute(sa.insert(schema.runs).values(**row).returning(schema.runs.c.id))
            ).scalar_one()
            if row["triaged"]:
                calls.append(
                    {
                        "at_ms": row["started_ms"] + 10_000,
                        "job": "triage",
                        "preset": "anthropic",
                        "model": _MODEL,
                        "run_id": run_id,
                        "outcome": "ok",
                        "input_tokens": 900 + 350 * row["triaged"],
                        "output_tokens": 120 * row["triaged"],
                        "cache_read_tokens": 0,
                        "cache_write_tokens": 0,
                        "cost_micro": row["model_cost_micro"],
                        "cost_source": "price_table",
                    }
                )
        await conn.execute(sa.insert(schema.model_calls), calls)


def _part(sent: int, of: int) -> int:
    """What `sent` of the day's requests come to of a figure the whole day's come to."""
    return sent * of // sum(_SENT)


# What an ordinary day's triage cost, in micro-dollars, and the tokens a micro-dollar bought.
_ORDINARY_COST_MICRO = 75_000
_TOKENS_A_MICRO = 3.84


async def _earlier_spend(seed: Seed) -> None:
    """What the model cost on each day from the hub's first whole one to the Thursday before
    the passes begin, a day's calls as one, so that Spending has the months before this one.
    Nothing draws those days apart."""
    now = seed.now_ms
    calls = []
    for back in range(49, _DAYS_BACK["Fri"], -1):
        cost = round(_ORDINARY_COST_MICRO * (0.85 + 0.3 * _noise(f"spend:{back}")))
        tokens = round(cost * _TOKENS_A_MICRO)
        calls.append(
            {
                "at_ms": _at(now, f"{back}d 12:00"),
                "job": "triage",
                "preset": "anthropic",
                "model": _MODEL,
                "outcome": "ok",
                "input_tokens": tokens * 6 // 7,
                "output_tokens": tokens - tokens * 6 // 7,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "cost_micro": cost,
                "cost_source": "price_table",
            }
        )
    async with seed.engine.begin() as conn:
        await conn.execute(sa.insert(schema.model_calls), calls)


async def _patterns(seed: Seed, scene: Scene) -> None:
    """The patterns seen today, beside those of the named issues: the known ones, and the new
    ones in the hours that sent them to the model."""
    now = seed.now_ms
    midnight = now - _SINCE_MIDNIGHT
    drawn_from = _at(now, _DRAWN_FROM)
    told = _told(scene.day)
    bursts = {_hour(_at(now, moment)): place for moment, (place, _) in told.bursts.items()}
    places = [place for place in _PLACES if _logs_today(now, place)]
    rates = [float(_PLACES[place].rate) for place in places]
    async with seed.engine.connect() as conn:
        named = (
            await conn.execute(
                sa.select(sa.func.count()).where(schema.patterns.c.last_seen_ms >= midnight)
            )
        ).scalar_one()
    rows: list[dict[str, Any]] = []

    def add(place: str, first_seen_ms: int, last_seen_ms: int) -> None:
        n = len(rows)
        rows.append(
            {
                "stream_id": scene.streams[place],
                "fingerprint": _digest(f"pattern {n}")[:32],
                "level": (20, 20, 30, 20, 40, 30)[n % 6],
                "count": 1 + n * 31 % 240,
                "first_seen_ms": first_seen_ms,
                "last_seen_ms": last_seen_ms,
            }
        )

    for n in range(_PATTERNS - sum(_SENT) - named):
        place = places[_spread(rates, n)]
        known_since = _at(now, _PLACES[place].first or "30d 00:00") + n % 20 * DAY
        add(place, min(known_since, midnight), midnight + n * 7919 * 1000 % _SINCE_MIDNIGHT)
    for column, sent in enumerate(told.sent):
        hour = drawn_from + column * H
        # What a change set off was said by the host it happened on.
        host = bursts[hour].split("/")[0] + "/" if hour in bursts else ""
        local = [place for place in places if place.startswith(host)]
        for n in range(sent):
            first = hour + n * min(H, now - hour) // sent
            place = local[_spread([float(_PLACES[p].rate) for p in local], len(rows))]
            # Seen again after midnight, so that the three of Wednesday's last hour count today.
            add(
                place,
                first,
                first + int((now - first) * (0.1 + 0.9 * _noise(f"again:{len(rows)}"))),
            )
    async with seed.engine.begin() as conn:
        await conn.execute(sa.insert(schema.patterns), rows)


# --- learning ----------------------------------------------------------------------------------

# Set-aside issues the owner muted with a reason: the host, the start of the issue's title, when
# and what they said.
# --- digests ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Digest:
    # The morning it was made, for the day that ended then.
    made: str
    # What the model wrote, or why it wrote nothing and the digest is a list.
    said: tuple[str, str, str] | str
    # Each issue of the story it lists, by name: its category and how often it was seen.
    items: tuple[tuple[str, str, int], ...]
    ignored: int = 0


# The six mornings before today's, oldest first, as the hub would have told them: the two
# problems that have gone on for weeks, and what each day added. Today's own digest is left to
# what reads the hub, since `scripts/mcp_costs.py` makes it from the story as it measures.
_BILLING = (
    "The app on web-1 still times out reaching the billing API about every quarter of an hour."
)
_BLUETOOTH = (
    "The Bluetooth proxy in Home Assistant keeps failing its transactions, as it has for weeks."
)
_DIGESTS = (
    _Digest(
        "Fri 08:00", ("", _BILLING, _BLUETOOTH), (("billing", "open", 95), ("bt", "open", 2388))
    ),
    _Digest(
        "Sat 08:00", ("", _BILLING, _BLUETOOTH), (("billing", "open", 97), ("bt", "open", 2420))
    ),
    _Digest(
        "Sun 08:00",
        (
            "Queries on db-1 ran slower than two seconds for half an hour on Saturday afternoon, "
            "and one address failed to sign in to Nextcloud 212 times in the evening before it "
            "was blocked.",
            _BILLING,
            _BLUETOOTH,
        ),
        (("slow", "new", 9), ("logins", "new", 212), ("billing", "open", 96), ("bt", "open", 2395)),
    ),
    _Digest(
        "Mon 08:00", ("", _BILLING, _BLUETOOTH), (("billing", "open", 96), ("bt", "open", 2407))
    ),
    _Digest(
        "Tue 08:00",
        "provider:timeout",
        (
            ("refused", "new", 14),
            ("paused", "new", 6),
            ("missed", "new", 2),
            ("slow", "open", 22),
            ("billing", "open", 94),
            ("bt", "open", 2371),
            ("oom", "fixed", 3),
        ),
        ignored=1,
    ),
    _Digest(
        "Wed 08:00",
        (
            "The build cache on build-1 passed 90 % on Tuesday morning. Its own schedule prunes "
            "it, as it did the last three times.",
            "Slow queries came back on db-1 for over two hours on Tuesday afternoon, longer than "
            f"on Monday. {_BILLING}",
            _BLUETOOTH,
        ),
        (
            ("cache", "new", 14),
            ("slow", "worse", 31),
            ("billing", "open", 96),
            ("bt", "open", 2412),
        ),
        ignored=2,
    ),
)
# The issues that have come back on several days, which a digest says of each.
_RETURNING = frozenset({"slow"})


async def _digests(seed: Seed, scene: Scene) -> None:
    specs = {spec.name: spec for spec in (*_ISSUES, *_EARLIER)}
    for told in _DIGESTS:
        end = _at(seed.now_ms, told.made)
        items: list[dict[str, Any]] = []
        counts: dict[str, dict[str, dict[str, int]]] = {}
        async with seed.engine.begin() as conn:
            for name, category, seen in told.items:
                spec = specs[name]
                host, stream = spec.place.split("/")
                row = (
                    await conn.execute(
                        sa.select(schema.issues.c.title, schema.issues.c.kind).where(
                            schema.issues.c.id == scene.issues[name]
                        )
                    )
                ).one()
                items.append(
                    {
                        "issue_id": scene.issues[name],
                        "title": row.title,
                        "source": host,
                        "stream": stream,
                        "category": category,
                        "severity": spec.severity,
                        "count": seen,
                        "summary": spec.summary,
                        "flapping": name in _RETURNING,
                        "already_there": False,
                        "kind": row.kind,
                        "topic": spec.called if row.kind == "log" else None,
                    }
                )
                by_stream = counts.setdefault(host, {}).setdefault(stream, {})
                by_stream[category] = by_stream.get(category, 0) + 1
            written = not isinstance(told.said, str)
            digest_id = await insert_digest(
                conn,
                period=(end - DAY, end),
                created_ms=end + 20_000,
                kind="summary" if written else "list",
                reason=None if written else str(told.said),
                summary=dict(zip(("broke", "still_broken", "can_wait"), told.said, strict=True))
                if written
                else None,
                items=items,
                counts=counts,
                muted=0,
                ignored=told.ignored,
            )
            sent = await create_notification(
                conn,
                "digest",
                Message(f"Digest for {date_text(end, 'Europe/London')}", (), None),
                now_ms=end + 20_000,
                channels=await channels_for(conn, "digest"),
                digest_id=digest_id,
                dedupe_key=f"digest:{end}",
            )
            await conn.execute(
                sa.update(schema.deliveries)
                .where(schema.deliveries.c.notification_id == sent)
                .values(
                    status="sent",
                    attempts=1,
                    last_attempt_ms=end + 22_000,
                    sent_ms=end + 22_000,
                    next_attempt_ms=None,
                )
            )


_MUTED = (
    (
        "build-1",
        "toolchain download:",
        "Sat 15:00",
        "The toolchain mirror syncs on Saturdays and is slow while it does.",
    ),
    (
        "files-1",
        "preview generator:",
        "Sun 11:00",
        "Previews are best effort. Nobody waits for them.",
    ),
    (
        "Home Assistant",
        "Bluetooth scanner:",
        "Tue 19:30",
        "The scanner is in the garage and drops out at night. Nothing depends on it.",
    ),
)
# The facts the model proposed from the owner's reasons, by the night it proposed them: the
# night, the host, the stream or None for the whole host, and the fact.
_FACTS = (
    (
        "Sun 03:30",
        "db-1",
        "wal-archiver",
        "wal-archiver is retired and is expected to stay silent.",
    ),
    ("Sun 03:30", "db-1", None, "WAL for db-1 is archived from files-1."),
    (
        "Sun 03:30",
        "build-1",
        None,
        "The toolchain mirror on build-1 syncs on Saturdays and is slow while it does.",
    ),
    ("Mon 03:30", "files-1", "preview", "Preview generation is best effort; nobody waits for it."),
    ("Tue 03:30", "web-1", "app", "The memory limit of the app is 3 GB."),
    ("Tue 03:30", "web-1", "app", "Since version 4.12 the nightly report needs more memory."),
    ("Tue 03:30", "web-1", None, "The nightly report runs on web-1 in the afternoon."),
    (
        "Wed 03:30",
        "Home Assistant",
        None,
        "The Bluetooth scanner is in the garage and drops out at night.",
    ),
    (
        "Wed 03:30",
        "Home Assistant",
        None,
        "Nothing on Home Assistant depends on the Bluetooth scanner.",
    ),
)
# What the model proposed the day after Sunday's Postgres update.
_UPGRADED = ("db-1/postgres", "Mon 03:30", 3, 0)
_UPGRADE_FACTS = (
    "Postgres closes the connections of its clients while it restarts after an update.",
    "pgbouncer connects to Postgres again by itself after a restart.",
)


async def _learning_call(seed: Seed, at_ms: int) -> int:
    return await seed.insert(
        schema.model_calls,
        at_ms=at_ms,
        job="learning",
        preset="anthropic",
        model=_MODEL,
        outcome="ok",
        input_tokens=1800,
        output_tokens=160,
        cache_read_tokens=0,
        cache_write_tokens=0,
        cost_micro=4_000,
        cost_source="price_table",
    )


async def _suggestions(seed: Seed, scene: Scene) -> None:
    """Of the twelve open suggestions the sidebar counts, the facts the model proposed from the
    owner's reasons and the one after Postgres was updated, each offered on the night the
    producer would have and acceptable as it stands."""
    now = seed.now_ms
    reasons: dict[str, list[int]] = {"db-1": [], "web-1": []}
    async with seed.engine.connect() as conn:
        e, i = schema.issue_events.c, schema.issues.c
        found = await conn.execute(
            sa.select(e.id, i.source_id)
            .join(schema.issues, i.id == e.issue_id)
            .where(
                e.type.in_(("resolved", "muted")),
                sa.func.json_type(e.detail, "$.reason") == "text",
            )
        )
        hosts = {source_id: name for name, source_id in scene.sources.items()}
        for event_id, source_id in found:
            reasons.setdefault(hosts[source_id], []).append(event_id)
    for host, title, moment, reason in _MUTED:
        async with seed.engine.connect() as conn:
            issue_id = (
                await conn.execute(
                    sa.select(schema.issues.c.id)
                    .where(
                        schema.issues.c.source_id == scene.sources[host],
                        schema.issues.c.severity == "ignore",
                        schema.issues.c.title.startswith(title),
                    )
                    .order_by(schema.issues.c.id)
                    .limit(1)
                )
            ).scalar_one()
        await seed.update(schema.issues, issue_id, muted_until_ms=MUTED_FOREVER)
        event_id = await seed.insert(
            schema.issue_events,
            issue_id=issue_id,
            at_ms=_at(now, moment),
            type="muted",
            detail={"by": "owner", "until_ms": MUTED_FOREVER, "reason": reason},
        )
        reasons.setdefault(host, []).append(event_id)
    nights: dict[str, list[Proposed]] = {}
    for night, host, stream, text in _FACTS:
        source_id = scene.sources[host]
        stream_id = None if stream is None else scene.streams[f"{host}/{stream}"]
        given = reasons[host]
        scope = host if stream is None else f"{stream} on {host}"
        digest = hashlib.sha256(text.lower().encode()).hexdigest()[:16]
        key = f"source:{source_id}" if stream_id is None else f"stream:{stream_id}"
        nights.setdefault(night, []).append(
            Proposed(
                dedupe_key=f"{key}:{digest}",
                title=f"Remember a fact about {stream or host}",
                why=decisions.WHY.format(
                    count="1 reason" if len(given) == 1 else f"{len(given)} reasons",
                    host=host,
                    scope=scope,
                ),
                proposal={"text": text, "source_id": source_id, "stream_id": stream_id},
                evidence={
                    "source_id": source_id,
                    "stream_id": stream_id,
                    "event_ids": given,
                    "call_id": None,
                },
                source_id=source_id,
                stream_id=stream_id,
            )
        )
    for night, proposed in nights.items():
        at_ms = _at(now, night)
        call_id = await _learning_call(seed, at_ms)
        held = [
            dataclasses.replace(p, evidence={**p.evidence, "call_id": call_id}) for p in proposed
        ]
        async with seed.engine.begin() as conn:
            await offer(conn, decisions.KIND, held, at_ms)
    await _upgrade_suggestions(seed, scene)


async def _upgrade_suggestions(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    place, night, new, gone = _UPGRADED
    host, stream = place.split("/")
    source_id, stream_id = scene.sources[host], scene.streams[place]
    async with seed.engine.connect() as conn:
        c = schema.stream_changes.c
        changes = [
            int(change_id)
            for change_id in await conn.scalars(
                sa.select(c.id).where(c.stream_id == stream_id, c.kind.in_(upgrades.UPGRADE_KINDS))
            )
        ]
        updated = (
            await conn.execute(sa.select(sa.func.min(c.at_ms)).where(c.id.in_(changes)))
        ).scalar_one()
    at_ms = _at(now, night)
    call_id = await _learning_call(seed, at_ms)
    evidence = {
        "source_id": source_id,
        "stream_id": stream_id,
        "change_ids": changes,
        "first_ms": updated,
        "last_ms": updated,
        "new": new,
        "gone": gone,
        "new_issue_ids": [],
        "gone_issue_ids": [],
        "call_id": call_id,
    }
    words = {"stream": stream, "host": host, "changed": upgrades.changed_words(new, gone)}
    proposed = [
        Proposed(
            dedupe_key=f"stream:{stream_id}:{hashlib.sha256(text.lower().encode()).hexdigest()[:16]}",
            title=f"Remember a fact about {stream}",
            why=upgrades.ADD_WHY.format(**words),
            proposal={
                "action": "add",
                "text": text,
                "source_id": source_id,
                "stream_id": stream_id,
            },
            evidence=evidence,
            source_id=source_id,
            stream_id=stream_id,
        )
        for text in _UPGRADE_FACTS
    ]
    async with seed.engine.begin() as conn:
        await offer(conn, upgrades.KIND, proposed, at_ms)


# --- tuning ------------------------------------------------------------------------------------

# The facts the owner wrote themselves: the host and stream, or neither for the whole hub, when
# they wrote it, the fact, and when a request last carried it.
_OWN_FACTS = (
    (
        None,
        None,
        "40d 20:15",
        "The office and the warehouse are joined by a VPN that drops for a minute or two most "
        "nights.",
        "19:52",
    ),
    (
        "web-1",
        "caddy",
        "20d 18:40",
        "Caddy renews its certificates by itself, 30 days before they expire.",
        "09:41",
    ),
)
# What the owner did with the facts suggested from their reasons and after the update: the
# fact, when they decided, when a request last carried one they accepted, and None for one
# they dismissed.
_DECIDED = (
    ("wal-archiver is retired and is expected to stay silent.", "Sun 09:10", "Wed 21:05"),
    ("WAL for db-1 is archived from files-1.", "Sun 09:10", "20:06"),
    ("pgbouncer connects to Postgres again by itself after a restart.", "Mon 08:15", "Tue 02:16"),
    ("The memory limit of the app is 3 GB.", "Tue 08:20", "22:31"),
    ("Nothing on Home Assistant depends on the Bluetooth scanner.", "Wed 08:05", None),
)
# The streams the owner pinned: Home Assistant's recorder to ignore, three weeks ago, and the
# new mailer to alert on the morning it appeared. Neither holds an issue the pin would move,
# nor a suggestion it would stop: the recorder's issues are all set aside already, and the
# mailer has none.
_STREAM_PINS = (
    ("Home Assistant/recorder", "ignore", "24d 20:10"),
    ("web-1/mailer", "alert", "Wed 09:20"),
)
_ALERTING = frozenset(place for place, pin, _ in _STREAM_PINS if pin == "alert")
# The issues the owner pinned, each to the severity it has, so that the pin moves nothing.
_ISSUE_PINS = (
    ("billing", "digest", "8d 09:15"),
    ("oom", "alert", "Mon 14:45"),
    ("gc", "ignore", "08:12"),
)
# Quiet hours in force: caddy's, accepted from a suggestion, over the hour its certificates are
# checked in, and the owner's for build-1 over the toolchain mirror's Saturday night.
_QUIET_HOURS = (
    ("web-1/caddy", hours_store.ALL_DAYS, 2 * 60 + 30, 120, "12d 08:30", "suggestion"),
    ("build-1", 1 << 5, 23 * 60, 120, "38d 19:00", "owner"),
)
# The second and third mornings the build cache alerted, after the first in `_EARLIER`, and
# when the owner muted it on each of the three, until its schedule had pruned it.
_QUIETENED = ("cache-earlier", ("14d 08:10", "13d 08:10"), ("21d 08:25", "14d 08:40", "13d 08:20"))
# The registry's garbage collection, every night at 03:00 for about three minutes, but for the
# night nine days ago when it did not run: the stream, the start, the minutes, its lines, the
# nights back it is known for and the one it missed.
_COLLECTION = ("build-1/registry", "03:00:20", 3, 12, 14, 9)
# The program the owner let in twelve days ago, and what it proposed at 22:07.
_ASSISTANT = ("Laptop assistant", "12d 21:30", "22:07")
_PROPOSED_RULE = (
    "web-1/redis",
    "WARNING Memory overcommit must be enabled",
    "Redis logs this at every start and nothing has followed from it in 19 days.",
)


async def _tuning(seed: Seed, scene: Scene, phone: int) -> None:
    """What the owner has tuned and what is suggested to them, each made as the hub makes it:
    the owner's changes through the store, the night's suggestions by the producers themselves
    over the history written for them, and the assistant's through the check a proposal
    passes. So every open suggestion can be accepted as it stands."""
    await _facts(seed, scene)
    await _pins(seed, scene)
    await _quiet_hours(seed, scene)
    await _watches(seed, scene)
    await _night(seed, scene, phone)
    await _assistant(seed, scene)


async def _facts(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    s = schema.suggestions.c
    async with seed.engine.begin() as conn:
        for host, stream, written, text, used in _OWN_FACTS:
            fact_id = await facts_store.add(
                conn,
                text=text,
                source_id=None if host is None else scene.sources[host],
                stream_id=None if stream is None else scene.streams[f"{host}/{stream}"],
                now_ms=_at(now, written),
            )
            await facts_store.mark_used(conn, [fact_id], _at(now, used))
    for fact, decided, carried in _DECIDED:
        at_ms = _at(now, decided)
        async with seed.engine.begin() as conn:
            found = (
                await conn.execute(
                    sa.select(s.id, s.revision).where(
                        s.status == "open", sa.func.json_extract(s.proposal, "$.text") == fact
                    )
                )
            ).one()
            if carried is None:
                await suggestions_store.dismiss(conn, found.id, found.revision, at_ms)
                continue
        accepted = await suggestions_store.accept(seed.engine, found.id, found.revision, at_ms)
        if accepted.outcome is not suggestions_store.Outcome.DONE:
            raise RuntimeError(f"The fact could not be accepted: {accepted.sentence}")
        async with seed.engine.begin() as conn:
            kept = await conn.scalars(
                sa.select(schema.facts.c.id).where(schema.facts.c.suggestion_id == found.id)
            )
            await facts_store.mark_used(conn, list(kept), _at(now, carried))


async def _pins(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    async with seed.engine.begin() as conn:
        for place, pin, at in _STREAM_PINS:
            await actions.set_stream_pin(conn, scene.streams[place], pin, _at(now, at))
        for name, pin, at in _ISSUE_PINS:
            await actions.set_pin(conn, scene.issues[name], pin, _at(now, at))


async def _quiet_hours(seed: Seed, scene: Scene) -> None:
    now = seed.now_ms
    async with seed.engine.begin() as conn:
        for where, weekdays, start, minutes, made, origin in _QUIET_HOURS:
            await hours_store.add(
                conn,
                source_id=scene.sources.get(where),
                stream_id=scene.streams.get(where),
                weekdays=weekdays,
                start_minute=start,
                minutes=minutes,
                now_ms=_at(now, made),
                origin=origin,
            )


async def _watches(seed: Seed, scene: Scene) -> None:
    """Two watches the owner made from issues, through the store: neither changes a severity
    the scene shows, since one is on a resolved issue and the other holds to the digest until it
    has been open two hours."""
    now = seed.now_ms
    async with seed.engine.begin() as conn:
        for name, scope, choice, made in (
            (
                "cert",
                watches_store.ISSUE,
                watches_store.Choice(
                    "alert", "again", 1440, reason="An expired certificate takes the mail down."
                ),
                "Mon 09:12",
            ),
            (
                "lag",
                watches_store.TOPIC_HOST,
                watches_store.Choice(
                    "alert",
                    "escalate",
                    120,
                    through_quiet=True,
                    reason="Lag that lasts means the replica is no use for a restore.",
                ),
                "Tue 21:40",
            ),
        ):
            await watches_store.make(conn, scene.issues[name], scope, choice, _at(now, made))


async def _night(seed: Seed, scene: Scene, phone: int) -> None:
    """Last night's suggestions, each from the producer that looks for its kind, run at 03:30
    over what the story holds for it: the rule gone quiet, the build cache's three muted
    alerts, the scheduler's nightly burst and the registry's nightly collection."""
    now = seed.now_ms
    name, again, muted = _QUIETENED
    spec = next(issue for issue in _EARLIER if issue.name == name)
    host, stream = spec.place.split("/")
    issue_id = scene.issues[name]
    place = (
        scene.sources[host],
        scene.streams[spec.place],
        stream,
        source_label(_KINDS[host], host),
    )
    for at in again:
        await _alert(
            seed, phone, _at(now, at), issue_id, place, (spec.summary, spec.cause, spec.next_step)
        )
    for at in muted:
        day_end = _at(now, at.split()[0] + " 23:59")
        await _event(seed, issue_id, _at(now, at), "muted", by="owner", until_ms=day_end)
    where, start, minutes, lines, nights, missed = _COLLECTION
    async with seed.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.bursts),
            [
                {
                    "stream_id": scene.streams[where],
                    "fingerprint": "",
                    "start_ms": _at(now, f"{back}d {start}"),
                    "end_ms": _at(now, f"{back}d {start}") + minutes * MIN,
                    "lines": lines,
                }
                for back in range(nights, 0, -1)
                if back != missed
            ],
        )
    await _ignorable_noise(seed, scene)
    night = _at(now, "03:30")
    producers: tuple[Producer, ...] = (FORGETTING, CALIBRATION, RHYTHMS, ROUTINES, IGNORABLE)
    for producer in producers:
        produced = await producer(seed.engine, night)
        if len(produced.proposed) != 1:
            found = produced.skipped or [p.title for p in produced.proposed]
            raise RuntimeError(f"The scene has one suggestion for {producer.name}, not {found}.")
        async with seed.engine.begin() as conn:
            await suggestions_store.offer(conn, producer.kind, produced.proposed, night)
            scene.suggestions[producer.kind] = await _open_suggestion(conn, producer.kind)


# The noise last night's step offers to ignore: Home Assistant's set-aside retries, which triage
# named one problem and judged harmless each time it looked, on three days or more.
_NOISE_TOPIC = "Integration retries"
_NOISE_REASON = "Each retry went through, and nothing failed after it."


async def _ignorable_noise(seed: Seed, scene: Scene) -> None:
    i = schema.issues.c
    async with seed.engine.connect() as conn:
        found = list(
            await conn.execute(
                sa.select(i.id, i.verdict, i.last_seen_ms)
                .where(
                    i.source_id == scene.sources["Home Assistant"],
                    i.severity == "ignore",
                    sa.func.json_extract(i.verdict, "$.action") == "ignore_pattern",
                    i.title.like("%: retry <n> of <n> after <n> s"),
                )
                .order_by(i.id)
            )
        )
    if not found:
        raise RuntimeError("The scene has no retries on Home Assistant to offer to ignore.")
    for issue_id, verdict, seen in found:
        await seed.update(
            schema.issues,
            issue_id,
            topic=_NOISE_TOPIC,
            verdict=verdict | {"action_reason": _NOISE_REASON},
        )
        async with seed.engine.begin() as conn:
            await conn.execute(
                sa.insert(schema.issue_hours).prefix_with("OR IGNORE"),
                [
                    {"issue_id": issue_id, "hour_ms": _hour(seen - back * DAY), "count": 4}
                    for back in range(3)
                ],
            )
        for back in range(1, 3):
            await _event(seed, issue_id, seen - back * DAY, "verdict", severity="ignore")


async def _open_suggestion(conn: AsyncConnection, kind: str) -> int:
    s = schema.suggestions.c
    return int(
        (await conn.execute(sa.select(s.id).where(s.kind == kind, s.status == "open"))).scalar_one()
    )


async def _assistant(seed: Seed, scene: Scene) -> None:
    """The assistant's proposal of an ignore rule, built and stored as the `propose` tool does."""
    now = seed.now_ms
    name, allowed, proposed = _ASSISTANT
    where, pattern, reason = _PROPOSED_RULE
    at_ms = _at(now, proposed)
    async with seed.engine.begin() as conn:
        grant, _ = await create_token_grant(
            conn,
            name=name,
            scopes=frozenset({Scope.READ, Scope.LOGS, Scope.ACT}),
            privacy="standard",
            audience="lan",
            expires_ms=_at(now, allowed) + 90 * DAY,
            now_ms=_at(now, allowed),
        )
        await conn.execute(
            sa.update(schema.grants)
            .where(schema.grants.c.id == grant.id)
            .values(last_used_ms=at_ms)
        )
        change = proposals.IgnoreRuleChange(
            kind="ignore_rule", rule="regex", stream_id=scene.streams[where], pattern=pattern
        )
        author = proposals.Author(
            grant=grant,
            reason=reason,
            key=f"grant:{grant.id}:{_digest(change.model_dump_json())[:32]}",
            redactor=Redactor(),
            name_back=lambda text, escape: text,
        )
        built = await proposals.build(conn, change, author=author, now_ms=at_ms)
        if isinstance(built, proposals.Refused):
            raise RuntimeError(f"The assistant's proposal was refused: {built.sentence}")
        await suggestions_store.offer_frozen(
            conn, built.kind, built.proposed, grant_id=grant.id, now_ms=at_ms
        )
        scene.suggestions[built.kind] = await _open_suggestion(conn, built.kind)


# --- the hub's own health -----------------------------------------------------------------------


def doctor_checks(scene: Scene) -> list[Check]:
    """The doctor's checks of the made-up hub, in the doctor's order and its words: healthy but
    for last night's copy, which was not made, and for the host out of reach on the day that
    has one. They are written here, since the real checks would be of the throwaway directory
    the scene is built in and differ from run to run."""
    listed = {host: sum(not s.gone for s in streams) for host, streams in _STREAMS.items()}
    sources = [
        Check(
            f"source {host}",
            "fail",
            AGENT_UNREACHABLE,
            "Open it on the Hosts page to test it or change how it is reached.",
        )
        if host == scene.out_of_reach
        else Check(f"source {host}", "ok", f"{count} streams listed.")
        for host, count in listed.items()
    ]
    return [
        Check("data directory", "ok", "User 10001 can write to /data."),
        Check("database", "ok", f"At schema revision {head_revision()}."),
        Check("secret key", "ok", "From /data/secret.key; it opens the database's secrets."),
        Check("sign-in", "ok", "Sign-in through a proxy is off."),
        Check(
            "addresses",
            "ok",
            "No public listener; programs reach the hub on its own port with tokens.",
        ),
        Check(
            "backups",
            "warn",
            "The latest nightly copy is 43 h old; 7 nightly and 1 before an upgrade.",
            "The hub copies the database each night at 03:30 in the digest's time zone. Look in "
            "its log for why the copy failed, and check that /data/backups can be written to "
            "and has room.",
        ),
        *sources,
        Check(
            "model triage and digest",
            "ok",
            f"{PRESETS['anthropic'].name} answered with its models.",
        ),
        Check("channel Phone", "ok", "Its address can be used. Nothing was sent."),
        Check("channel Morning email", "ok", "Its address can be used. Nothing was sent."),
        Check("heartbeat", "ok", "Not set."),
        Check("registration", "ok", "Clients cannot register themselves."),
        Check("free space", "ok", "61.2 GiB free under /data."),
        Check("database size", "ok", "214.0 MiB."),
    ]


def scene_doctor(scene: Scene) -> DoctorSnapshot:
    """The snapshot a hub over the scene keeps as `app.state.doctor`, whose checks are the
    scene's own."""

    async def probe(now_ms: int) -> list[Check]:
        return doctor_checks(scene)

    return DoctorSnapshot(probe)


# --- stories -----------------------------------------------------------------------------------


# The words a model gave each story, by the name of its first member, as the reference has them.
# Nothing stored ties tonight's backup to the disk but the minute they began in, so its title
# states no cause and its sentence is not shown; Tuesday's three each name db-1.
_STORY_WORDS = {
    "disk": (
        "Tonight's backup and a filling disk on db-1",
        "The backup is writing a second full copy, which is what is filling the disk.",
        "22:40",
    ),
    "refused": (
        "Three services lost the database for two minutes",
        "Postgres was restarting; they recovered by themselves when it came back.",
        "Tue 02:15",
    ),
}


async def _stories(seed: Seed, scene: Scene) -> None:
    """The stories as the hub's rule tells them from what is stored, every issue judged at its
    onset, earliest first, as the passes that recorded them would have; then the words a model
    gave each."""
    m = schema.story_members.c
    async with seed.engine.begin() as conn:
        ids = list(await conn.scalars(sa.select(schema.issues.c.id)))
        await judge_began(conn, ids, now_ms=seed.now_ms)
        for first, (title, cause, at) in _STORY_WORDS.items():
            if first not in scene.issues:
                continue
            story_id = await conn.scalar(
                sa.select(m.story_id).where(m.issue_id == scene.issues[first])
            )
            members = await conn.scalar(
                sa.select(sa.func.count())
                .select_from(schema.story_members)
                .where(m.story_id == story_id)
            )
            await conn.execute(
                sa.update(schema.stories)
                .where(schema.stories.c.id == story_id)
                .values(
                    title=title,
                    cause=cause,
                    related=True,
                    written_ms=_at(seed.now_ms, at),
                    written_members=members,
                )
            )
