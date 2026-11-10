"""Strip secrets from log text before anything is stored, shown or sent.

This is the stage that keeps a credential in a log line out of the database, the interface,
notifications and the model provider, so it errs towards redacting: a lost word costs a little
detail, a missed secret is a leak. A few rules hold back where a sensitive word is plainly being
used as a word, because redaction that eats ordinary text makes every sample useless.

The built-in rules run in a fixed order: private key blocks, tokens recognisable by their shape,
bearer and basic credentials, credentials in URLs, command-line flags, then key and value pairs.
Every pattern is linear in the length of the text: a repetition over a run of characters starts
only where a lookbehind says a token starts, so that each run is tried from one place, and it is
possessive or bounded, or backs up only over the span it matched. Pairs are found by a scan from
each separator, which looks at every character a bounded number of times. Anything that folds
case is ASCII-only. A change that adds a pattern needs a pathological-input case in the tests.

Extra patterns come from the user and are trusted for what they match, not for how they match.
They run after the built-in rules, on the text between markers, so they cannot rewrite one, and
an empty match changes nothing. Python's regular expressions have no time limit, so a pattern
that backtracks catastrophically (`(a+)+$`) can stall a run; nothing here can detect that, and
whoever writes one has to avoid nested repetition. If anything fails while redacting, the whole
text is replaced: nothing unredacted ever leaves this module.
"""

import re
from collections.abc import Callable, Sequence

REDACTED = "[redacted]"

# --- secrets recognisable on their own -----------------------------------------------------------

# From the armour line to the matching end line, across joined lines. A block whose end the line
# limit cut off is redacted to the end of the text. The armour lines are kept: the kind of key is
# useful and secret-free.
_PRIVATE_KEY = re.compile(
    r"(-{5}BEGIN[ A-Z0-9]{0,40}PRIVATE KEY(?: BLOCK)?-{5})"
    r"(?:.*?(-{5}END[ A-Z0-9]{0,40}PRIVATE KEY(?: BLOCK)?-{5})|.*)",
    re.DOTALL | re.IGNORECASE | re.ASCII,
)

_TOKENS = re.compile(
    # A JSON Web Token, which is also what a Home Assistant long-lived access token is.
    r"(?<![\w-])eyJ[\w-]++\.[\w-]++\.[\w-]*+"
    # AWS access key ids, long-lived and temporary.
    r"|(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}"
    # GitHub tokens: personal, OAuth, user-to-server, server-to-server, refresh, fine-grained.
    r"|(?<!\w)gh[pousr]_[A-Za-z0-9]{20,}+"
    r"|(?<!\w)github_pat_\w{20,}+"
    # Slack tokens.
    r"|(?<![\w-])xox[a-z]-[A-Za-z0-9-]{8,}+"
    # Keys shaped `sk-…`, as several model providers issue them, and Stripe's secret keys.
    r"|(?<![\w-])sk-[\w-]{20,}+"
    r"|(?<![\w-])[rs]k_(?:live|test)_[A-Za-z0-9]{16,}+",
    re.ASCII,
)

_BEARER = re.compile(r"(?<![\w-])(bearer[ \t]+)([\w.~+/-]++=*+)", re.IGNORECASE | re.ASCII)
# Exact case, and only a whole base64 word: `basic auth` and `Basic authentication` are prose.
_BASIC = re.compile(r"(?<![\w-])(Basic[ \t]+)([A-Za-z0-9+/]++=*+)(?![\w.~+/=-])", re.ASCII)

# The user information of a URL, up to the last `@` before the path. JSON escapes the slashes
# as `\/`. The user name goes too: it is often a token, and a host is what diagnoses a failure.
_URL_USERINFO = re.compile(
    r"(?<![A-Za-z0-9+.-])([A-Za-z][A-Za-z0-9+.-]{0,31}:(?://|\\/\\/))([^\s/?#\"'<>]+)@",
    re.ASCII,
)

# A flag on a logged command line followed by its value, as in `--password x`. A value cannot
# start with a dash, which would be the next flag. `--password=x` is a pair like any other.
_FLAG = re.compile(
    r"(?<!\S)(-{1,2}[A-Za-z][\w.-]*+)([ \t]++)"
    r"(\"(?:[^\"\\\n]|\\.)*+\"?|'(?:[^'\\\n]|\\.)*+'?|[^\s\"'-]\S*+)",
    re.ASCII,
)

