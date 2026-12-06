"""How pan ends: an exit code for each way a command can go, and the error that carries one."""

from typing import Final

OK: Final = 0
# The hub refused, found nothing, or `pan status` found something that needs attention.
REFUSED: Final = 1
# The command line, or the arguments the hub read, were not valid.
USAGE: Final = 2
AUTHENTICATION: Final = 3
UNREACHABLE: Final = 4
# pan itself failed, or this machine kept it from working: a script can tell it from a refusal.
UNEXPECTED: Final = 5

# The hub's refusal codes, by the exit code each ends pan with.
_BY_CODE: Final = {"invalid": USAGE}


def exit_for(code: object) -> int:
    """The exit code for a refusal's code; an unknown or missing one is a refusal too."""
    return _BY_CODE.get(code, REFUSED) if isinstance(code, str) else REFUSED


class PanError(Exception):
    """A command that cannot go on, with the sentence to print and the code to exit with."""

    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
