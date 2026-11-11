"""A value that its own syntax delimits: a quoted string, with or without a prefix, or a container.

Shared by every rule that has found where a secret value starts and has to say where it ends.
"""

import re
from collections.abc import Callable

from panoptes.pipeline.redaction.containers import redact_container
from panoptes.pipeline.redaction.text import (
    BARE_VALUE,
    BLANK,
    KEY_CHARS,
    QUOTES,
    REDACTED,
    WORD,
    Edit,
    end_of,
    is_blank,
    is_marked,
    lower_ascii,
    plain,
    quote_at,
    read_quoted,
    skip_blanks,
)
from panoptes.pipeline.redaction.words import (
    COUNT,
    IF_RANDOM,
    NOT_SENSITIVE,
    classify,
    is_null,
    is_ordinary,
    looks_random,
)

# Where a value ended, and the edits that redact it.
Redaction = tuple[int, list[Edit]]

# What stands before a quoted value without being part of it: a string prefix (`b'x'`) or the
# name of a wrapper (`Some("x")`, `SecretStr('x')`).
# The quote that closes a key, and the separator after it.
_AFTER_QUOTED_KEY = re.compile(rf"\\?[\"'`]{BLANK}*+(?:=>|:=|=(?!=)|:(?![:/])){BLANK}*+")
# A separator with a blank before it, after a key that ends a value: `x,password = y`.
_SPACED_SEPARATOR = re.compile(rf"{BLANK}++(?:=>|:=|=(?!=)|:(?![:/])){BLANK}*+")
# The words after which the next word is a credential, glued to a value as in `x,Bearer y`.
_SCHEMES = ("bearer", "basic")
# A flag as the flag rule reads it with the value after it. No digits: a secret glued to a flag
# (`--passwordX7k2`) is a value.
_FLAG = re.compile(r"-{1,2}[A-Za-z][A-Za-z_.-]*+")
# SMTP `AUTH` and SQL `IDENTIFIED BY` where their rules read them, which a value never is.
_AUTH_HERE = re.compile(
    rf"auth{BLANK}++(?:plain|login|xoauth2|oauthbearer){BLANK}++\S", re.IGNORECASE | re.ASCII
)
_IDENTIFIED_HERE = re.compile(
    rf"identified{BLANK}++(?:with{BLANK}++\w++{BLANK}++)?by{BLANK}++[\"']",
    re.IGNORECASE | re.ASCII,
)
# A scheme word as the key of a pair: `Basic:=`, `bearer=`.
_SCHEME_KEY = re.compile(r"(?:bearer|basic)(?:=>|:=|[:=])", re.IGNORECASE | re.ASCII)
# A separator standing on its own between blanks is never a value: the value comes after it.
_SEPARATORS = frozenset(("=", ":", ":=", "=>"))
_PREFIX = re.compile(r"(?:[bBrRuUfF]{1,2}|[A-Za-z_][\w.:]{0,63}\()(?=[\"'])", re.ASCII)


def after_quoted(text: str, end: int) -> Redaction:
    """Redact what runs on from a closing quote with no break: `"abc"def` is one value."""
    if text.startswith((">", "/>"), end):
        return end, []  # the end of a tag that the string is an attribute of
    bare_end = end_of(BARE_VALUE, text, end)
    if bare_end == end or is_marked(text[end:bare_end]):
        return bare_end, []
    return bare_end, [Edit(end, bare_end, REDACTED)]


def quoted_value(text: str, start: int) -> Redaction:
    """Redact the inside of the quoted string at `start`, unless it is empty or says `null`."""
    quoted = read_quoted(text, start)
    if quoted is None:  # pragma: no cover -- only called where a quote opens
        return start, []
    end, trailing = after_quoted(text, quoted.end)
    content = text[quoted.content_start : quoted.content_end]
    if not content or is_marked(content) or is_null(content):
        return end, trailing
    return end, [Edit(quoted.content_start, quoted.content_end, REDACTED), *trailing]


def _prefixed_value(
    text: str, start: int, prefix_end: int, read: Callable[[str, int], Redaction]
) -> Redaction:
    """A quoted value with a prefix before it: `b'x'`, `Some("x")`.

    The prefix is kept where the string closes and the value ends there. Anywhere else the
    prefix may be the start of a bare value that only happens to touch a quote, so it goes too.
    """
    end, edits = read(text, prefix_end)
    after = text[end : end + 1]
    closed = end > prefix_end + 1 and text[end - 1] in QUOTES
    if text[prefix_end - 1] == "(":
        ends = after == ")"
    else:
        ends = not after or after in ",;)}]\n" or is_blank(after)
    if closed and ends:
        return end, edits
    return end, [Edit(start, prefix_end, REDACTED), *edits]