# --- which keys are sensitive --------------------------------------------------------------------

# Key names are split into words at separators and at case changes, so that `dbPassword`,
# `DB_PASSWORD` and `db.password` read the same.
_KEY_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", re.ASCII)

_NOT_SENSITIVE, _SENSITIVE, _WEAK, _IF_RANDOM = range(4)

# Looked for in the words joined together, so that `api_key`, `apiKey` and `X-Api-Key` match.
_SENSITIVE_IN_NAME = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "apikey",
    "accesskey",
    "privatekey",
    "privkey",
    "authkey",
    "credential",
    "authorization",
    "authorisation",
)
# Sensitive, but also ordinary words in a sentence: see _is_prose.
_WEAK_IN_NAME = ("token", "session", "sessid", "cookie", "signature")
# Short words that only count as a whole word of the name: `pass`, but not `bypass`; `auth`,
# but not `author`, `authority` or `oauth`.
_SENSITIVE_WORDS = frozenset({"pass", "pw", "creds", "cred"})
_WEAK_WORDS = frozenset(
    {"auth", "basicauth", "httpauth", "proxyauth", "sid", "sig", "csrf", "xsrf"}
)
# `key` alone names cache entries and routing keys; with one of these before it, a secret.
_KEY_OWNERS = frozenset(
    {
        "access",
        "account",
        "api",
        "app",
        "auth",
        "client",
        "consumer",
        "crypt",
        "crypto",
        "deploy",
        "enc",
        "encryption",
        "gpg",
        "hmac",
        "jwt",
        "licence",
        "license",
        "master",
        "pgp",
        "priv",
        "private",
        "secret",
        "session",
        "sign",
        "signing",
        "ssh",
        "storage",
        "webhook",
    }
)
# A name that ends in one of these describes a secret without being one: `password_length`,
# `token_ttl`, `session_count`, `POSTGRES_PASSWORD_FILE`.
_DESCRIPTIVE_LAST = frozenset(
    {
        "age",
        "count",
        "counts",
        "dir",
        "enabled",
        "expiration",
        "expires",
        "expiry",
        "file",
        "interval",
        "kind",
        "len",
        "length",
        "limit",
        "max",
        "min",
        "num",
        "path",
        "policy",
        "required",
        "size",
        "timeout",
        "total",
        "ttl",
        "type",
    }
)
_DESCRIPTIVE_FIRST = frozenset({"max", "min", "num", "total"})


def _words(key: str) -> list[str]:
    return [word.lower() for word in _KEY_WORD.findall(key)]


def _sensitivity(words: list[str]) -> int:
    if not words or words[-1] in _DESCRIPTIVE_LAST:
        return _NOT_SENSITIVE
    if len(words) > 1 and words[0] in _DESCRIPTIVE_FIRST:
        return _NOT_SENSITIVE
    joined = "".join(words)
    if (
        any(name in joined for name in _SENSITIVE_IN_NAME)
        or any(word in _SENSITIVE_WORDS or "pwd" in word for word in words)
        or any(
            word in ("key", "keys") and words[index - 1] in _KEY_OWNERS
            for index, word in enumerate(words)
            if index
        )
    ):
        return _SENSITIVE
    if any(name in joined for name in _WEAK_IN_NAME) or any(w in _WEAK_WORDS for w in words):
        return _WEAK
    if words[-1] in ("key", "keys"):
        return _IF_RANDOM
    return _NOT_SENSITIVE


_RANDOM = re.compile(r"[A-Za-z0-9+/_-]{20,}+={0,2}", re.ASCII)
_DIGIT = re.compile(r"[0-9]", re.ASCII)
_LETTER = re.compile(r"[A-Za-z]", re.ASCII)


def _looks_random(value: str) -> bool:
    return (
        _RANDOM.fullmatch(value) is not None
        and _DIGIT.search(value) is not None
        and _LETTER.search(value) is not None
    )


