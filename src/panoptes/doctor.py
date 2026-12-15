"""`panoptes doctor`: what is wrong with this hub, and what to do about it.

Every check only reads. The database is opened through SQLite's read-only mode, nothing is sent
to a channel or a monitor, and the model is asked only for its list of models, which is free.
"""

import asyncio
import contextlib
import logging
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.api.headers import LOOPBACK, allowed_hosts, host_name
from panoptes.auth.proxy import proxy_secret, proxy_settings
from panoptes.backup import backup_dir, list_backups
from panoptes.config import Settings
from panoptes.crypto import (
    KEY_FILE,
    KEY_MISMATCH,
    SecretBox,
    SecretUnreadable,
    derive_key,
    key_matches,
    load_secret_key,
)
from panoptes.db.engine import create_engine
from panoptes.db.migrate import head_revision, known_revisions, newer_database, stored_revision
from panoptes.display import shown
from panoptes.errors import StartupError
from panoptes.model.base import ProviderError, error_sentence
from panoptes.model.factory import build_provider
from panoptes.model.spend import Gate, cap_micro, digest_gate, triage_gate
from panoptes.model.status import GATE_SENTENCES, NO_MODEL
from panoptes.notify.addresses import check_url
from panoptes.notify.heartbeat import SENTENCES as HEARTBEAT_SENTENCES
from panoptes.notify.webpush import Subscription
from panoptes.sources import local
from panoptes.sources.base import Source, SourceUnreachable
from panoptes.store import pipeline as store
from panoptes.store import vitals as figures
from panoptes.store.heartbeat import SECRET as HEARTBEAT_SECRET
from panoptes.store.heartbeat import read_state
from panoptes.store.model import get_model_settings
from panoptes.store.notify import SERVER_KEY, WEBPUSH, channel_url, list_channels
from panoptes.store.oauth_clients import list_registered, registration_open
from panoptes.store.secrets import has_secret
from panoptes.store.settings import get_pipeline_settings

type Status = Literal["ok", "warn", "fail"]

logger = logging.getLogger(__name__)

SOURCE_TIMEOUT_S = 20.0
NIGHTLY_STALE_MS = 36 * 3_600_000
KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB
FREE_FLOOR = 256 * MIB
FREE_WARN = GIB
DATABASE_WARN = 2 * GIB
HEARTBEAT_GRACE_MS = 10 * 60_000

# The hub's own figures are held against its own last week, which a hub younger than this has not
# had: one day to compare and the seven before it.
VITALS_HISTORY_MS = (figures.BASELINE_DAYS + 1) * figures.DAY_MS
# Issues begun in a day warn past this many times the median day, and never under the floor, so
# that a quiet hub's ten after its usual two is no alarm. Three times is past what a day of
# upgrades makes on a small setup, which mostly brings back issues already known.
RATE_MULTIPLE = 3
RATE_FLOOR = 50
# A week of verdicts in which this share or more were `ignore` means the model is mostly being
# shown noise: fingerprints that split one line into many issues, or rules that leak. Fewer than
# `VERDICTS_MIN` verdicts are too few to tell from chance.
VERDICT_DAYS = 7
VERDICTS_MIN = 20
IGNORE_SHARE = 0.7
# Calls in a day warn past this many times the median day, never under the floor: a busy pass
# of the default 25 groups, eight times over, is still an ordinary day.
CALLS_MULTIPLE = 3
CALLS_FLOOR = 200
# A month as a cap is counted against, at its longest, for what a day's rate would come to.
MONTH_DAYS = 31
# A pass sends at most `triage_max_groups` (25 by default) and runs every few minutes, so this
# many waiting, or one waiting this long, means triage is not keeping up or not running.
BACKLOG_COUNT = 100
BACKLOG_AGE_MS = 6 * 3_600_000
# A host that gained more streams in a week than it had before, and at least this many, is
# making containers of passing names (one-off jobs, a name with a random part), each a new
# stream whose every line is new; a deploy that recreates containers keeps their names.
CHURN_DAYS = 7
CHURN_FLOOR = 10