def delimited_value(
    text: str, start: int, read: Callable[[str, int], Redaction] = quoted_value
) -> Redaction | None:
    """Redact the value at `start` if its own syntax delimits it; nothing if it is bare.

    `read` redacts a quoted string, for the rules that keep part of one.
    """
    if quote_at(text, start):
        return read(text, start)
    prefix = _PREFIX.match(text, start)
    if prefix is not None:
        return _prefixed_value(text, start, prefix.end(), read)
    if text[start : start + 1] in ("{", "[") and not text.startswith(REDACTED, start):
        end, replacement = redact_container(text, start)
        return end, [Edit(start, end, replacement)]
    return None


def separator_at_end(text: str, start: int, end: int) -> int:
    """Where the separator that `text[start:end]` ends in starts, or `end` if there is none."""
    if end - start >= 2 and text[end - 2 : end] in ("=>", ":="):
        return end - 2
    return end - 1 if end > start and text[end - 1] in "=:" else end


def _key_before(text: str, start: int, key_end: int) -> str:
    """The key characters that end at `key_end`, none before `start`."""
    key_start = key_end
    while key_start > start and text[key_start - 1] in KEY_CHARS:
        key_start -= 1
    return text[key_start:key_end]


def _is_sensitive_key(text: str, start: int, key_end: int) -> bool:
    """Whether the key characters that end at `key_end`, none before `start`, name a secret."""
    return classify(_key_before(text, start, key_end)).kind != NOT_SENSITIVE


def _announces_a_value(text: str, start: int, end: int) -> bool:
    """Whether `text[start:end]` ends in a word whose value is the next word, after a blank.

    A scheme word (`x,Bearer y`) or a sensitive flag (`x --password y`): the rule that would
    have read them never sees them, since they are part of a value it has already redacted.
    """
    if not is_blank(text[end : end + 1]):
        return False
    key = _key_before(text, start, end)
    return _ends_in_scheme(key) or (key.startswith("-") and classify(key).kind != NOT_SENSITIVE)


def _ends_in_scheme(key: str) -> bool:
    return lower_ascii(key[-6:]).endswith(_SCHEMES)


def _named_value(
    text: str, start: int, end: int, announce: bool = True
) -> tuple[int, str | None] | None:
    """Where the value starts of a sensitive key that `text[start:end]` ends in, if it does.

    Also says what announced the value when a key did not: `""` for a scheme word, after which
    an ordinary word is a sentence going on, or the flag itself, after which the value is read
    as the flag rule reads one. None for a key.

    Either the separator is in it too (`x,token:`), or the key is all that runs on from a
    closing quote and its own quote and separator follow: in `"x, "token":"y"` the first
    string was never closed, and the quote that opens the key closes it. Or the separator
    follows after a blank (`x,token = y`), or what it ends in announces a value of its own.
    """
    key_end = separator_at_end(text, start, end)
    if key_end < end:
        if key_end > start and text[key_end - 1] in QUOTES:
            key_end -= 1
        return (skip_blanks(text, end), None) if _is_sensitive_key(text, start, key_end) else None
    separator = _AFTER_QUOTED_KEY.match(text, end)
    if separator is not None and _is_sensitive_key(text, start, end):
        return separator.end(), None
    separator = _SPACED_SEPARATOR.match(text, end)
    if separator is not None:
        # The key may be quoted: `x,"password" = y`.
        key_end = end - 1 if end > start and text[end - 1] in QUOTES else end
        key = _key_before(text, start, key_end)
        if classify(key).kind != NOT_SENSITIVE or _ends_in_scheme(key):
            return separator.end(), None
    if not announce or not _announces_a_value(text, start, end):
        return None
    key = _key_before(text, start, end)
    return skip_blanks(text, end), ("" if _ends_in_scheme(key) else key)


def is_flag(word: str) -> bool:
    """Whether a word is a sensitive flag as the flag rule reads it: `--password`, `-aPASSWORD`."""
    return _FLAG.fullmatch(word) is not None and classify(word).kind != NOT_SENSITIVE