def _looks_secret(value: str) -> bool:
    """Whether a word after a sensitive word in a sentence is more likely a secret than prose."""
    if len(value) >= 16 or "=" in value:
        return True
    return (
        len(value) >= 6 and _DIGIT.search(value) is not None and _LETTER.search(value) is not None
    )


# --- key and value pairs -------------------------------------------------------------------------

_SEPARATOR = re.compile(r"[=:]")
_KEY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-[]")
_QUOTES = "\"'`"
# A value ends at white space or at the punctuation that ends a value in a query string, a list,
# a call or an object.
_BARE_VALUE = re.compile(r"[^\s&,;)}\]\"'`]*+", re.ASCII)
_TO_LINE_END = re.compile(r"[^\n]*+")
_QUOTED = {
    '"': re.compile(r'"((?:[^"\\\n]|\\.)*+)("?)'),
    "'": re.compile(r"'((?:[^'\\\n]|\\.)*+)('?)"),
    "`": re.compile(r"`([^`\n]*+)(`?)"),
    # Inside a string that holds a structure: `{\"password\":\"x\"}`, `{\'password\': \'x\'}`.
    '\\"': re.compile(r'\\"((?:[^"\\\n]|\\\\\\"|\\[^"\n])*+)(\\"|)'),
    "\\'": re.compile(r"\\'((?:[^'\\\n]|\\\\\\'|\\[^'\n])*+)(\\'|)"),
}
_UNTIL = {
    '"': re.compile(r'(?:[^"\\\n]|\\.)*+'),
    "'": re.compile(r"(?:[^'\\\n]|\\.)*+"),
    ";": re.compile(r"[^;\n]*+"),
}


def _blank(character: str) -> bool:
    """Space between a key, its separator and its value: any white space but a line break."""
    return character != "\n" and character.isspace()


_LIST = re.compile(r"\[([^\]\n]*+)(\]?)")
_SCHEME = re.compile(
    r"(?:bearer|basic|digest|token|negotiate|ntlm|bot|apikey|key|oauth|aws4-hmac-sha256|hoba"
    r"|mutual|sharedkey|ssws)[ \t]+",
    re.IGNORECASE | re.ASCII,
)
_PROSE_WORDS = frozenset(
    {"token", "tokens", "session", "sessions", "auth", "cookie", "cookies", "signature"}
)
_COOKIE_HEADERS = frozenset({"cookie", "setcookie", "cookie2", "setcookie2"})
_COOKIE_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", re.ASCII)
_COOKIE_ATTRIBUTES = frozenset(
    {"path", "domain", "expires", "max-age", "samesite", "priority", "version", "comment"}
)
_COOKIE_FLAGS = frozenset({"secure", "httponly", "partitioned"})


def _redact_cookies(value: str) -> str:
    segments = []
    for segment in value.split(";"):
        body = segment.strip(" \t")
        if not body or body == REDACTED or body.lower() in _COOKIE_FLAGS:
            segments.append(segment)
            continue
        lead = segment[: len(segment) - len(segment.lstrip(" \t"))]
        trail = segment[len(segment.rstrip(" \t")) :]
        name, equals, cookie = body.partition("=")
        if equals and _COOKIE_NAME.fullmatch(name):
            if name.lower() in _COOKIE_ATTRIBUTES or not cookie:
                segments.append(segment)
            else:
                segments.append(f"{lead}{name}={REDACTED}{trail}")
        else:
            segments.append(f"{lead}{REDACTED}{trail}")
    return ";".join(segments)


def _is_prose(text: str, key: str, key_start: int, floor: int, value: str) -> bool:
    """Whether `key:` is a word in a sentence (`failed to refresh token: timed out`).

    Only for the weaker words, written as words, after other text on the same line, with an
    ordinary word after them. At the start of a line or indented, it is a key.
    """
    if key.lower() not in _PROSE_WORDS or not (key.islower() or key == key.capitalize()):
        return False
    if key_start == 0 or not _blank(text[key_start - 1]):
        return False
    start = key_start
    while start > floor and _blank(text[start - 1]):
        start -= 1
    return start > 0 and text[start - 1] != "\n" and not _looks_secret(value)


def _end(pattern: re.Pattern[str], text: str, start: int) -> int:
    """Where a pattern that can match nothing stops, from `start`."""
    found = pattern.match(text, start)
    return start if found is None else found.end()


