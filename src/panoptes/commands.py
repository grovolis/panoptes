"""The commands that open the database: the hub, run-once, status, doctor, the two recovery
commands, restoring a copy, and the configuration's export and import.

Imported only when one of them runs, so that the health check stays light; within each, the
heavy modules are imported inside the function that needs them.
"""

import argparse
import json
import os
import sys
import time
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from panoptes.display import shown
from panoptes.errors import StartupError
from panoptes.preflight import bind_port, check_port_free, check_web_dir, prepare_data_dir

if TYPE_CHECKING:
    from panoptes.config import Settings
    from panoptes.crypto import SecretBox
    from panoptes.pipeline.runner import RunSummary
    from panoptes.rebuild.document import Document
    from panoptes.rebuild.export import ExportSummary
    from panoptes.rebuild.restore import Need, RestoreSummary
    from panoptes.store.read import Overview
    from panoptes.triage.dryrun import DryRunReport


def _watcher_settings() -> Settings:
    """The settings, read before anything else, and the process no longer root.

    Every command that opens the database drops privileges first, so that its files always belong
    to the one unprivileged user, whoever started the command.
    """
    from panoptes.config import load_settings
    from panoptes.preflight import keep_files_private
    from panoptes.privileges import drop_privileges

    settings = load_settings()
    drop_privileges(socket_path=settings.docker_socket)
    keep_files_private()
    return settings


def _open_database(settings: Settings, *, check: bool = True) -> SecretBox:
    """Bring the database up to date under the secret key, and refuse a key its secrets were not
    sealed with. Every command that writes to the database opens it this way, once the data
    directory is known to be usable."""
    import asyncio

    from panoptes.crypto import SecretBox, load_secret_key
    from panoptes.db.migrate import upgrade_to_head

    key = load_secret_key(settings)
    # Migrating runs before the check, which lives in the schema the migrations make, so a later
    # migration that seals or opens data must check the key itself before it touches any.
    upgrade_to_head(settings.database_path, key)
    box = SecretBox(key)
    if check:
        asyncio.run(_check_key(settings, box))
    return box


async def _check_key(settings: Settings, box: SecretBox) -> None:
    from panoptes.crypto import check_key
    from panoptes.db.engine import create_engine

    engine = create_engine(settings.database_path)
    try:
        async with engine.begin() as conn:
            await check_key(conn, box)
    finally:
        await engine.dispose()


def _configure_logging(level: str) -> None:
    import logging

    # Uvicorn sets up only its own loggers; without this, Panoptes's would show warnings alone.
    logger = logging.getLogger("panoptes")
    logger.setLevel(level.upper())
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        logger.addHandler(handler)


def hub(arguments: argparse.Namespace) -> int:
    import uvicorn

    from panoptes.api.app import create_app
    from panoptes.db.engine import create_engine

    settings = _watcher_settings()
    if settings.web_dir is not None:
        check_web_dir(settings.web_dir)
    prepare_data_dir(settings.data_dir)
    # Taken before anything else touches the database, and held until the server returns.
    lock = _hub_lock(settings)
    public_socket = None
    try:
        _refuse_half_restored(settings)
        check_port_free(settings.host, settings.port)
        if settings.public_port is not None:
            # Bound now, so that a taken port stops the hub before it migrates anything; it is not
            # listened on until the hub has started, so nothing connects before then.
            public_socket = bind_port(settings.host, settings.public_port, "PANOPTES_PUBLIC_PORT")
        box = _open_database(settings)
        _configure_logging(settings.log_level)
        app = create_app(settings, create_engine(settings.database_path), box=box)
        if public_socket is None:
            uvicorn.run(app, **server_options(settings))
        else:
            from panoptes import serving
            from panoptes.api.public_app import create_public_app

            public = create_public_app(app.state, settings)
            serving.run_both(app, public, settings, public_socket)
    finally:
        if public_socket is not None:
            public_socket.close()
        if lock is not None:
            os.close(lock)
    return 0


def _hub_lock(settings: Settings) -> int | None:
    from panoptes.preflight import LockHeld, take_hub_lock

    try:
        return take_hub_lock(settings.data_dir)
    except LockHeld:
        raise StartupError(
            f"Another hub is already running on {settings.data_dir}. Stop it first, or give this "
            "one a data directory of its own."
        ) from None
    except OSError as error:
        # A file system that keeps no locks, as some network mounts: the hub still runs, and the
        # owner learns that restore cannot see it.
        reason = (error.strerror or type(error).__name__).lower()
        print(
            f"panoptes: warning: {settings.data_dir} cannot be locked ({reason}), so "
            "panoptes restore cannot tell that this hub is running; stop the hub before "
            "restoring a copy.",
            file=sys.stderr,
        )
        return None


