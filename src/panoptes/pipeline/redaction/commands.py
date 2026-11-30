"""Passwords on logged command lines: the flags of a few named tools, and `--password x`.

A short flag means something else in another program (`docker run -u 1000:1000`, `nginx -p
/etc/nginx`), so the short flags apply only to the arguments of the tool they belong to: from
its name to the next tool, the next shell operator or the end of the line. The arguments are
read as a shell would split them, or as a logged argument list (`['mysql', '-px']`) writes
them, so a quoted value with spaces is one value.
"""

import re

from panoptes.pipeline.redaction.text import (
    BLANK,
    BLANKS,
    REDACTED,
    WORD,
    Edit,
    apply,
    end_of,
    is_blank,
    is_marked,
    lower_ascii,
    quote_at,
    skip_blanks,
)
from panoptes.pipeline.redaction.values import (
    after_quoted,
    and_what_it_names,
    begins_a_credential,
    starts_a_pair,
)
from panoptes.pipeline.redaction.words import (
    COUNT,
    IF_RANDOM,
    NOT_SENSITIVE,
    classify,
    is_null,
    looks_random,
)

_AFTER_COLON, _WHOLE = range(2)
_USER = {"-u": _AFTER_COLON, "--user": _AFTER_COLON}
_LOWER_P = {"-p": _WHOLE}
_UPPER_P = {"-P": _WHOLE}
# What each tool calls its password. `user:password` keeps the user.
_TOOL_FLAGS: dict[str, dict[str, int]] = {
    "curl": {**_USER, "-U": _AFTER_COLON, "--proxy-user": _AFTER_COLON},
    "redis-cli": {"-a": _WHOLE},
    "sshpass": _LOWER_P,
    **dict.fromkeys(("mosquitto_pub", "mosquitto_sub", "mosquitto_rr"), _UPPER_P),
    **dict.fromkeys(
        ("mysql", "mysqldump", "mysqladmin", "mysqlcheck", "mariadb", "mariadb-dump"), _LOWER_P
    ),
    **dict.fromkeys(("mongo", "mongosh", "mongodump", "mongorestore"), _LOWER_P),
    **dict.fromkeys(("docker login", "podman login"), _LOWER_P),
    "sqlcmd": _UPPER_P,
}
# Only curl's short flags are combined in practice (`curl -su user:password`).
_CLUSTERED = frozenset({"curl"})
_NAMES = "|".join(
    re.escape(name).replace(r"\ ", rf"{BLANK}++")
    for name in sorted(_TOOL_FLAGS, key=len, reverse=True)
)
# The name may be the last part of a path (`/usr/bin/mysql`, `./curl`, `C:\tools\curl.exe`). The
# path is read once, from the token's start, and possessively, so a path that does not end in a
# tool fails at once. The lookahead bounds the name, so that `curl-config` and `mysql.sock` are
# not tools; the secret is in a later argument and is not what this pattern matches.
_TOOL = re.compile(
    rf"(?<![\w./\\-])(?:[A-Za-z]:)?(?:[\w.-]*+[/\\])*+({_NAMES})(?:\.exe)?(?![\w.-])", re.ASCII
)
# One argument, as a shell splits them: bare text and quoted strings with no blank between.
_QUOTED_PIECE = r"\"(?:[^\"\\\n]|\\.)*+\"?|'[^'\n]*+'?"
_ARGUMENT = re.compile(rf"(?:[^{BLANKS}\n\"']++|{_QUOTED_PIECE})++")
_QUOTED_ARGUMENT = re.compile(_QUOTED_PIECE)
# What follows a quoted argument in a logged argument list (`['mysql', '-px']`).
_LIST_PUNCTUATION = (",", "]", ")")
# What separates arguments: blanks, or the comma of a logged argument list, which stands
# between two quoted arguments.
_GAP = re.compile(rf"(?<=[\"']){BLANK}*+,{BLANK}*+(?=[\"'])|{BLANK}++")
_OPERATORS = frozenset({"&&", "||", "|", ";", "&"})
# The pieces of an argument, for finding a shell operator that is not inside quotes.
_PIECE = re.compile(rf"(?P<operator>&&|\|\||[;|&])|[^{BLANKS}\n\"';|&]++|{_QUOTED_PIECE}")
_OPENING = re.compile(r"[($`{!]*+")
_LETTERS = re.compile(r"-[A-Za-z]++", re.ASCII)
_USER_AND_COLON = re.compile(r"[A-Za-z0-9._@%+-]++:", re.ASCII)
_LONG_OPTION = re.compile(r"--[A-Za-z]", re.ASCII)