def _value_end(text: str, start: int, opener: str) -> int:
    """Where a value that may hold spaces ends: at the quote or `;` before it, or the line end."""
    end = _end(_UNTIL.get(opener, _TO_LINE_END), text, start)
    while end > start and _blank(text[end - 1]):
        end -= 1
    return end


def _redact_pairs(text: str) -> str:
    pieces: list[str] = []
    copied = 0  # text before this is in pieces
    floor = 0  # a key cannot start before this
    length = len(text)
    while (found := _SEPARATOR.search(text, floor)) is not None:
        at = found.start()
        after = text[at + 1 : at + 3]
        before = text[at - 1] if at else ""
        if text[at] == ":":
            if after[:1] == ":" or after == "//" or after == "\\/":
                # `::` in code and `scheme://` are not pairs.
                floor = at + 2
                continue
            separator = ":=" if after[:1] == "=" else ":"
        else:
            if after[:1] == "=" or before in ("!", "<", ">", "="):
                floor = at + 2
                continue
            separator = "=>" if after[:1] == ">" else "="
        separator_end = at + len(separator)

        key_end = at
        while key_end > floor and _blank(text[key_end - 1]):
            key_end -= 1
        quoted_key = key_end > floor and text[key_end - 1] in _QUOTES
        if quoted_key:
            key_end -= 1
            if key_end > floor and text[key_end - 1] == "\\":
                key_end -= 1
        key_start = key_end
        while key_start > floor and text[key_start - 1] in _KEY_CHARS:
            key_start -= 1
        key = text[key_start:key_end]
        words = _words(key)
        sensitivity = _sensitivity(words)
        key_floor, floor = floor, separator_end
        if sensitivity == _NOT_SENSITIVE:
            continue

        start = separator_end
        while start < length and _blank(text[start]):
            start += 1
        if start >= length or text[start] == "\n":
            continue
        if text.startswith(REDACTED, start):
            floor = start + len(REDACTED)
            continue

        replacement: str | None = None
        end = start
        joined = "".join(words)
        opener = text[key_start - 1] if key_start and not quoted_key else ""
        first = text[start]
        if first in _QUOTES or text.startswith(('\\"', "\\'"), start):
            quote = text[start : start + 2] if first == "\\" else first
            value = _QUOTED[quote].match(text, start)
            if value is not None:
                end = value.end()
                if value.group(1):
                    replacement = f"{quote}{REDACTED}{value.group(2)}"
        elif first == "{" or (first == "[" and text[start + 1 : start + 2] in ("{", "[")):
            # An object, or a list of objects or lists (a list holding the marker is one of
            # those): the pairs inside are found on their own.
            floor = start + 1
            continue
        elif first == "[":
            items = _LIST.match(text, start)
            if items is not None and items.group(1):
                end = items.end()
                replacement = f"[{REDACTED}{items.group(2)}"
        elif (
            separator == ":"
            and not quoted_key
            and joined.endswith(("authorization", "authorisation"))
        ):
            # A header: its value runs to the end of the line and may have spaces in it. The
            # scheme is kept, since which one was used can explain a failure. The value is not
            # empty, and the space a scheme needs after it is not in it, so something remains.
            end = _value_end(text, start, opener)
            scheme = _SCHEME.match(text, start, end)
            pieces.append(text[copied : start if scheme is None else scheme.end()])
            pieces.append(REDACTED)
            copied = floor = end
            continue
        elif separator == ":" and not quoted_key and joined in _COOKIE_HEADERS:
            bare = text[start : _end(_BARE_VALUE, text, start)]
            if _is_prose(text, key, key_start, key_floor, bare):
                floor = start + len(bare)
                continue
            end = _value_end(text, start, opener)
            replacement = _redact_cookies(text[start:end])
        else:
            scheme = (
                _SCHEME.match(text, start) if "authoriz" in joined or "authoris" in joined else None
            )
            if scheme is not None:
                start = scheme.end()
            if key_start and text[key_start - 1] == ";":
                # In a connection string a value runs to the next `;` and may have spaces.
                end = _value_end(text, start, ";")
            else:
                end = _end(_BARE_VALUE, text, start)
            value_text = text[start:end]
            if text.startswith(REDACTED, start):
                # After a kept scheme, as in `Authorization=Bearer [redacted]`.
                end = start + len(REDACTED)
            elif value_text and not (
                (sensitivity == _IF_RANDOM and not _looks_random(value_text))
                or (
                    sensitivity == _WEAK
                    and separator == ":"
                    and not quoted_key
                    and _is_prose(text, key, key_start, key_floor, value_text)
                )
            ):
                replacement = REDACTED

        if replacement is not None:
            pieces.append(text[copied:start])
            pieces.append(replacement)
            copied = end
        floor = max(end, separator_end)
    pieces.append(text[copied:])
    return "".join(pieces)


