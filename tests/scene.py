"""A hub's worth of made-up hosts, issues and history, for the documentation's screenshots: five
hosts on three networks, issues in every group the Issues page shows, a Docker upgrade that
settled, and a model with a key. Every name, address and line is synthetic, and the times are
counted back from `now_ms`, so that the pages read as a hub that has run for a fortnight."""

import hashlib
import math
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.auth import passwords
from panoptes.auth.codes import code_hash, new_recovery_codes
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.store.auth import create_account, mark_setup_completed, replace_recovery_codes
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.notify import Assignment, add_channel
from panoptes.store.secrets import put_secret
from seed import DAY, MIN, H, Seed

USERNAME = "owner"
PASSWORD = "a synthetic passphrase for the screenshots"  # noqa: S105  (made up)
# The account's authenticator secret, built so that no committed line looks like a secret.
TOTP_SECRET = "".join("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"[(n * 7) % 32] for n in range(32))


@dataclass
class Scene:
    """The ids the screenshots go to."""

    sources: dict[str, int] = field(default_factory=dict)
    streams: dict[str, int] = field(default_factory=dict)
    issues: dict[str, int] = field(default_factory=dict)


def _hour(ms: int) -> int:
    return ms - ms % H


def _busy(name: str, hour_ms: int) -> int:
    """Lines in an hour: a daily rhythm, a little noise of the stream's own, never random."""
    hour_of_day = (hour_ms // H) % 24
    day = 0.55 + 0.45 * math.sin((hour_of_day - 8) / 24 * 2 * math.pi)
    noise = int(hashlib.sha256(f"{name}:{hour_ms}".encode()).hexdigest()[:4], 16) / 0xFFFF
    base = 20 + int(hashlib.sha256(name.encode()).hexdigest()[:2], 16)
    return int(base * day * (0.7 + 0.6 * noise))


async def build_scene(engine: AsyncEngine, box: SecretBox, now_ms: int) -> Scene:
    seed = Seed(engine, now_ms)
    scene = Scene()
    await _account(engine, box, now_ms)
    await _settings(engine, box, now_ms)
    await _hosts(seed, scene, now_ms)
    await _history(seed, scene, now_ms)
    await _issues(seed, scene, now_ms)
    await _maintenance(seed, scene, now_ms)
    return scene


async def _account(engine: AsyncEngine, box: SecretBox, now_ms: int) -> None:
    password_hash = await passwords.hash_password(PASSWORD)
    async with engine.begin() as conn:
        await create_account(
            conn,
            box,
            username=USERNAME,
            password_hash=password_hash,
            totp_secret=TOTP_SECRET,
            totp_step=now_ms // 30_000 - 10,
            now_ms=now_ms - 14 * DAY,
        )
        codes = new_recovery_codes()
        await replace_recovery_codes(conn, [code_hash(code) for code in codes], now_ms)
        await mark_setup_completed(conn, now_ms - 14 * DAY)
        # A passkey made at this hostname, so that sign-in leads with it. It is never used.
        await conn.execute(
            sa.insert(schema.passkeys).values(
                name="Laptop",
                credential_id=hashlib.sha256(b"screenshot passkey").digest(),
                public_key=hashlib.sha256(b"screenshot public key").digest(),
                sign_count=0,
                transports=["internal"],
                rp_id="localhost",
                created_ms=now_ms - 13 * DAY,
                last_used_ms=now_ms - 2 * H,
            )
        )


async def _settings(engine: AsyncEngine, box: SecretBox, now_ms: int) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}}, box=box)
        await put_secret(
            conn, box, key_name("anthropic"), "made-up-key-for-screenshots", now_ms - 14 * DAY
        )
        await add_channel(
            conn,
            box,
            name="Phone",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=False, notices=True),
            url="ntfys://ntfy.example.test/panoptes",
            now_ms=now_ms - 14 * DAY,
        )
        await add_channel(
            conn,
            box,
            name="Morning email",
            kind="apprise",
            assignment=Assignment(alerts=False, digest=True, notices=True),
            url="json://hooks.example.test/digest",
            now_ms=now_ms - 14 * DAY,
        )