# The source's own sentence says what is wrong and, where known, what to do.
_SOURCE_FIX = "Open it on the Hosts page to test it or change how it is reached."
_MODEL_PAGE = "in Settings, Model providers"
_CHANNEL_FIX = "Enter its address again in Settings, Notifications."


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    summary: str
    fix: str | None = None


async def run_checks(settings: Settings, *, now_ms: int) -> list[Check]:
    database_path = settings.database_path
    checks = [_data_directory(settings.data_dir), _database(database_path)]
    database_ready = checks[-1].status == "ok"
    key, box = _secret_key(settings)
    watched: list[Check] = []
    if box is not None and database_ready:
        engine = create_engine(database_path, read_only=True)
        # Stands until the comparison has answered, so that a read that fails is not an ok.
        key = Check(
            "secret key", "warn", "Loaded, but not compared: the database could not be read."
        )
        try:
            key, usable = await _compare_key(engine, box, settings)
            if usable:
                watched = await _watched(engine, box, settings, now_ms)
        except SQLAlchemyError as error:
            watched = [
                Check(
                    "reading the database",
                    "fail",
                    f"The database could not be read ({type(error).__name__}).",
                    "Check that it is a Panoptes database and that no other process holds it "
                    "locked, then run doctor again.",
                )
            ]
        finally:
            await engine.dispose()
    elif box is not None:
        key = Check("secret key", "warn", "Loaded, but not compared: the database is not ready.")
    checks += [
        key,
        _sign_in(settings),
        _addresses(settings),
        _backups(database_path, now_ms),
        *watched,
    ]
    size = _database_bytes(database_path)
    checks.append(_free_space(settings.data_dir, size))
    if database_path.exists():
        checks.append(_database_size(size))
    return checks


# The checks list sources and ask the model for its models, so a hub probes at most this often
# however many programs ask.
PROBE_EVERY_MS = 300_000


# In place of the checks when making them failed, so that the next callers wait the same while.
PROBE_FAILED = Check(
    "doctor", "fail", "The checks could not be made.", "Look in the hub's log for why."
)


class DoctorSnapshot:
    """The doctor's checks for the hub's own use, made at most once in `PROBE_EVERY_MS`: callers
    that arrive while the checks are being made wait for them rather than make their own, and a
    caller that goes away leaves them to finish for the next."""

    def __init__(self, probe: Callable[[int], Awaitable[list[Check]]]) -> None:
        self._probe = probe
        self._lock = asyncio.Lock()
        self._checks: list[Check] = []
        self._made_ms: int | None = None
        self._making: asyncio.Task[tuple[list[Check], int]] | None = None

    async def checks(self, now_ms: int) -> tuple[list[Check], int]:
        """The checks and when they were made."""
        async with self._lock:
            made = self._made_ms
            if made is not None and 0 <= now_ms - made < PROBE_EVERY_MS:
                return list(self._checks), made
            if self._making is None:
                self._making = asyncio.create_task(self._make(now_ms))
            making = self._making
        # Shielded, so that a caller cancelled while waiting does not cancel the checks.
        checks, made_ms = await asyncio.shield(making)
        return list(checks), made_ms

    async def _make(self, now_ms: int) -> tuple[list[Check], int]:
        try:
            checks = await self._probe(now_ms)
        except Exception:
            logger.exception("The doctor's checks could not be made.")
            checks = [PROBE_FAILED]
        finally:
            self._making = None
        # Kept even when they failed, so that a probe that fails does not run for every caller.
        self._checks, self._made_ms = checks, now_ms
        return checks, now_ms


def render(checks: Sequence[Check]) -> str:
    width = max((len(shown(check.name)) for check in checks), default=0)
    lines = []
    for check in checks:
        lines.append(f"{check.status:<4}  {shown(check.name):<{width}}  {shown(check.summary)}")
        if check.fix is not None:
            lines.append(f"      {shown(check.fix)}")
    return "".join(f"{line}\n" for line in lines)


def as_json(checks: Sequence[Check]) -> dict[str, object]:
    return {
        "ok": all(check.status != "fail" for check in checks),
        "checks": [asdict(check) for check in checks],
    }


