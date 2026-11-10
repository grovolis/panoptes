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