_STREAMS: dict[str, list[tuple[str, str]]] = {
    "alpha": [
        ("nextcloud", "nextcloud:30"),
        ("postgres", "postgres:17"),
        ("jellyfin", "jellyfin/jellyfin:10.10"),
        ("caddy", "caddy:2.9"),
        ("photos", "example/photos:1.4"),
    ],
    "beta": [
        ("gitea", "gitea/gitea:1.23"),
        ("runner", "gitea/act_runner:0.2"),
        ("grafana", "grafana/grafana:11.4"),
    ],
    "gamma": [("backup", "restic/restic:0.17"), ("minio", "minio/minio:2026")],
    "delta": [("vaultwarden", "vaultwarden/server:1.33")],
}
_HA_STREAMS = [
    ("core", "core", "Home Assistant Core", "2026.11.3"),
    ("supervisor", "supervisor", "Supervisor", "2026.11.1"),
    ("zigbee2mqtt", "addons/zigbee2mqtt", "Zigbee2MQTT", "2.1.0"),
]


async def _hosts(seed: Seed, scene: Scene, now_ms: int) -> None:
    created = now_ms - 14 * DAY
    learned = now_ms - 7 * DAY
    common = {"created_ms": created, "learning_until_ms": learned, "last_ok_ms": now_ms - MIN}
    agent = {"address": "192.0.2.10", "port": 7267, "cert": "made-up"}
    scene.sources["alpha"] = await seed.source(
        "alpha", network="Home", facts={"docker": "29.1.0", "kernel": "6.12.8"}, **common
    )
    scene.sources["house"] = await seed.source(
        "Home Assistant",
        kind="home_assistant",
        network="Home",
        config={"url": "http://homeassistant.local:8123"},
        **common,
    )
    scene.sources["beta"] = await seed.source(
        "beta",
        kind="docker_agent",
        network="Office",
        config=agent | {"address": "192.0.2.11"},
        **common,
    )
    scene.sources["gamma"] = await seed.source(
        "gamma",
        kind="docker_agent",
        network="Office",
        config=agent | {"address": "192.0.2.12"},
        **common,
    )
    scene.sources["delta"] = await seed.source(
        "delta",
        kind="docker_agent",
        network="Cloud",
        config=agent | {"address": "198.51.100.20"},
        created_ms=created,
        learning_until_ms=learned,
        last_ok_ms=now_ms - 47 * MIN,
        unreachable_since_ms=now_ms - 46 * MIN,
        last_error="The agent did not answer. Check that it is running and that its port is open.",
    )
    for host, streams in _STREAMS.items():
        for name, image in streams:
            scene.streams[name] = await seed.stream(
                scene.sources[host],
                name,
                image=image,
                created_ms=now_ms - 13 * DAY,
                first_seen_ms=now_ms - 13 * DAY,
                container_id=hashlib.sha256(name.encode()).hexdigest(),
            )
    for name, target, label, version in _HA_STREAMS:
        scene.streams[name] = await seed.stream(
            scene.sources["house"],
            name,
            key=f"ha:{target}",
            container_id=target,
            image=label,
            image_id=version,
            log_driver="journal",
            created_ms=now_ms - 13 * DAY,
            first_seen_ms=now_ms - 13 * DAY,
        )


async def _history(seed: Seed, scene: Scene, now_ms: int) -> None:
    current = _hour(now_ms)
    async with seed.engine.begin() as conn:
        rows: list[dict[str, Any]] = []
        for name, stream_id in scene.streams.items():
            for back in range(72):
                hour = current - back * H
                if name == "vaultwarden" and hour >= _hour(now_ms - 46 * MIN):
                    continue
                rows.append(
                    {
                        "stream_id": stream_id,
                        "hour_ms": hour,
                        "events": _busy(name, hour),
                        "candidates": 0,
                    }
                )
        await conn.execute(sa.insert(schema.stream_hours), rows)
    for back in range(12, 0, -1):
        # The latest a minute ago, so that the top bar counts down to the next.
        started = now_ms - back * 5 * MIN + 4 * MIN
        await seed.run(
            started,
            events_read=1_840 + back * 13,
            candidates=46,
            patterns=31,
            known_or_ignored=27,
            new_issues=1 if back == 3 else 0,
        )


@dataclass(frozen=True)
class _Issue:
    name: str
    stream: str
    title: str
    level: int | None = 40
    kind: str = "log"
    key: str | None = None
    severity: str = "digest"
    status: str = "open"
    seen_ago_ms: int = 5 * MIN
    began_ago_ms: int = 3 * H
    count: int = 12
    topic: str | None = None
    hard_rule: bool = False
    pin: str | None = None
    verdict: dict[str, Any] = field(default_factory=dict)
    sample: str | None = None
    rate: float = 2.0
    resolved_ago_ms: int | None = None


_VERDICT_BASE: dict[str, Any] = {"by": "model", "model": "claude-sonnet-4-5", "note": None}

_ISSUES = [
    _Issue(
        "disk",
        "postgres",
        "FATAL: could not write to file <path>: No space left on device",
        level=50,
        severity="alert",
        seen_ago_ms=2 * MIN,
        began_ago_ms=38 * MIN,
        count=214,
        topic="Disk full",
        sample=(
            "2026-12-02 10:18:07.112 UTC [61] FATAL:  could not write to file"
            ' "pg_wal/xlogtemp.61": No space left on device'
        ),
        rate=340,
        verdict={
            "summary": "Postgres cannot write to its full data volume, so Nextcloud's writes fail.",
            "cause": "The database's volume is out of space; the write-ahead log cannot grow.",
            "next_step": "Free space on the volume, then check that Postgres recovers by itself.",
            "model_severity": "alert",
            "base": "alert",
            "action": "fix",
            "action_reason": "It will not recover until there is space again.",
        },
    ),
    _Issue(
        "loop",
        "runner",
        "The container keeps restarting",
        level=None,
        kind="observation",
        key="obs:restart_loop",
        severity="alert",
        hard_rule=True,
        seen_ago_ms=1 * MIN,
        began_ago_ms=24 * MIN,
        count=9,
        verdict={
            "summary": "The CI runner has restarted 9 times in the last 15 minutes.",
            "cause": "It exits soon after starting; its own log says it cannot register.",
            "next_step": "Read the runner's latest lines and check its registration token.",
            "by": "template",
            "base": "alert",
        },
    ),
    _Issue(
        "logins",
        "nextcloud",
        "Login failed: '<user>' (Remote IP: '<ip>')",
        level=30,
        seen_ago_ms=4 * MIN,
        began_ago_ms=9 * H,
        count=63,
        topic="Failed logins",
        rate=7,
        verdict={
            "summary": "A few failed sign-ins to Nextcloud from one address on the network.",
            "cause": "Most likely a phone with an old password still syncing.",
            "next_step": "Update the password on the device that keeps trying.",
            "model_severity": "digest",
            "base": "digest",
            "action": "mute_day",
            "action_reason": "It is one device retrying, not an attack.",
        },
    ),
    _Issue(
        "tls",
        "caddy",
        "http: TLS handshake error from <ip>:<port>: EOF",
        level=30,
        seen_ago_ms=7 * MIN,
        began_ago_ms=6 * DAY,
        count=1_420,
        rate=11,
        verdict={
            "summary": "Clients dropping out of the TLS handshake, as scanners do all day.",
            "cause": "Port scanners and clients that give up early.",
            "next_step": "Nothing to do; an ignore rule keeps it out of the digest.",
            "model_severity": "ignore",
            "base": "digest",
            "action": "ignore_pattern",
            "action_reason": "It is background noise and says nothing about the server.",
        },
    ),
    _Issue(
        "minio",
        "minio",
        "WARNING: drive /data is <n>% full",
        level=30,
        seen_ago_ms=12 * MIN,
        began_ago_ms=20 * H,
        count=48,
        topic="Disk space",
        rate=2,
        verdict={
            "summary": "MinIO's drive is filling up and has passed its warning level.",
            "cause": "Backups are kept longer than the drive can hold.",
            "next_step": "Shorten the backups' retention or add space.",
            "model_severity": "digest",
            "base": "digest",
            "action": "none",
            "action_reason": "",
        },
    ),
    _Issue(
        "restic",
        "backup",
        "Fatal: unable to save snapshot: <path>: no space left on device",
        level=50,
        seen_ago_ms=40 * MIN,
        began_ago_ms=20 * H,
        count=3,
        topic="Disk space",
        rate=0.2,
        verdict={
            "summary": "Last night's backup could not save its snapshot: the target is full.",
            "cause": "The same drive MinIO warns about.",
            "next_step": "Free space on the backup target and run the backup again.",
            "model_severity": "digest",
            "base": "digest",
            "action": "none",
            "action_reason": "",
        },
    ),
    _Issue(
        "zigbee",
        "zigbee2mqtt",
        "Failed to ping '<name>'",
        level=30,
        seen_ago_ms=15 * MIN,
        began_ago_ms=2 * DAY,
        count=31,
        rate=1,
        verdict={
            "summary": "One Zigbee sensor stops answering for a few minutes now and then.",
            "cause": "A weak signal or a low battery.",
            "next_step": "Check the sensor's battery.",
            "model_severity": "digest",
            "base": "digest",
            "action": "mute_week",
            "action_reason": "It comes and goes and needs a battery, not attention.",
        },
    ),
    _Issue(
        "grafana",
        "grafana",
        'level=warn msg="Plugin is unsigned" pluginID=<name>',
        level=30,
        seen_ago_ms=3 * H,
        began_ago_ms=5 * DAY,
        count=6,
        rate=0.1,
        verdict={
            "summary": "Grafana warns at start-up about a plugin that is not signed.",
            "cause": "A community plugin installed by hand.",
            "next_step": "Nothing, unless you no longer use the plugin.",
            "model_severity": "digest",
            "base": "digest",
            "action": "pin_ignore",
            "action_reason": "It repeats at every start and is expected.",
        },
    ),
    _Issue(
        "setup",
        "core",
        "Setup of integration <name> is taking over <n> seconds.",
        level=30,
        seen_ago_ms=5 * H,
        began_ago_ms=5 * H,
        count=1,
        rate=0.1,
        verdict={
            "summary": "An integration was slow to start after Home Assistant restarted.",
            "cause": "Its cloud service answered slowly.",
            "next_step": "Nothing, if it finished starting.",
            "model_severity": "digest",
            "base": "digest",
            "action": "resolve",
            "action_reason": "It has not happened since.",
        },
    ),
    _Issue(
        "slow",
        "jellyfin",
        "[WRN] Slow HTTP Response from <url> to <ip> in <duration> with Status Code 200",
        level=30,
        seen_ago_ms=8 * H,
        began_ago_ms=3 * DAY,
        count=17,
        rate=0.3,
        verdict={
            "summary": "Jellyfin answered a few requests slowly while it scanned the library.",
            "cause": "The nightly library scan.",
            "next_step": "Nothing to do.",
            "model_severity": "digest",
            "base": "digest",
            "action": "none",
            "action_reason": "",
        },
    ),
    _Issue(
        "mail",
        "gitea",
        "Failed to send email: dial tcp <ip>:<port>: i/o timeout",
        level=40,
        seen_ago_ms=19 * H,
        began_ago_ms=20 * H,
        count=4,
        rate=0.2,
        verdict={
            "summary": "Gitea could not reach its mail server for an hour yesterday.",
            "cause": "The mail server was down or unreachable.",
            "next_step": "Nothing, if mail has gone out since.",
            "model_severity": "digest",
            "base": "digest",
            "action": "resolve",
            "action_reason": "It stopped and has not come back.",
        },
    ),
    _Issue(
        "debug",
        "caddy",
        "debug: http.handlers.reverse_proxy selected upstream <address>",
        level=10,
        seen_ago_ms=3 * MIN,
        began_ago_ms=10 * DAY,
        count=48_210,
        severity="ignore",
        pin="ignore",
        rate=420,
        verdict={
            "summary": "Caddy's debug lines about which upstream answered.",
            "cause": "Debug logging is on.",
            "next_step": "Turn debug logging off, or leave it ignored.",
            "model_severity": "ignore",
            "base": "ignore",
            "action": "none",
            "action_reason": "",
        },
    ),
]

