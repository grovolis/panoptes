import logging
import traceback
from pathlib import Path


class StartupError(Exception):
    """A problem the user must fix before the hub can start.

    The message is a single plain sentence, printed as is by the command line.
    """


def blank_setting(name: str, value: str) -> StartupError:
    # A blank value is almost always a variable left empty in a compose file. For a path it would
    # quietly mean the working directory, which in the image is the root.
    return StartupError(f"{name} must be left unset or given a value (got {value!r}).")


def invalid_setting(name: str, rule: str, value: object) -> StartupError:
    return StartupError(f"{name} must be {rule} (got {value!r}).")


def log_unexpected(
    log: logging.Logger, where: str, exc: BaseException, *, level: int = logging.ERROR
) -> None:
    """Log an unexpected error by its type and the place it happened. Its message is left out:
    it might quote a log line, a model's reply or an address."""
    frames = traceback.extract_tb(exc.__traceback__)
    place = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames))
    log.log(level, "Working on %s failed with %s at %s.", where, type(exc).__name__, place)