def exit_code(checks: Sequence[Check]) -> int:
    return 1 if any(check.status == "fail" for check in checks) else 0


def _data_directory(data_dir: Path) -> Check:
    name = "data directory"
    user = os.getuid()
    if not data_dir.is_dir():
        return Check(
            name,
            "fail",
            f"{data_dir} is not a directory.",
            f"Mount the data volume there, writable by user {user}.",
        )
    try:
        # Permission bits lie on bind mounts and network file systems, so write something.
        with tempfile.TemporaryFile(dir=data_dir):
            pass
    except OSError as error:
        return Check(
            name,
            "fail",
            f"User {user} cannot write to {data_dir} ({error.strerror or type(error).__name__}).",
            "Mount a volume this user can write to.",
        )
    return Check(name, "ok", f"User {user} can write to {data_dir}.")


def _database(database_path: Path) -> Check:
    name = "database"
    if not database_path.exists():
        return Check(
            name,
            "fail",
            f"There is no database at {database_path}.",
            "Start the hub once to make it.",
        )
    try:
        stored = stored_revision(database_path)
    except sqlite3.Error:
        stored = None
    head = head_revision()
    if stored is None:
        return Check(
            name,
            "fail",
            f"{database_path} could not be read as a Panoptes database.",
            "Check that it is a Panoptes database, or restore a copy (see docs/backups.md).",
        )
    if stored == head:
        return Check(name, "ok", f"At schema revision {head}.")
    if stored in known_revisions():
        return Check(
            name,
            "fail",
            f"At schema revision {stored}; this Panoptes's newest is {head}.",
            "Start the hub to upgrade it.",
        )
    return Check(
        name,
        "fail",
        f"At schema revision {stored}, which this Panoptes does not know.",
        newer_database(database_path, stored, head),
    )


def _secret_key(settings: Settings) -> tuple[Check, SecretBox | None]:
    name = "secret key"
    path = settings.data_dir / KEY_FILE
    if settings.secret_key is not None:
        return Check(name, "ok", "From PANOPTES_SECRET_KEY."), SecretBox(
            derive_key(settings.secret_key.get_secret_value())
        )
    # Loading a key that is not there would make one, which is the hub's to do.
    if not path.exists():
        return Check(
            name,
            "fail",
            f"PANOPTES_SECRET_KEY is not set and there is no {path}.",
            "Set PANOPTES_SECRET_KEY, or restore secret.key, to the key the database's secrets "
            "were sealed with. A hub that has never started makes one itself.",
        ), None
    try:
        key = load_secret_key(settings)
    except (StartupError, OSError) as error:
        fix = str(error) if isinstance(error, StartupError) else "Check its owner and permissions."
        return Check(name, "fail", f"The key at {path} could not be read.", fix), None
    return Check(name, "ok", f"From {path}."), SecretBox(key)


async def _compare_key(
    engine: AsyncEngine, box: SecretBox, settings: Settings
) -> tuple[Check, bool]:
    name = "secret key"
    where = (
        "PANOPTES_SECRET_KEY"
        if settings.secret_key is not None
        else str(settings.data_dir / KEY_FILE)
    )
    async with engine.connect() as conn:
        matches = await key_matches(conn, box)
    if matches is None:
        return Check(
            name,
            "warn",
            "The hub has not yet checked this key.",
            "Start the hub, which checks it and remembers it.",
        ), True
    if not matches:
        return Check(
            name, "fail", "The database's secrets were sealed with another key.", KEY_MISMATCH
        ), False
    return Check(name, "ok", f"From {where}; it opens the database's secrets."), True


def _sign_in(settings: Settings) -> Check:
    name = "sign-in"
    proxy, problem = proxy_settings(settings)
    if problem is not None:
        return Check(
            name,
            "fail",
            problem,
            "Set PANOPTES_PROXY_USER_HEADER, PANOPTES_PROXY_SECRET (32 characters or more) and "
            "PANOPTES_TRUSTED_PROXIES together, or leave the first two unset.",
        )
    if proxy is None and proxy_secret(settings) is not None:
        return Check(
            name, "ok", "Sign-in through a proxy is off; forwarded headers need the proxy's secret."
        )
    if proxy is None:
        return Check(name, "ok", "Sign-in through a proxy is off.")
    return Check(name, "ok", f"Sign-in through a proxy is on, reading {proxy.header}.")


def _addresses(settings: Settings) -> Check:
    """The public listener and the addresses OAuth names. The addresses are the owner's own and
    are never repeated, since a program's `doctor` reads this too."""
    name = "addresses"
    port = settings.public_port
    if port is not None and not settings.trusted_proxies:
        return Check(
            name,
            "warn",
            f"The public listener is set to open on port {port}, but PANOPTES_TRUSTED_PROXIES is "
            "empty, so every connector seems to come from the proxy's address and shares one "
            "lockout.",
            "Set PANOPTES_TRUSTED_PROXIES to your reverse proxy's address and restart the hub, so "
            "that each connector's own address is seen; connectors are then allowed in Settings, "
            "Access.",
        )
    if port is None and settings.public_url is not None:
        return Check(
            name,
            "warn",
            "PANOPTES_PUBLIC_URL is set, but PANOPTES_PUBLIC_PORT is not, so there is no public "
            "listener for it to name.",
            "Set PANOPTES_PUBLIC_PORT to a free port and point your reverse proxy at it, or leave "
            "PANOPTES_PUBLIC_URL unset.",
        )
    hosts = allowed_hosts(settings.allowed_hosts)
    if (
        settings.lan_url is not None
        and hosts
        and _host_of(settings.lan_url) not in hosts | LOOPBACK
    ):
        return Check(
            name,
            "warn",
            "The host of PANOPTES_LAN_URL is not in PANOPTES_ALLOWED_HOSTS, so the hub's own port "
            "refuses requests made to it.",
            "Add that host to PANOPTES_ALLOWED_HOSTS, or correct PANOPTES_LAN_URL.",
        )
    if port is not None:
        summary = (
            f"The public listener is set to open on port {port}, offering OAuth at "
            "PANOPTES_PUBLIC_URL"
        )
        if settings.lan_url is not None:
            summary += ", and on the hub's own port at PANOPTES_LAN_URL"
        return Check(name, "ok", f"{summary}.")
    if settings.lan_url is not None:
        return Check(
            name,
            "ok",
            "No public listener; OAuth is offered on the hub's own port, at PANOPTES_LAN_URL.",
        )
    return Check(
        name, "ok", "No public listener; programs reach the hub on its own port with tokens."
    )


def _host_of(origin: str) -> str:
    return host_name(origin.split("://", 1)[1])


def _backups(database_path: Path, now_ms: int) -> Check:
    name = "backups"
    found = list_backups(database_path)
    nightly = [backup for backup in found if backup.kind == "nightly"]
    premigrate = len(found) - len(nightly)
    counts = f"{len(nightly)} nightly and {premigrate} before an upgrade"
    fix = (
        "The hub copies the database each night at 03:30 in the digest's time zone. Look in its "
        f"log for why the copy failed, and check that {backup_dir(database_path)} can be "
        "written to and has room."
    )
    if not nightly:
        return Check(name, "warn", f"No nightly copy yet; {counts}.", fix)
    age = now_ms - nightly[0].made_ms
    summary = f"The latest nightly copy is {_age(age)} old; {counts}."
    if age > NIGHTLY_STALE_MS:
        return Check(name, "warn", summary, fix)
    return Check(name, "ok", summary)


async def _watched(
    engine: AsyncEngine, box: SecretBox, settings: Settings, now_ms: int
) -> list[Check]:
    checks = await _sources(engine, box, settings)
    async with engine.connect() as conn:
        gates = (await triage_gate(conn, box, now_ms), await digest_gate(conn, box, now_ms))
    checks += await _models(gates)
    async with engine.connect() as conn:
        checks += await _channels(conn, box)
        checks.append(await _heartbeat(conn, now_ms))
        checks.append(await _registration(conn))
        checks += await vitals(conn, now_ms, triage_off=_off(gates[0]))
    return checks


