class StartupError(Exception):
    """A problem the user must fix before the hub can start.

    The message is a single plain sentence, printed as is by the command line.
    """