# --- the stages, in order ------------------------------------------------------------------------


def _private_key(found: re.Match[str]) -> str:
    return f"{found.group(1)}{REDACTED}{found.group(2) or ''}"


def _bearer(found: re.Match[str]) -> str | None:
    credential = found.group(2)
    # Long, or with a digit: a credential. `Bearer token missing` is a sentence.
    if len(credential) >= 20 or (len(credential) >= 8 and _DIGIT.search(credential)):
        return found.group(1) + REDACTED
    return None


def _basic(found: re.Match[str]) -> str | None:
    credential = found.group(2)
    if len(credential) >= 8 and len(credential) % 4 == 0:
        return found.group(1) + REDACTED
    return None


def _sub_scheme(
    pattern: re.Pattern[str], text: str, replace: Callable[[re.Match[str]], str | None]
) -> str:
    """Like `pattern.sub`, but a match that is declined gives back all but its first group.

    In `Basic Basic dXNlcjpwYXNz` the first match is declined, and its "credential" is the
    scheme word of the second, which a plain `sub` would already have stepped over.
    """
    pieces: list[str] = []
    copied = position = 0
    while (found := pattern.search(text, position)) is not None:
        replacement = replace(found)
        if replacement is None:
            position = found.end(1)
            continue
        pieces.append(text[copied : found.start()])
        pieces.append(replacement)
        copied = position = found.end()
    pieces.append(text[copied:])
    return "".join(pieces)


def _url(found: re.Match[str]) -> str:
    return f"{found.group(1)}{REDACTED}@"


def _flag(found: re.Match[str]) -> str:
    name, space, value = found.groups()
    sensitivity = _sensitivity(_words(name))
    if sensitivity == _NOT_SENSITIVE or (sensitivity == _IF_RANDOM and not _looks_random(value)):
        return found.group(0)
    quote = value[0] if value[0] in _QUOTES else ""
    closing = quote if quote and len(value) > 1 and value.endswith(quote) else ""
    return f"{name}{space}{quote}{REDACTED}{closing}"


def _built_in(text: str) -> str:
    text = _PRIVATE_KEY.sub(_private_key, text)
    text = _TOKENS.sub(REDACTED, text)
    text = _sub_scheme(_BEARER, text, _bearer)
    text = _sub_scheme(_BASIC, text, _basic)
    text = _URL_USERINFO.sub(_url, text)
    text = _FLAG.sub(_flag, text)
    return _redact_pairs(text)


def _whole(found: re.Match[str]) -> str:
    return REDACTED if found.group(0) else ""


class Redactor:
    def __init__(self, extra_patterns: Sequence[str] = ()) -> None:
        if isinstance(extra_patterns, str):
            raise TypeError("extra_patterns is a sequence of patterns, not one pattern")
        compiled = []
        for pattern in extra_patterns:
            try:
                regex = re.compile(pattern)
            except Exception as error:  # re.error, but also OverflowError and RecursionError
                raise ValueError(f"invalid redaction pattern {pattern!r}: {error}") from None
            if not isinstance(regex.pattern, str):
                raise ValueError(f"invalid redaction pattern {pattern!r}: not a string")
            compiled.append(regex)
        self._extra: tuple[re.Pattern[str], ...] = tuple(compiled)

    def redact(self, text: str) -> str:
        try:
            text = _built_in(text)
            for pattern in self._extra:
                text = REDACTED.join(pattern.sub(_whole, part) for part in text.split(REDACTED))
        except Exception:
            # Fail closed: a bug or a hostile pattern must not let the text out unredacted.
            return REDACTED
        return text