def _off(gate: Gate) -> bool:
    # Off by the owner's choice, or a dry run: in either nothing is waiting to be judged.
    return not gate.available and (
        gate.reason == "dry_run" or (gate.reason == "no_provider" and gate.preset is None)
    )


async def vitals(conn: AsyncConnection, now_ms: int, *, triage_off: bool) -> list[Check]:
    """The hub's own figures against their usual range. Each only warns: a figure out of its
    range says where to look, not that something is broken."""
    young = await figures.history_ms(conn, now_ms) < VITALS_HISTORY_MS
    return [
        await _issue_rate(conn, now_ms, young=young),
        await _ignore_verdicts(conn, now_ms),
        await _model_use(conn, now_ms, young=young),
        await _backlog(conn, now_ms, triage_off=triage_off),
        await _churn(conn, now_ms),
    ]


_TOO_YOUNG = "The hub is too young for a week to compare with"


def _median(value: float) -> str:
    return f"{value:g}"


def _plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


async def _issue_rate(conn: AsyncConnection, now_ms: int, *, young: bool) -> Check:
    name = "issue rate"
    daily = await figures.issues_begun(conn, now_ms)
    if young:
        return Check(
            name, "ok", f"{_TOO_YOUNG}; {_plural(daily.last, 'issue')} began in the last 24 hours."
        )
    summary = (
        f"{_plural(daily.last, 'issue')} began in the last 24 hours; on the median day of the "
        f"week before, {_median(daily.median)} did."
    )
    if daily.last >= RATE_FLOOR and daily.last > RATE_MULTIPLE * daily.median:
        return Check(
            name,
            "warn",
            summary,
            "Look on the Issues page for the host or stream they come from: an upgrade explains a "
            "day, but a rise that lasts needs an ignore rule in Tuning, or a higher level for a "
            "line to become an issue in Settings, Watching.",
        )
    return Check(name, "ok", summary)


async def _ignore_verdicts(conn: AsyncConnection, now_ms: int) -> Check:
    name = "ignore verdicts"
    total, ignored = await figures.verdicts(conn, now_ms, VERDICT_DAYS)
    if total < VERDICTS_MIN:
        return Check(
            name,
            "ok",
            f"{_plural(total, 'verdict')} in the last {VERDICT_DAYS} days, too few to judge.",
        )
    share = ignored / total
    summary = (
        f"{ignored} of the last {VERDICT_DAYS} days' {total} verdicts ({round(share * 100)} %) "
        "were ignore."
    )
    if share >= IGNORE_SHARE:
        return Check(
            name,
            "warn",
            summary,
            "The model is mostly shown noise. Accept the suggestions to ignore it in Tuning, add "
            "ignore rules there, or send it less in Settings, Volume and privacy.",
        )
    return Check(name, "ok", summary)


def _dollars(micro: int) -> str:
    return f"${micro / 1_000_000:,.2f}"


async def _model_use(conn: AsyncConnection, now_ms: int, *, young: bool) -> Check:
    name = "model use"
    use = await figures.model_use(conn, now_ms)
    settings = await get_model_settings(conn)
    calls = use.calls
    if young:
        summary = f"{_TOO_YOUNG}; {_plural(calls.last, 'call')} in the last 24 hours."
    else:
        summary = (
            f"{_plural(calls.last, 'call')} in the last 24 hours; on the median day of the week "
            f"before, {_median(calls.median)}."
        )
    over = []
    cap = cap_micro(settings)
    if cap is not None and use.cost_micro * MONTH_DAYS > cap:
        over.append(
            f"At the last day's rate a month would cost {_dollars(use.cost_micro * MONTH_DAYS)}, "
            f"past the cap of {_dollars(cap)}."
        )
    tokens_cap = settings.monthly_token_cap
    if tokens_cap is not None and use.tokens * MONTH_DAYS > tokens_cap:
        over.append(
            f"At the last day's rate a month would use {use.tokens * MONTH_DAYS:,} tokens, past "
            f"the cap of {tokens_cap:,}."
        )
    risen = not young and calls.last >= CALLS_FLOOR and calls.last > CALLS_MULTIPLE * calls.median
    if over or risen:
        return Check(
            name,
            "warn",
            " ".join([summary, *over]),
            "See what the calls were for in Settings, Spending, and send the model less in "
            "Settings, Volume and privacy if the rise is not one you expect.",
        )
    return Check(name, "ok", summary)