# Issues the Docker upgrade on alpha caused, resolved once its window ended.
_FALLOUT = [
    ("photos", "error: connect ECONNREFUSED <ip>:5432"),
    (
        "nextcloud",
        "Doctrine\\DBAL\\Exception: An exception occurred in the driver: could not connect",
    ),
    ("jellyfin", "[ERR] Error while connecting to <url>"),
    ("caddy", "dial tcp <ip>:<port>: connect: connection refused"),
]


async def _issues(seed: Seed, scene: Scene, now_ms: int) -> None:
    for spec in _ISSUES:
        stream_id = scene.streams[spec.stream]
        source = await _source_of(seed, stream_id)
        seen = now_ms - spec.seen_ago_ms
        began = now_ms - spec.began_ago_ms
        values: dict[str, Any] = {
            "kind": spec.kind,
            "key": spec.key or f"log:{spec.title}",
            "level": spec.level,
            "status": spec.status,
            "severity": spec.severity,
            "first_seen_ms": began,
            "last_seen_ms": seen,
            "episode_started_ms": began,
            "count": spec.count,
            "baseline_per_hour": spec.rate,
            "topic": spec.topic,
            "hard_rule": spec.hard_rule,
            "pin": spec.pin,
            "verdict": _VERDICT_BASE | spec.verdict,
            "triaged_ms": began + 2 * MIN,
        }
        issue_id = await seed.issue(source, stream_id, spec.title, **values)
        scene.issues[spec.name] = issue_id
        await _issue_hours(seed, issue_id, began, seen, spec)
        await seed.insert(
            schema.issue_events, issue_id=issue_id, at_ms=began, type="created", detail={}
        )
        if spec.severity == "alert":
            await seed.insert(
                schema.issue_events,
                issue_id=issue_id,
                at_ms=began + 3 * MIN,
                type="alert_sent",
                detail={},
            )
        if spec.sample is not None:
            for slot, at_ms in (("first", began), ("recent", seen)):
                await seed.insert(
                    schema.issue_samples,
                    issue_id=issue_id,
                    at_ms=at_ms,
                    slot=slot,
                    text=spec.sample,
                    context=None,
                )
    await seed.observation(
        scene.sources["delta"],
        None,
        "unreachable",
        title="The host is out of reach",
        status="open",
        severity="alert",
        hard_rule=True,
        first_seen_ms=now_ms - 46 * MIN,
        last_seen_ms=now_ms - MIN,
        episode_started_ms=now_ms - 46 * MIN,
        verdict=_VERDICT_BASE
        | {
            "by": "template",
            "base": "alert",
            "summary": "Panoptes has not reached the agent on delta for 46 minutes.",
            "cause": "The agent did not answer.",
            "next_step": "Check that the host is up and the agent is running.",
        },
    )


