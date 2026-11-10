import argparse
import http.client
import json
import sys
from collections.abc import Sequence

import panoptes
from panoptes.errors import StartupError
from panoptes.ports import port_from_environment
from panoptes.preflight import check_port_free, check_web_dir, prepare_data_dir


def _hub() -> int:
    # Imported here, not at the top, so that the health check, which Docker runs every 30 seconds
    # with a 5 second timeout, does not load the web framework, the database layer, Alembic or the
    # settings library.
    import uvicorn

    from panoptes.api.app import create_app
    from panoptes.config import load_settings
    from panoptes.db.engine import create_engine
    from panoptes.db.migrate import upgrade_to_head

    settings = load_settings()
    if settings.web_dir is not None:
        check_web_dir(settings.web_dir)
    prepare_data_dir(settings.data_dir)
    check_port_free(settings.host, settings.port)
    upgrade_to_head(settings.database_path)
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


def _healthcheck() -> int:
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


def _version() -> int:
    print(panoptes.__version__)
    return 0


_COMMANDS = {"hub": _hub, "healthcheck": _healthcheck, "version": _version}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="panoptes", description="Self-hosted log watcher.")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("hub", help="run the hub: migrate the database and serve the web app")
    commands.add_parser("healthcheck", help="exit 0 if a hub on this machine is healthy")
    commands.add_parser("version", help="print the version")
    arguments = parser.parse_args(argv)
    if arguments.command is None:
        parser.print_usage(sys.stderr)
        return 2
    try:
        return _COMMANDS[arguments.command]()
    except StartupError as error:
        print(f"panoptes: error: {error}", file=sys.stderr)
        return 1