def _starts_a_reading(text: str, start: int, end: int) -> bool:
    """Whether the word `text[start:end]` begins what a rule reads as a whole.

    A scheme word, SMTP `AUTH`, a sensitive flag or a sensitive key before its separator,
    each with something after it: the rule for it reads the word and its value, and taking the
    word for a value instead would leave that value behind.
    """
    word = text[start:end]
    if not is_blank(text[end : end + 1]) or skip_blanks(text, end) >= len(text):
        return False
    lowered = lower_ascii(word)
    if lowered in _SCHEMES or _SCHEME_KEY.fullmatch(word):
        return True
    if lowered in ("auth", "identified"):
        return (_AUTH_HERE if lowered == "auth" else _IDENTIFIED_HERE).match(
            text, start
        ) is not None
    # Only a name and nothing else: a value that merely holds one (`:x9api_key`, or a secret
    # glued to a flag) is a value.
    if word.startswith("-"):
        return is_flag(word)
    if not is_key_name(word):
        return False
    # A key before a separator, or SQL's `PASSWORD 'x'`.
    following = skip_blanks(text, end)
    if lowered == "password" and text[following : following + 1] in QUOTES:
        return True
    return _SPACED_SEPARATOR.match(text, end) is not None


def and_what_it_names(
    text: str,
    start: int,
    redaction: Redaction,
    stops: Callable[[str, int, int], bool] | None = None,
    *,
    announce: bool = True,
) -> Redaction:
    """Add to the redaction of the value at `start` the value of a key that it ends in.

    A value that runs to the next blank may end in the key and separator of another pair
    (`-px,token: y`). They go with it, so no later rule can tell that `y` is a value: it goes
    here, with the ordinary words before it, as after any key that is not in a sentence. After
    a scheme word or a flag the value is the next word unless it is an ordinary one, which is
    kept. A word for which `stops` is true is left for the caller, which reads it as what it
    is: the next password flag of a tool is a flag, and its own value is the secret. The scheme
    rule reads scheme words and flags itself, and turns `announce` off. The pair rule does not
    use this: it reads such a separator again, as a pair.
    """
    end, edits = redaction[0], list(redaction[1])
    while (named := _named_value(text, start, end, announce)) is not None:
        end, announced = named
        while True:
            start = skip_blanks(text, end)
            delimited = delimited_value(text, start)
            if delimited is not None:
                end = delimited[0]
                edits += delimited[1]
                break
            end = end_of(WORD, text, start)
            word = text[start:end]
            if end == start or is_marked(word):
                return end, edits
            if (
                (stops is not None and stops(text, start, end))
                or (_starts_a_reading(text, start, end) and not _flag_takes(announced, word))
                or (announced == "" and is_ordinary(plain(word)))
                or (announced and flag_keeps(announced, word))
            ):
                # Resume before the blanks, so that the caller reads the word as it would
                # have if nothing had been read here.
                while start > 0 and is_blank(text[start - 1]):
                    start -= 1
                return start, edits
            if word in _SEPARATORS:
                continue
            edits.append(Edit(start, end, REDACTED))
            # A sensitive name names the word after it in turn (`valueapi_key <token>`).
            if not is_ordinary(plain(word)) and not _names_the_next(text, word, end):
                break
    return end, edits


def _flag_takes(announced: str | None, word: str) -> bool:
    """Whether a flag takes a scheme word as its value (`--password Basic`), as the flag rule
    does: there the word is the secret, not the start of a credential."""
    return bool(announced) and (
        lower_ascii(word) in _SCHEMES or _SCHEME_KEY.fullmatch(word) is not None
    )


def flag_keeps(flag: str, value: str) -> bool:
    """Whether a sensitive flag's value is one the flag rule keeps: nothing, a count, or, for a
    flag that is sensitive only if its value looks random, a value that does not."""
    key = classify(flag)
    if is_null(value) or (key.counts and COUNT.fullmatch(value)):
        return True
    return key.kind == IF_RANDOM and REDACTED not in value and not looks_random(value)


def _names_the_next(text: str, word: str, end: int) -> bool:
    return is_blank(text[end : end + 1]) and is_key_name(word)


def is_key_name(word: str) -> bool:
    """Whether a word is a sensitive name and nothing else: `DB_PASSWORD`, `--api-key`."""
    return (
        bool(word)
        and all(character in KEY_CHARS for character in word)
        and classify(word).kind != NOT_SENSITIVE
    )


def one_value(text: str, start: int, *, announce: bool = True) -> Redaction:
    """Redact the one value at `start`: a delimited one, or a bare one, to the next blank."""
    delimited = delimited_value(text, start)
    if delimited is not None:
        return and_what_it_names(text, start, delimited, announce=announce)
    end = end_of(WORD, text, start)
    if end == start or is_marked(text[start:end]):
        return end, []
    redaction = (end, [Edit(start, end, REDACTED)])
    return and_what_it_names(text, start, redaction, announce=announce)