async def _backlog(conn: AsyncConnection, now_ms: int, *, triage_off: bool) -> Check:
    name = "triage backlog"
    waiting = await figures.backlog(conn)
    waits = f"{_plural(waiting.count, 'issue')} {'waits' if waiting.count == 1 else 'wait'}"
    if triage_off:
        return Check(name, "ok", f"Triage is off; {waits} for a verdict.")
    if waiting.oldest_ms is None:
        return Check(name, "ok", "No issue waits for a verdict.")
    age_ms = now_ms - waiting.oldest_ms
    summary = f"{waits} for a verdict; the oldest has waited {_age(age_ms)}."
    if waiting.count >= BACKLOG_COUNT or age_ms > BACKLOG_AGE_MS:
        return Check(
            name,
            "warn",
            summary,
            "Check the model's check above and that passes are running; if they are, let a pass "
            "send more groups in Settings, Volume and privacy.",
        )
    return Check(name, "ok", summary)


async def _churn(conn: AsyncConnection, now_ms: int) -> Check:
    name = "stream churn"
    hosts = await figures.churn(conn, now_ms, CHURN_DAYS)
    over = [host for host in hosts if host.new >= CHURN_FLOOR and host.new > host.older]
    if not over:
        found = sum(host.new for host in hosts)
        return Check(name, "ok", f"{_plural(found, 'new stream')} in the last {CHURN_DAYS} days.")
    summary = " ".join(
        f"{host.source}: {_plural(host.new, 'new stream')} in the last {CHURN_DAYS} days, beside "
        f"{host.older} older."
        for host in over
    )
    return Check(
        name,
        "warn",
        summary,
        "Containers whose names change with each run make a new stream each time. Ignore the "
        "ones that say nothing with a rule in Tuning, and let a gone container be forgotten "
        "sooner in Settings, Watching.",
    )


async def _registration(conn: AsyncConnection) -> Check:
    # A warning while on, since then anyone who reaches the hub can register clients and fill
    # its places; the owner turns it on only while connecting such a client.
    name = "registration"
    if not await registration_open(conn):
        return Check(name, "ok", "Clients cannot register themselves.")
    held = len(await list_registered(conn))
    return Check(
        name,
        "warn",
        f"Clients may register themselves; {held} are registered.",
        "Turn registration off in Settings, Access, once the client you are connecting has "
        "signed in; turning it off ends nothing you allowed.",
    )


async def _sources(engine: AsyncEngine, box: SecretBox, settings: Settings) -> list[Check]:
    opened = await local.open_sources(engine, box, settings.docker_host, create_local=False)
    try:
        async with engine.connect() as conn:
            enabled = await store.enabled_sources(conn, opened)
        return list(
            await asyncio.gather(
                *(_source(f"source {source.name}", opened[source.id]) for source in enabled)
            )
        )
    finally:
        await local.close_sources(opened)


async def _source(name: str, source: Source) -> Check:
    try:
        # The same listing a pass starts with, and nothing more.
        async with asyncio.timeout(SOURCE_TIMEOUT_S):
            streams = await source.list_streams()
    except TimeoutError:
        return Check(
            name, "fail", f"It did not answer within {SOURCE_TIMEOUT_S:g} seconds.", _SOURCE_FIX
        )
    except SourceUnreachable as error:
        return Check(name, "fail", str(error), _SOURCE_FIX)
    except Exception as error:
        # Only the type: the message could quote an address or a token.
        logger.warning("A source could not be listed (%s).", type(error).__name__)
        return Check(name, "fail", "It could not be read.", _SOURCE_FIX)
    count = len(streams)
    return Check(name, "ok", f"{count} stream{'' if count == 1 else 's'} listed.")