async def _source_of(seed: Seed, stream_id: int) -> int:
    async with seed.engine.connect() as conn:
        found = await conn.execute(
            sa.select(schema.streams.c.source_id).where(schema.streams.c.id == stream_id)
        )
    return int(found.scalar_one())


async def _issue_hours(seed: Seed, issue_id: int, began: int, seen: int, spec: _Issue) -> None:
    rows = []
    hour = _hour(began)
    while hour <= seen:
        weight = _busy(spec.name, hour) / 40
        count = max(1, int(spec.rate * weight)) if spec.kind == "log" else 1
        rows.append({"issue_id": issue_id, "hour_ms": hour, "count": count})
        hour += H
    async with seed.engine.begin() as conn:
        await conn.execute(sa.insert(schema.issue_hours), rows)


async def _maintenance(seed: Seed, scene: Scene, now_ms: int) -> None:
    start = now_ms - 3 * H - 40 * MIN
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=start - 2 * MIN,
        end_ms=start + 15 * MIN,
        limit_ms=start + 60 * MIN,
        settled_ms=start + 26 * MIN,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=scene.sources["alpha"],
        kind="docker_upgraded",
        at_ms=start,
        detected_ms=start + MIN,
        detail={"from": "29.0.4", "to": "29.1.0", "containers": "5"},
    )
    for stream, title in _FALLOUT:
        stopped = start + 9 * MIN
        await seed.issue(
            scene.sources["alpha"],
            scene.streams[stream],
            title,
            status="resolved",
            severity="digest",
            first_seen_ms=start + MIN,
            last_seen_ms=stopped,
            episode_started_ms=start + MIN,
            resolved_ms=start + 25 * MIN,
            count=6,
            maintenance_id=window,
            verdict=_VERDICT_BASE
            | {"summary": "Lost its connection while Docker restarted.", "base": "digest"},
        )
