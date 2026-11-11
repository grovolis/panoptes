def shown(text: str) -> str:
    """Text safe to print on a terminal or in a log: names and titles come from Docker and from
    logs, and may hold escape sequences."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )
