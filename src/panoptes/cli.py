import argparse
import http.client
import json
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import panoptes
from panoptes.errors import StartupError
from panoptes.ports import port_from_environment
from panoptes.preflight import check_port_free, check_web_dir, prepare_data_dir

# Every heavy import is made inside the command that needs it, so that the health check, which
# Docker runs every 30 seconds with a 5 second timeout, does not load the web framework, the
# database layer, Alembic, the settings library or the pipeline.
if TYPE_CHECKING:
    from panoptes.config import Settings
    from panoptes.pipeline.runner import RunSummary
    from panoptes.store.read import Overview


def _watcher_settings() -> Settings:
    """The settings, read before anything else, and the process no longer root.

    Every command that opens the database drops privileges first, so that its files always belong
    to the one unprivileged user, whoever started the command.
    """
    from panoptes.config import load_settings
    from panoptes.privileges import drop_privileges

    settings = load_settings()
    drop_privileges(socket_path=settings.docker_socket)
    return settings


def _configure_logging(level: str) -> None:
    import logging

    # Uvicorn sets up only its own loggers; without this, Panoptes's would show warnings alone.
    logger = logging.getLogger("panoptes")
    logger.setLevel(level.upper())
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        logger.addHandler(handler)


def _hub(arguments: argparse.Namespace) -> int:
    import uvicorn

    from panoptes.api.app import create_app
    from panoptes.db.engine import create_engine
    from panoptes.db.migrate import upgrade_to_head

    settings = _watcher_settings()
    if settings.web_dir is not None:
        check_web_dir(settings.web_dir)
    prepare_data_dir(settings.data_dir)
    check_port_free(settings.host, settings.port)
    upgrade_to_head(settings.database_path)
    _configure_logging(settings.log_level)
    app = create_app(settings, create_engine(settings.database_path))
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
        # Docker polls the health endpoint every few seconds; logging each poll buries the rest.
        access_log=settings.log_level == "debug",
    )
    return 0


def _run_once(arguments: argparse.Namespace) -> int:
    import asyncio
    from dataclasses import asdict

    from panoptes.db.migrate import upgrade_to_head

    settings = _watcher_settings()
    prepare_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_path)
    summary = asyncio.run(_one_pass(settings))
    if arguments.json:
        print(json.dumps(asdict(summary)))
    else:
        print(_summary_text(summary), end="")
    return 0


async def _one_pass(settings: Settings) -> RunSummary:
    from panoptes.db.engine import create_engine
    from panoptes.pipeline.runner import run_once
    from panoptes.sources.local import close_sources, open_local_sources

    engine = create_engine(settings.database_path)
    try:
        sources = await open_local_sources(engine, settings.docker_host)
        try:
            return await run_once(engine, sources)
        finally:
            await close_sources(sources)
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
    return "".join(f"{_shown(line)}\n" for line in lines)


def _status(arguments: argparse.Namespace) -> int:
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


def _shown(text: str) -> str:
    """Text safe to print on a terminal: names and titles come from containers and their logs."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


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


def _overview_text(overview: Overview, now_ms: int) -> str:
    lines = ["Sources"]
    for source in overview.sources:
        if source.error:
            state = source.error
        elif source.last_ok_ms is not None:
            state = f"read {_age(now_ms, source.last_ok_ms)}"
        else:
            state = "not read yet"
        off = "" if source.enabled else ", turned off"
        lines.append(f"  {source.name} ({source.kind}{off}): {state}")
    if not overview.sources:
        lines.append("  No sources yet.")

    lines += ["", "Streams"]
    for stream in overview.streams:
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
    return "".join(f"{_shown(line)}\n" for line in lines)


def _healthcheck(arguments: argparse.Namespace) -> int:
    port = port_from_environment()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            body = json.loads(response.read())
        finally:
            connection.close()
    except OSError, http.client.HTTPException, ValueError:
        return 1
    healthy = response.status == 200 and isinstance(body, dict) and body.get("status") == "ok"
    return 0 if healthy else 1


def _version(arguments: argparse.Namespace) -> int:
    print(panoptes.__version__)
    return 0


_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "hub": _hub,
    "run-once": _run_once,
    "status": _status,
    "healthcheck": _healthcheck,
    "version": _version,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="panoptes", description="Self-hosted log watcher.")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser(
        "hub", help="run the hub: migrate the database, serve the web app and watch"
    )
    run_once = commands.add_parser("run-once", help="watch once now and print what the run found")
    status = commands.add_parser("status", help="print the sources, streams, last run and issues")
    for command in (run_once, status):
        command.add_argument("--json", action="store_true", help="print one JSON object")
    commands.add_parser("healthcheck", help="exit 0 if a hub on this machine is healthy")
    commands.add_parser("version", help="print the version")
    arguments = parser.parse_args(argv)
    if arguments.command is None:
        parser.print_usage(sys.stderr)
        return 2
    try:
        return _COMMANDS[arguments.command](arguments)
    except StartupError as error:
        print(f"panoptes: error: {error}", file=sys.stderr)
        return 1
