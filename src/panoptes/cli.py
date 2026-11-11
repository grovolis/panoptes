import sys
from collections.abc import Sequence

from panoptes.errors import StartupError
from panoptes.ports import port_from_environment

# Docker runs the health check every 30 seconds with a 5 second timeout, and under emulation
# Python runs it a hundred times slower, so this module imports as little as it can: the health
# check and the version need neither argparse nor HTTP libraries, and every other command's code
# lives in panoptes.commands, imported when it runs.
_HEALTH_REQUEST = b"GET /api/health HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n"
_MAX_REPLY = 64 * 1024


def _healthcheck() -> int:
    import json
    import socket

    port = port_from_environment()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as connection:
            connection.sendall(_HEALTH_REQUEST)
            reply = b""
            # HTTP/1.0, so the hub closes the connection after its reply.
            while len(reply) <= _MAX_REPLY and (chunk := connection.recv(_MAX_REPLY)):
                reply += chunk
        head, _, body = reply.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].split()
        healthy = len(status) >= 2 and status[1] == b"200"
        parsed = json.loads(body) if healthy else None
    except OSError, ValueError:
        return 1
    return 0 if isinstance(parsed, dict) and parsed.get("status") == "ok" else 1


def _version() -> int:
    import panoptes

    print(panoptes.__version__)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        if arguments == ["healthcheck"]:
            return _healthcheck()
        if arguments == ["version"]:
            return _version()
        return _parsed(arguments)
    except StartupError as error:
        print(f"panoptes: error: {error}", file=sys.stderr)
        return 1


def _parsed(argv: list[str]) -> int:
    import argparse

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
    if arguments.command == "healthcheck":
        return _healthcheck()
    if arguments.command == "version":
        return _version()

    from panoptes import commands as run

    chosen = {"hub": run.hub, "run-once": run.run_once_command, "status": run.status}
    return chosen[arguments.command](arguments)