async def _models(gates: tuple[Gate, Gate]) -> list[Check]:
    jobs = ("triage", "digest")
    shared: dict[tuple[object, ...], list[int]] = {}
    for index, gate in enumerate(gates):
        shared.setdefault(_provider_of(gate), []).append(index)
    checks = []
    for indexes in shared.values():
        name = "model " + " and ".join(jobs[index] for index in indexes)
        checks.append(await _model(name, gates[indexes[0]]))
    return checks


def _provider_of(gate: Gate) -> tuple[object, ...]:
    preset = None if gate.preset is None else gate.preset.id
    address = None
    if gate.job is not None and gate.preset is not None:
        address = gate.job.base_url or gate.preset.base_url
    # The key is the preset's, so the same preset at the same address is the same check.
    return (gate.available, gate.reason, preset, address)


async def _model(name: str, gate: Gate) -> Check:
    if not gate.available:
        if gate.reason == "dry_run":
            return Check(name, "ok", "Dry run.")
        if gate.reason == "no_provider":
            if gate.preset is None:
                return Check(name, "ok", "Off.")
            return Check(name, "warn", NO_MODEL, f"Choose a model {_MODEL_PAGE}.")
        if gate.reason == "unreadable_key":
            return Check(
                name,
                "fail",
                "The model provider's key cannot be opened with this hub's secret key.",
                f"Enter the key again {_MODEL_PAGE}.",
            )
        if gate.reason == "capped":
            return Check(
                name,
                "warn",
                GATE_SENTENCES["capped"],
                "Raise the cap in Settings, Spending if the month should go on.",
            )
        reason = gate.reason or "no_provider"
        return Check(name, "warn", GATE_SENTENCES[reason], f"Change it {_MODEL_PAGE}.")
    if gate.preset is None or gate.job is None:
        # An open gate always has both; this keeps the type checker sure of it.
        return Check(name, "warn", NO_MODEL, f"Choose a model {_MODEL_PAGE}.")
    try:
        provider = build_provider(gate.preset, gate.job, gate.key)
    except ValueError:
        return Check(
            name,
            "fail",
            "The model provider needs an address for this job.",
            f"Enter it {_MODEL_PAGE}.",
        )
    try:
        await provider.check()
    except ProviderError as error:
        return _model_failure(name, error)
    finally:
        await provider.aclose()
    return Check(name, "ok", f"{gate.preset.name} answered with its models.")


def _model_failure(name: str, error: ProviderError) -> Check:
    if error.status == 404:
        # An OpenAI-compatible server need not serve `/models`; the address may well be right.
        return Check(
            name,
            "warn",
            "The model provider does not list its models, so the key could not be checked.",
            f"Check the model provider's address {_MODEL_PAGE} if the jobs fail too.",
        )
    summary = error_sentence(error.kind)
    if error.kind == "auth":
        return Check(name, "fail", summary, f"Enter the model provider's key again {_MODEL_PAGE}.")
    if error.kind == "rate_limited":
        return Check(name, "warn", summary, "Run doctor again in a few minutes.")
    return Check(
        name,
        "fail",
        summary,
        f"Check the model provider's address {_MODEL_PAGE}, and that the hub can reach it.",
    )


async def _channels(conn: AsyncConnection, box: SecretBox) -> list[Check]:
    checks = []
    for channel in await list_channels(conn):
        if not channel.enabled:
            continue
        name = f"channel {channel.name}"
        try:
            url = await channel_url(conn, box, channel.id)
        except SecretUnreadable:
            checks.append(
                Check(
                    name,
                    "fail",
                    "Its address cannot be opened with this hub's secret key.",
                    _CHANNEL_FIX,
                )
            )
            continue
        if url is None:
            checks.append(Check(name, "fail", "No address is stored for it.", _CHANNEL_FIX))
            continue
        if channel.kind == WEBPUSH:
            checks.append(await _browser(conn, name, url))
            continue
        # Apprise only reads the address here; nothing is sent.
        problem = await asyncio.to_thread(check_url, url)
        if problem is not None:
            checks.append(Check(name, "fail", problem, _CHANNEL_FIX))
        else:
            checks.append(Check(name, "ok", "Its address can be used. Nothing was sent."))
    return checks


_BROWSER_FIX = (
    "Remove it in Settings, Notifications, then turn notifications on again on that device."
)


async def _browser(conn: AsyncConnection, name: str, stored: str) -> Check:
    if Subscription.read(stored) is None:
        return Check(
            name, "fail", "What the browser gave when it subscribed cannot be read.", _BROWSER_FIX
        )
    if not await has_secret(conn, SERVER_KEY):
        # Deleted by reset-2fa when it could not be opened: the browser's subscription was made
        # for the key that is gone.
        return Check(name, "fail", "The key its subscription was made for is gone.", _BROWSER_FIX)
    return Check(
        name, "ok", "Subscribed; alerts go to it through its push service. Nothing was sent."
    )


async def _heartbeat(conn: AsyncConnection, now_ms: int) -> Check:
    name = "heartbeat"
    if not await has_secret(conn, HEARTBEAT_SECRET):
        # Without one, nothing outside the hub notices it stop, which no alert of its own can say.
        return Check(
            name,
            "warn",
            "Not set, so nothing would notice if the hub stopped.",
            "Give an outside monitor's address in Settings, Heartbeat.",
        )
    state = await read_state(conn)
    interval_ms = (await get_pipeline_settings(conn)).interval_seconds * 1000
    if state.last_ms is None:
        return Check(
            name,
            "warn",
            "No ping has been sent yet.",
            "The hub pings after each pass while it is healthy; start it if it is not running.",
        )
    age = _age(now_ms - state.last_ms)
    if state.ok is False:
        problem = HEARTBEAT_SENTENCES.get(state.problem or "", "It failed.")
        return Check(
            name,
            "warn",
            f"The last ping, {age} ago, failed. {problem}",
            "Check the monitor, and its address in Settings, Heartbeat.",
        )
    if now_ms - state.last_ms > 2 * interval_ms + HEARTBEAT_GRACE_MS:
        return Check(
            name,
            "warn",
            f"The last ping was {age} ago.",
            "The hub pings only after a pass while its notifier and digest are working; check "
            "that it is running and look in its log.",
        )
    return Check(name, "ok", f"The last ping was answered {age} ago.")


def _database_bytes(database_path: Path) -> int:
    total = 0
    for path in (database_path, database_path.with_name(database_path.name + "-wal")):
        with contextlib.suppress(OSError):
            total += path.stat().st_size
    return total


def _free_space(data_dir: Path, database_bytes: int) -> Check:
    name = "free space"
    try:
        free = shutil.disk_usage(data_dir).free
    except OSError:
        return Check(name, "warn", f"The free space under {data_dir} could not be measured.")
    summary = f"{_size(free)} free under {data_dir}."
    fix = (
        "Free some space on the data volume: each nightly copy, and the copy made before an "
        "upgrade, needs about the database's size."
    )
    if free < max(2 * database_bytes, FREE_FLOOR):
        return Check(name, "fail", summary, fix)
    if free < FREE_WARN:
        return Check(name, "warn", summary, fix)
    return Check(name, "ok", summary)


def _database_size(database_bytes: int) -> Check:
    summary = f"{_size(database_bytes)}."
    if database_bytes > DATABASE_WARN:
        return Check(
            "database size",
            "warn",
            summary,
            "Shorten how long runs, resolved issues and digests are kept in Settings, "
            "Watching, so that housekeeping keeps less.",
        )
    return Check("database size", "ok", summary)


def _age(ms: int) -> str:
    minutes = max(ms, 0) // 60_000
    if minutes < 90:
        return f"{minutes} min"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h"
    return f"{hours // 24} d"


def _size(count: int) -> str:
    if count >= GIB:
        return f"{count / GIB:.1f} GiB"
    if count >= MIB:
        return f"{count / MIB:.1f} MiB"
    return f"{count / KIB:.0f} KiB"
