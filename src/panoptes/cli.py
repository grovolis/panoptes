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
# The whole check, connection and reply together, inside Docker's own five seconds.
HEALTH_DEADLINE_SECONDS = 3.0


def _healthcheck() -> int:
    import json
    import socket
    import time

    port = port_from_environment()
    deadline = time.monotonic() + HEALTH_DEADLINE_SECONDS

    def left() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=left()) as connection:
            connection.sendall(_HEALTH_REQUEST)
            reply = b""
            # HTTP/1.0, so the hub closes the connection after its reply.
            while len(reply) <= _MAX_REPLY:
                connection.settimeout(left())
                chunk = connection.recv(_MAX_REPLY)
                if not chunk:
                    break
                reply += chunk
        head, _, body = reply.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].split()
        code = status[1].decode("ascii", "replace") if len(status) >= 2 else ""
        code = code if code.isdigit() and len(code) == 3 else "none"
        parsed = json.loads(body) if code == "200" else None
    except TimeoutError:
        return _unhealthy(f"no reply within {HEALTH_DEADLINE_SECONDS:g} seconds")
    except OSError as error:
        return _unhealthy(f"no connection to port {port}: {error.strerror or type(error).__name__}")
    except ValueError, RecursionError:
        return _unhealthy("a reply that is not the hub's")
    if not isinstance(parsed, dict):
        return _unhealthy(
            f"HTTP status {code}" if code != "200" else "a reply that is not the hub's"
        )
    if parsed.get("status") != "ok":
        return _unhealthy("the hub reports a problem")
    return 0


def _healthcheck_agent() -> int:
    """Whether an agent on this machine completes a TLS handshake.

    The agent's certificate is its own and the check holds no token, so the handshake is not
    verified, and nothing is sent over it: no request, no token, no data.
    """
    import socket
    import ssl
    import time

    from panoptes.agent.protocol import AGENT_PORT

    port = port_from_environment("PANOPTES_AGENT_PORT", AGENT_PORT)
    deadline = time.monotonic() + HEALTH_DEADLINE_SECONDS

    def left() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=left()) as connection:
            connection.settimeout(left())
            try:
                with context.wrap_socket(connection):
                    pass
            except TimeoutError:
                raise
            except OSError:
                return _unhealthy(f"no TLS handshake on port {port}")
    except TimeoutError:
        return _unhealthy(f"no handshake within {HEALTH_DEADLINE_SECONDS:g} seconds")
    except OSError as error:
        return _unhealthy(f"no connection to port {port}: {error.strerror or type(error).__name__}")
    return 0


def _agent() -> int:
    import os

    from panoptes.agent.serve import run_agent

    return run_agent(os.environ)


def _unhealthy(reason: str) -> int:
    print(f"panoptes: unhealthy: {reason}", file=sys.stderr)
    return 1


def _version() -> int:
    import panoptes

    print(panoptes.__version__)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        if arguments == ["healthcheck"]:
            return _healthcheck()
        if arguments == ["healthcheck", "agent"]:
            return _healthcheck_agent()
        if arguments == ["agent"]:
            return _agent()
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
    run_once.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be sent to the model instead of sending it, for this run only",
    )
    status = commands.add_parser("status", help="print the sources, streams, last run and issues")
    doctor = commands.add_parser(
        "doctor",
        help="say what is wrong with the hub and how to fix it, reading only",
    )
    for command in (run_once, status, doctor):
        command.add_argument("--json", action="store_true", help="print one JSON object")
    reset_password = commands.add_parser(
        "reset-password", help="choose a new password, for an owner who has lost theirs"
    )
    reset_password.add_argument(
        "--stdin", action="store_true", help="read the new password from one line of standard input"
    )
    commands.add_parser(
        "reset-2fa", help="set up a new authenticator, for an owner who has lost theirs"
    )
    restore = commands.add_parser(
        "restore",
        help="put a copy of the database back, with the hub stopped, ending every grant",
    )
    restore.add_argument("copy", help="the copy, or the name of one in the data's backups folder")
    commands.add_parser(
        "export-config",
        help="print this hub's configuration as a file that holds no secret",
    )
    import_config = commands.add_parser(
        "import-config",
        help="restore a configuration file into a hub that is not set up yet",
    )
    import_config.add_argument("file", help="the file export-config wrote")
    commands.add_parser(
        "agent", help="relay this host's Docker reads to a hub, over TLS and behind its token"
    )
    healthcheck = commands.add_parser(
        "healthcheck", help="exit 0 if a hub (or with agent, an agent) on this machine is healthy"
    )
    healthcheck.add_argument("which", nargs="?", choices=["agent"], help=argparse.SUPPRESS)
    commands.add_parser("version", help="print the version")
    arguments = parser.parse_args(argv)
    if arguments.command is None:
        parser.print_usage(sys.stderr)
        return 2
    if arguments.command == "healthcheck":
        return _healthcheck_agent() if arguments.which == "agent" else _healthcheck()
    if arguments.command == "agent":
        return _agent()
    if arguments.command == "version":
        return _version()

    from panoptes import commands as run

    chosen = {
        "hub": run.hub,
        "run-once": run.run_once_command,
        "status": run.status,
        "doctor": run.doctor,
        "reset-password": run.reset_password,
        "reset-2fa": run.reset_2fa,
        "restore": run.restore,
        "export-config": run.export_config,
        "import-config": run.import_config,
    }
    return chosen[arguments.command](arguments)