def _flag_of(word: str, tool: str, flags: dict[str, int]) -> tuple[int, int] | None:
    """Whether a word is a password flag: its mode, and where its value starts within the word.

    A value that starts at the end of the word is the next argument.
    """
    mode = flags.get(word)
    if mode is not None:
        return mode, len(word)
    for flag, mode in flags.items():
        attached = flag + "=" if flag.startswith("--") else flag
        if len(word) > len(attached) and word.startswith(attached):
            return mode, len(attached)
    if tool in _CLUSTERED and _LETTERS.fullmatch(word):
        mode = flags.get("-" + word[-1])
        if mode is not None:
            return mode, len(word)
    return None


def _secret_edit(text: str, start: int, end: int, mode: int) -> Edit | None:
    """Redact the value `text[start:end]`: all of it, or what follows the user's colon.

    The user is kept only where it is a plain name with a password after it. Without a
    password the user may itself be a key (`-u <key>:`), and anything else before the colon
    (a quote, a separator, a marker) is text that a later rule may read differently, which
    would make a second pass differ from the first.
    """
    if mode == _AFTER_COLON:
        user = _USER_AND_COLON.match(text, start, end)
        if user is not None and user.end() < end:
            start = user.end()
    if start == end or is_marked(text[start:end]):
        return None
    return Edit(start, end, REDACTED)


def _argument_span(text: str, argument: re.Match[str]) -> tuple[int, int]:
    """Where an argument starts and ends.

    It is the whole run up to the next blank, except in a logged argument list, where a quoted
    string ends at its quote and the list's punctuation follows it.
    """
    quoted = _QUOTED_ARGUMENT.match(text, argument.start())
    if quoted is not None and text.startswith(_LIST_PUNCTUATION, quoted.end()):
        return quoted.span()
    return argument.span()


def _command_end(text: str, start: int, end: int) -> tuple[int, int] | None:
    """Where a shell operator written without blanks ends the command inside an argument.

    `mysql -px&&curl -u a:b` is two commands. An operator ends the first where it ends the
    argument or where a tool's name follows it directly; anywhere else the character is taken
    as part of the argument, since a URL holds `&` and a password may hold any of them, and
    cutting a secret short is worse than reading one command as longer than it is.
    """
    position = start
    while position < end and (piece := _PIECE.match(text, position, end)) is not None:
        position = piece.end()
        if piece.lastgroup != "operator":
            continue
        # A subshell, a group or a negation may open between the operator and the tool.
        name = min(end_of(_OPENING, text, position), end)
        if position == end or _TOOL.match(text, name + len(quote_at(text, name))):
            return piece.start(), position
    return None


def _tool_edits(text: str, tool: re.Match[str]) -> tuple[int, list[Edit]]:
    """Redact the password flags among a tool's arguments.

    The arguments end at a shell operator, with or without blanks around it, at the end of the
    line, or at an argument that is itself the name of a tool. Also returns where to look for
    the next tool.
    """
    name = " ".join(tool.group(1).split())
    flags = _TOOL_FLAGS.get(name, {})
    edits: list[Edit] = []
    position = tool.end()
    if quote_at(text, position):
        position += 1  # the quote that closes a quoted path
    pending: int | None = None  # the mode of a flag whose value is the next argument
    valued: int | None = None  # the mode of the flag whose value the last argument was
    while (gap := _GAP.match(text, position)) is not None:
        argument = _ARGUMENT.match(text, gap.end())
        if argument is None or argument.group() in _OPERATORS:
            break
        start, end = _argument_span(text, argument)
        position = end
        cut = _command_end(text, start, end)
        if cut is not None:
            end, position = cut
            if start == end:
                break
        if end - start > 1 and text[start] in "\"'" and text[end - 1] == text[start]:
            # Quoted as a whole: the flag or the value is what is inside the quotes.
            start, end = start + 1, end - 1
        if _TOOL.fullmatch(text, start, end) is not None:
            position = argument.start()
            break
        edit = None
        if valued is not None and cut is None and text[start:end] in ("=", ":"):
            # `-p 'token' = 'x'`: the value was a key, and what its separator gives is a value
            # too, so it goes as the flag's own did.
            pending, valued = valued, None
            continue
        valued = None
        if pending is not None and not _LONG_OPTION.match(text, start):
            valued = pending
            edit, pending = _secret_edit(text, start, end, pending), None
        else:
            flag = _flag_of(text[start:end], name, flags)
            if flag is None:
                pending = None
            elif start + flag[1] == end:
                pending = flag[0]
            else:
                edit = _secret_edit(text, start + flag[1], end, flag[0])
                # `-password x`: to the tool a flag with `assword` glued on, to a reader a
                # sensitive flag and its value. Both go, unless what follows is a construct of
                # its own (`-ppassword password 'new'` changes a password, read by its rule).
                following = skip_blanks(text, end)
                glued = (
                    lower_ascii(text[start:end]) in _GLUED_FLAGS
                    and not text.startswith("-", following)
                    and not starts_a_pair(text, following)
                    and not begins_a_credential(text, following, end_of(WORD, text, following))
                )
                pending = flag[0] if glued else None
        if edit is not None:
            edits.append(edit)
            if is_blank(text[edit.end : edit.end + 1]):
                # The value may end in a key (`-px,token: y`), whose value is not an argument.
                resume, named = and_what_it_names(
                    text,
                    edit.start,
                    (edit.end, []),
                    lambda line, start, end: _ends_arguments(line[start:end], name, flags),
                )
                edits += named
                position = max(position, resume)
        if cut is not None:
            break
    return position, edits


# The words that are both a tool's `-p` with a value glued on and a sensitive flag of their own.
_GLUED_FLAGS = frozenset(("-password", "-passwd", "-pass"))


def _ends_arguments(word: str, tool: str, flags: dict[str, int]) -> bool:
    """Whether a word is one of the tool's own password flags, or the name of the next tool."""
    return _flag_of(word, tool, flags) is not None or _TOOL.fullmatch(word) is not None


def redact_tool_flags(text: str) -> str:
    edits: list[Edit] = []
    position = 0
    while (tool := _TOOL.search(text, position)) is not None:
        position, found = _tool_edits(text, tool)
        edits += found
    return apply(text, edits)


# A flag on a logged command line followed by its value, as in `--password x`. The value may
# start with a dash (`--password -x9F`), but a long option after it is the next flag.
# `--password=x` is a pair like any other.
_FLAG = re.compile(
    rf"(?<![^{BLANKS}\n])(-{{1,2}}[A-Za-z][\w.-]*+)({BLANK}++)"
    rf"(\"(?:[^\"\\\n]|\\.)*+\"?|'(?:[^'\\\n]|\\.)*+'?|(?!--[A-Za-z])[^{BLANKS}\n\"'][^{BLANKS}\n]*+)",
    re.ASCII,
)


def _flag(found: re.Match[str]) -> Edit | None:
    name, value = found.group(1, 3)
    key = classify(name)
    quote = value[0] if value[0] in "\"'" else ""
    closing = quote if quote and len(value) > 1 and value.endswith(quote) else ""
    start, end = found.start(3) + len(quote), found.end(3) - len(closing)
    content = value[len(quote) : len(value) - len(closing)]
    if key.kind == NOT_SENSITIVE or not content or is_marked(content) or is_null(content):
        return None
    if key.kind == IF_RANDOM and REDACTED not in content and not looks_random(content):
        return None
    if key.counts and COUNT.fullmatch(content):
        return None
    return Edit(start, end, REDACTED)


def redact_flags(text: str) -> str:
    edits: list[Edit] = []
    position = 0
    while (found := _FLAG.search(text, position)) is not None:
        edit = _flag(found)
        if edit is None:
            # In `--verbose --password x` the value of the first flag is the second flag.
            position = found.end(1)
            continue
        end, found_edits = found.end(), [edit]
        if text[end - 1] in "\"'" and end > edit.end:
            # What runs on from a closing quote is part of the value.
            end, trailing = after_quoted(text, end)
            found_edits += trailing
        position, found_edits = and_what_it_names(text, edit.start, (end, found_edits))
        edits += found_edits
    return apply(text, edits)