def _refuse_half_restored(settings: Settings) -> None:
    from panoptes.restore import INCOMING

    # Started now, the hub could find no database and make an empty one in its place.
    if (settings.data_dir / INCOMING).exists():
        raise StartupError(
            f"A restore was cut short, and left {settings.data_dir / INCOMING} behind. Run "
            "panoptes restore again with the copy you chose, before starting the hub."
        )


def server_options(settings: Settings) -> dict[str, Any]:
    """What the hub passes to Uvicorn besides the app."""
    return {
        "host": settings.host,
        "port": settings.port,
        "log_level": settings.log_level,
        # Docker polls the health endpoint every few seconds; logging each poll buries the rest.
        "access_log": settings.log_level == "debug",
        # The hub reads the forwarded headers itself (`api/forwarded.py`), so that it keeps the
        # connection's own address beside the client's; Uvicorn's version would overwrite it.
        "proxy_headers": False,
    }


def public_server_options(settings: Settings) -> dict[str, Any]:
    """What the public listener passes to Uvicorn besides the app: the hub's own, on its port,
    without a lifespan, since the hub's runs everything once for both."""
    return {
        **server_options(settings),
        "port": settings.public_port,
        "lifespan": "off",
        # The hub's own shutdown waits for this one's, so a connection that never finishes is
        # cut after a while rather than holding the database open.
        "timeout_graceful_shutdown": 10,
    }


def run_once_command(arguments: argparse.Namespace) -> int:
    import asyncio
    from dataclasses import asdict

    settings = _watcher_settings()
    prepare_data_dir(settings.data_dir)
    box = _open_database(settings)
    report = None
    if arguments.dry_run:
        from panoptes.triage.dryrun import DryRunReport

        report = DryRunReport()
    summary = asyncio.run(_one_pass(settings, box, report))
    # A pass that did not run, as when another holds the lease, has nothing to report.
    ran = summary.run_id is not None
    if arguments.json:
        found = asdict(summary)
        if report is not None:
            found["dry_run"] = report.as_json() if ran else None
        print(json.dumps(found))
    else:
        if report is not None and ran:
            print(report.text())
        print(_summary_text(summary), end="")
    # A pass that did not happen, or was not recorded, is not a success for a script to build on.
    return 0 if summary.run_id is not None else 1


async def _one_pass(
    settings: Settings, box: SecretBox, report: DryRunReport | None = None
) -> RunSummary:
    from panoptes.db.engine import create_engine
    from panoptes.notify.courier import deliver_due
    from panoptes.notify.notices import report_failures
    from panoptes.sources.local import LocalRuns, close_sources, open_sources

    engine = create_engine(settings.database_path)
    started_ms = time.time_ns() // 1_000_000
    try:
        sources = await open_sources(engine, box, settings.docker_host)
        try:
            # A dry run for this pass alone: the stored setting stays as the owner left it.
            summary = await LocalRuns(box, report, dry_run=report is not None)(engine, sources)
        finally:
            await close_sources(sources)
        # Whatever is due, the pass's own notifications among it, since there may be no hub to
        # send them; a hub sending at the same time never sends the same delivery. A dry run
        # forced for this pass takes only what the pass made, and leaves older deliveries for
        # the hub to send as the stored setting says.
        await deliver_due(
            engine,
            box,
            time.time_ns() // 1_000_000,
            dry_run=True if report is not None else None,
            report=report.notification if report is not None else None,
            created_from_ms=started_ms if report is not None else None,
            on_failed=report_failures(engine, lambda: time.time_ns() // 1_000_000),
            relay=settings.push_relay,
        )
        return summary
    finally:
        await engine.dispose()


def _summary_text(summary: RunSummary) -> str:
    seconds = (summary.finished_ms - summary.started_ms) / 1000
    if summary.run_id is None:
        lines = ["This run was not recorded."]
    else:
        lines = [f"Run {summary.run_id} took {seconds:.1f} s."]
    lines += [
        f"  events read        {summary.events_read}",
        f"  candidates         {summary.candidates}",
        f"  patterns           {summary.patterns}",
        f"  known or ignored   {summary.known_or_ignored}",
        f"  new issues         {summary.new_issues}",
        f"  streams cut short  {summary.truncated_streams}",
    ]
    lines += _problems(list(summary.errors))
    return "".join(f"{shown(line)}\n" for line in lines)


def status(arguments: argparse.Namespace) -> int:
    import asyncio
    from dataclasses import asdict

    settings = _watcher_settings()
    database = settings.database_path
    if not database.is_file():
        raise StartupError(f"There is no database at {database} yet; start the hub first.")
    now_ms = time.time_ns() // 1_000_000
    overview = asyncio.run(_read_overview(settings, now_ms))
    if arguments.json:
        print(json.dumps(asdict(overview)))
    else:
        print(_overview_text(overview, now_ms), end="")
    return 0


def doctor(arguments: argparse.Namespace) -> int:
    import asyncio

    from panoptes.doctor import as_json, exit_code, render, run_checks

    # Never _open_database: doctor reads the database as it finds it, and migrates nothing.
    settings = _watcher_settings()
    checks = asyncio.run(run_checks(settings, now_ms=time.time_ns() // 1_000_000))
    if arguments.json:
        print(json.dumps(as_json(checks)))
    else:
        print(render(checks), end="")
    return exit_code(checks)


def export_config(arguments: argparse.Namespace) -> int:
    import asyncio

    from panoptes.rebuild.document import DocumentRefused
    from panoptes.rebuild.export import summary_text

    # Never _open_database: the file is written from the database as it is, and nothing here
    # migrates it or opens a secret.
    settings = _watcher_settings()
    database = settings.database_path
    if not database.is_file():
        raise StartupError(f"There is no database at {database} yet; start the hub first.")
    try:
        text, summary = asyncio.run(_export(settings, datetime.now(UTC).date()))
    except DocumentRefused as refused:
        print(refused.problems[0].sentence, file=sys.stderr)
        return 1
    # The file alone on standard output, so that it can be redirected into a file.
    print(text, end="")
    print(summary_text(summary), file=sys.stderr)
    return 0


async def _export(settings: Settings, today: date) -> tuple[str, ExportSummary]:
    from sqlalchemy.exc import SQLAlchemyError

    import panoptes
    from panoptes.db.engine import create_engine
    from panoptes.rebuild.export import export_document, export_text

    engine = create_engine(settings.database_path, read_only=True)
    try:
        async with engine.connect() as conn:
            document, summary = await export_document(conn)
    except SQLAlchemyError as error:
        raise StartupError(
            f"The database at {settings.database_path} could not be read "
            f"({error.__class__.__name__}); start the hub once so that it is brought up to date."
        ) from None
    finally:
        await engine.dispose()
    return export_text(document, exported=today, version=panoptes.__version__), summary


def import_config(arguments: argparse.Namespace) -> int:
    import asyncio
    from pathlib import Path

    from panoptes.rebuild.document import (
        ALREADY_IN_USE,
        MAX_FILE_BYTES,
        NOT_A_CONFIGURATION,
        TOO_LARGE_FILE,
        DocumentRefused,
        Problem,
        read_document,
    )
    from panoptes.rebuild.restore import NotFresh, needs_text, summary_text

    def refused_file(sentence: str) -> DocumentRefused:
        return DocumentRefused((Problem("file", sentence),))

    # No longer root before the file is read, so that it is read as the hub's own user would.
    settings = _watcher_settings()
    path = Path(arguments.file)
    try:
        # The size first, so that a huge file is never read whole.
        if path.stat().st_size > MAX_FILE_BYTES:
            raise refused_file(TOO_LARGE_FILE)
        with path.open("rb") as file:
            raw = file.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise refused_file(TOO_LARGE_FILE)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise refused_file(NOT_A_CONFIGURATION) from None
        document = read_document(text)
    except OSError as error:
        reason = error.__class__.__name__
        print(f"{shown(str(path))} could not be read ({reason}).", file=sys.stderr)
        return 1
    except DocumentRefused as refused:
        for problem in refused.problems:
            print(f"{problem.place}: {problem.sentence}", file=sys.stderr)
        return 1

    prepare_data_dir(settings.data_dir)
    box = _open_database(settings)
    try:
        summary, found = asyncio.run(_import(settings, box, document))
    except NotFresh:
        print(ALREADY_IN_USE, file=sys.stderr)
        return 1
    except DocumentRefused as refused:
        for problem in refused.problems:
            print(f"{problem.place}: {problem.sentence}", file=sys.stderr)
        return 1
    print(summary_text(summary))
    line = needs_text(found)
    if line is not None:
        print(line)
    return 0


async def _import(
    settings: Settings, box: SecretBox, document: Document
) -> tuple[RestoreSummary, list[Need]]:
    from panoptes.db.engine import create_engine
    from panoptes.rebuild.restore import needs, restore

    engine = create_engine(settings.database_path)
    try:
        # One transaction: a refusal part of the way writes nothing.
        async with engine.connect() as conn, conn.begin():
            summary = await restore(conn, box, document, time.time_ns() // 1_000_000)
        async with engine.connect() as conn:
            found = await needs(conn)
    finally:
        await engine.dispose()
    return summary, found


async def _read_overview(settings: Settings, now_ms: int) -> Overview:
    from sqlalchemy.exc import SQLAlchemyError

    from panoptes.db.engine import create_engine
    from panoptes.store.read import read_status

    engine = create_engine(settings.database_path, read_only=True)
    try:
        async with engine.connect() as conn:
            return await read_status(conn, now_ms)
    except SQLAlchemyError as error:
        raise StartupError(
            f"The database at {settings.database_path} could not be read "
            f"({error.__class__.__name__}); start the hub once so that it is brought up to date."
        ) from None
    finally:
        await engine.dispose()


def _age(now_ms: int, then_ms: int) -> str:
    seconds = max(now_ms - then_ms, 0) // 1000
    if seconds < 90:
        return f"{seconds} s ago"
    if seconds < 90 * 60:
        return f"{seconds // 60} min ago"
    if seconds < 48 * 3600:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} d ago"


def _when(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


def _problems(errors: list[str]) -> list[str]:
    return ["  Problems:", *(f"    - {error}" for error in errors)] if errors else []


# A kind of source in the words the web app's headings and tags use for it.
_KIND_NAMES = {
    "docker_local": "Docker",
    "docker_agent": "Docker",
    "home_assistant": "Home Assistant",
}


def _overview_text(overview: Overview, now_ms: int) -> str:
    from panoptes.store.read import GONE

    lines = ["Sources"]
    for source in overview.sources:
        if source.error:
            state = source.error
        elif source.last_ok_ms is not None:
            state = f"read {_age(now_ms, source.last_ok_ms)}"
        else:
            state = "not read yet"
        off = "" if source.enabled else ", turned off"
        lines.append(f"  {source.name} ({_KIND_NAMES.get(source.kind, source.kind)}{off}): {state}")
    if not overview.sources:
        lines.append("  No sources yet.")

    lines += ["", "Streams"]
    # A gone container has nothing left to report, and a host that runs one-off jobs has many.
    listed = [stream for stream in overview.streams if stream.state != GONE]
    for stream in listed:
        if stream.no_logs:
            logs = stream.no_logs
        elif stream.last_event_ms is None:
            logs = "no events yet"
        else:
            logs = (
                f"{stream.events_last_hour} events in the last hour, last event "
                f"{_age(now_ms, stream.last_event_ms)}"
            )
        lines.append(f"  {stream.source} / {stream.key}: {stream.state}; {logs}")
        if stream.error:
            lines.append(f"    {stream.error}")
    if len(listed) < len(overview.streams):
        lines.append(f"  {len(overview.streams) - len(listed)} gone and not listed.")
    if not overview.streams:
        lines.append("  No streams yet.")

    lines += ["", "Last run"]
    run = overview.last_run
    if run is None:
        lines.append("  No run has finished yet.")
    else:
        took = (
            ""
            if run.finished_ms is None
            else f", took {(run.finished_ms - run.started_ms) / 1000:.1f} s"
        )
        lines += [
            f"  Run {run.id} started {_when(run.started_ms)}{took}",
            f"  events read {run.events_read}, candidates {run.candidates}, patterns "
            f"{run.patterns}, known or ignored {run.known_or_ignored}, new issues "
            f"{run.new_issues}, streams cut short {run.truncated_streams}",
            *_problems(run.errors),
        ]

    lines += ["", "Open issues"]
    for issue in overview.issues:
        where = issue.source if issue.stream is None else f"{issue.source} / {issue.stream}"
        lines += [
            f"  [{issue.status}] {where}: {issue.title}",
            f"    {issue.count} time{'' if issue.count == 1 else 's'}, first seen "
            f"{_when(issue.first_seen_ms)}, last seen "
            f"{_when(issue.last_seen_ms)}",
        ]
    if not overview.issues:
        lines.append("  No open issues.")
    return "".join(f"{shown(line)}\n" for line in lines)


def restore(arguments: argparse.Namespace) -> int:
    from panoptes.restore import restore_copy

    # Never _open_database: a copy made before an upgrade is put back as it is, so that the
    # version it was made with can run it again.
    settings = _watcher_settings()
    prepare_data_dir(settings.data_dir)
    restored = restore_copy(settings, arguments.copy, now_ms=time.time_ns() // 1_000_000)
    lines = [f"Restored {restored.copy}."]
    if restored.aside is not None:
        lines.append(
            f"The database it replaced is in {restored.aside}; delete that folder once the hub "
            "works."
        )
    if restored.grants_ended:
        many = restored.grants_ended != 1
        lines.append(
            f"The {restored.grants_ended} grant{'s' if many else ''} for programs it held "
            f"{'are' if many else 'is'} ended; make new tokens in Settings, Access."
        )
    lines.append("Start the hub with the secret key the copy was made under.")
    print("".join(f"{shown(line)}\n" for line in lines), end="")
    return 0


def reset_password(arguments: argparse.Namespace) -> int:
    import asyncio

    settings = _watcher_settings()
    prepare_data_dir(settings.data_dir)
    _open_database(settings)
    asyncio.run(_reset_password(settings, from_stdin=arguments.stdin))
    print("Password changed. Every session has been signed out and every grant for programs ended.")
    return 0


async def _reset_password(settings: Settings, *, from_stdin: bool) -> None:
    from panoptes.db.engine import create_engine
    from panoptes.recovery import owner_name, reset_password

    engine = create_engine(settings.database_path)
    try:
        # Before anyone types a password for nothing.
        await owner_name(engine)
        password = _new_password(from_stdin)
        await reset_password(
            engine, password, now_ms=time.time_ns() // 1_000_000, data_dir=settings.data_dir
        )
    finally:
        await engine.dispose()


def _new_password(from_stdin: bool) -> str:
    import getpass

    if from_stdin:
        # Only the line's own end goes: a space at either end of a passphrase is part of it.
        return sys.stdin.readline().removesuffix("\n").removesuffix("\r")
    try:
        password = getpass.getpass("New password: ")
        again = getpass.getpass("Again: ")
    except EOFError, KeyboardInterrupt:
        raise StartupError("No password was entered. Nothing has been changed.") from None
    if again != password:
        raise StartupError("The two passwords differ.")
    return password


def reset_2fa(arguments: argparse.Namespace) -> int:
    import asyncio

    # The secret and the codes are printed, and a pipe could be logged.
    if not sys.stdin.isatty():
        raise StartupError(
            "Run this in a terminal: docker compose exec -it panoptes panoptes reset-2fa"
        )
    settings = _watcher_settings()
    # The way back from a lost or changed key, so the only command that skips the check.
    prepare_data_dir(settings.data_dir)
    box = _open_database(settings, check=False)
    asyncio.run(_reset_2fa(settings, box))
    return 0


_CODE_ATTEMPTS = 3


async def _reset_2fa(settings: Settings, box: SecretBox) -> None:
    import segno

    from panoptes.auth.totp import new_secret, provisioning_uri
    from panoptes.db.engine import create_engine
    from panoptes.recovery import WrongCode, owner_name, reset_second_factor

    engine = create_engine(settings.database_path)
    try:
        username = await owner_name(engine)
        # Made once and shown once: a wrong code is a typing slip, not a reason for another secret.
        secret = new_secret()
        uri = provisioning_uri(secret, username)
        print("Scan this with your authenticator app, or enter the secret by hand.\n")
        segno.make(uri, error="m").terminal(compact=True)
        print(f"\nSecret: {secret}\nURI: {uri}\n")
        for _ in range(_CODE_ATTEMPTS):
            code = _typed("Code from your authenticator: ")
            try:
                codes = await reset_second_factor(
                    engine,
                    box,
                    secret,
                    code,
                    now_ms=time.time_ns() // 1_000_000,
                    data_dir=settings.data_dir,
                )
            except WrongCode as wrong:
                print(wrong, file=sys.stderr)
                continue
            print(
                "\nAuthenticator replaced. Every passkey has been removed, every session signed "
                "out and every grant for programs ended.\n\nThese are your new recovery codes. "
                "Keep them somewhere safe; each works once.\n"
            )
            print("\n".join(codes))
            return
        raise StartupError("Three wrong codes in a row. Nothing has been changed.")
    finally:
        await engine.dispose()


def _typed(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError, KeyboardInterrupt:
        raise StartupError("No code was entered. Nothing has been changed.") from None
