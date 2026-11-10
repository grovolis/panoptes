"""Strip secrets from log text before anything is stored, shown or sent.

This is the stage that keeps a credential in a log line out of the database, the interface,
notifications and the model provider, so it errs towards redacting: a lost word costs a little
detail, a missed secret is a leak. A few rules hold back where a sensitive word is plainly being
used as a word, because redaction that eats ordinary text makes every sample useless.

The built-in rules run in a fixed order: private key blocks; tokens recognisable by their shape;
webhook URLs; SMTP authentication; bearer and basic credentials; credentials in URLs, with or
without a scheme; the password flags of a few named tools; XML elements and password inputs;
command-line flags; a sensitive word followed by a long token; then key and value pairs, where a
value is kept only if it says there is no secret (`none`, `expired`, a count after a plural key)
or, in a sentence, is an ordinary word. Nothing judges a value by its shape alone.

Every pattern is linear in the length of the text: a repetition over a run of characters starts
only where a lookbehind that keeps out every character of the run says a token starts, so that
each run is tried from one place, and it is possessive or bounded, or backs up only over the span
it matched. The scans that are not patterns (pairs, URLs, containers, tool flags, YAML blocks)
move forward past what they read, so each character is looked at a bounded number of times.
Anything that folds case is ASCII-only. A change that adds a rule needs a pathological-input case
in the tests: the rule's own start repeated, joined by each character that its run can hold.

Extra patterns come from the user and are trusted for what they match, not for how they match.
They run after the built-in rules, on the text between markers, so they cannot rewrite one, and
an empty match changes nothing. Python's regular expressions have no time limit, so a pattern
that backtracks catastrophically (`(a+)+$`) can stall a run; nothing here can detect that, and
whoever writes one has to avoid nested repetition. If anything fails while redacting, the whole
text is replaced: nothing unredacted ever leaves this module.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import NamedTuple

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

# Tokens recognisable by their shape, each with the lookbehind that says where one can start.
_TOKEN_SHAPES = (
    # A JSON Web Token, which is also what a Home Assistant long-lived access token is.
    (r"(?<![\w-])", r"eyJ[\w-]++\.[\w-]++\.[\w-]*+"),
    # AWS access key ids, long-lived and temporary, with the secret access key when it follows.
    # Whatever runs on from an id without a break is taken with it: the rest of a secret, or a
    # token that touches it.
    (
        r"(?<![A-Za-z0-9])",
        r"(?:AKIA|ASIA)[A-Z0-9]{16}[\w-]*+(?:\.[\w-]++)*+"
        r"(?:(?:[:,][ \t]?|[ \t]+)[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=]))?",
    ),
    # GitHub tokens: personal, OAuth, user-to-server, server-to-server, refresh, fine-grained.
    (r"(?<!\w)", r"gh[pousr]_[A-Za-z0-9]{20,}+"),
    (r"(?<!\w)", r"github_pat_\w{20,}+"),
    # Slack tokens.
    (r"(?<![\w-])", r"xox[a-z]-[A-Za-z0-9-]{8,}+"),
    # Keys shaped `sk-…`, as several model providers issue them, and Stripe's secret keys.
    (r"(?<![\w-])", r"sk-[\w-]{20,}+"),
    (r"(?<![\w-])", r"[rs]k_(?:live|test)_[A-Za-z0-9]{16,}+"),
    # Google API keys, GitLab, npm, Hugging Face and Docker Hub tokens.
    (r"(?<![\w-])", r"AIza[\w-]{35}"),
    (r"(?<![\w-])", r"glpat-[\w-]{20,}+"),
    (r"(?<!\w)", r"npm_[A-Za-z0-9]{36}"),
    (r"(?<!\w)", r"hf_[A-Za-z0-9]{30,}+"),
    (r"(?<!\w)", r"dckr_pat_[\w-]{20,}+"),
    # Telegram bot tokens, which also appear in the path of the Bot API's URLs.
    (r"(?<![0-9])", r"[0-9]{8,10}:[\w-]{35}(?![\w-])"),
)
# The first token needs its lookbehind; tokens directly after it are taken in the same match.
# Otherwise the second of two touching tokens is blocked by the first and only found by a
# second pass, once a marker stands in front of it.
_TOKENS = re.compile(
    "(?:"
    + "|".join(start + body for start, body in _TOKEN_SHAPES)
    + ")(?:"
    + "|".join(body for _, body in _TOKEN_SHAPES)
    + ")*+",
    re.ASCII,
)

# The secret part of a webhook URL is its path.
_WEBHOOK = re.compile(
    r"((?:hooks\.slack\.com/(?:services|workflows|triggers)|discord(?:app)?\.com/api/webhooks)/)"
    r"([\w/-]++)",
    re.IGNORECASE | re.ASCII,
)
# SMTP authentication with the credentials on the command line. The server's prompts
# (`334 VXNlcm5hbWU6`) carry no secret; a client's reply on a line of its own cannot be told
# from any other base64.
_SMTP_AUTH = re.compile(
    r"(?<![\w-])(AUTH[ \t]+(?:PLAIN|LOGIN|XOAUTH2|OAUTHBEARER)[ \t]+)([A-Za-z0-9+/]++=*+)",
    re.ASCII,
)
_SASL_MECHANISMS = frozenset(
    {"PLAIN", "LOGIN", "XOAUTH2", "OAUTHBEARER", "GSSAPI", "NTLM", "CRAM", "DIGEST", "SCRAM"}
)
# A credential after `Bearer` or `Basic`: the whole run of token68 characters, whatever follows
# it. A run that starts with a lower-case name and one `=` followed by more is a pair, as in
# `token_type=Bearer expires_in=3600`, and is left to the pair rule: see _is_pair.
_CREDENTIAL = r"([\w.~+/=-]++)"
_PAIR_NAME = re.compile(r"[a-z][a-z_]{0,31}=(?!=)", re.ASCII)
_BEARER = re.compile(r"(?<![\w-])(bearer[ \t]+)" + _CREDENTIAL, re.IGNORECASE | re.ASCII)
_BASIC = re.compile(r"(?<![\w-])(basic[ \t]+)" + _CREDENTIAL, re.IGNORECASE | re.ASCII)

# The start of a URL, for finding its user information. JSON escapes the slashes as `\/`.
_URL_START = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{0,31}:(?://|\\/\\/)", re.ASCII)
# How far a URL can reach: to white space or a quote, or, inside quotes, to the closing quote.
_URL_EXTENT = re.compile(r"[^\s\"'<>]*+", re.ASCII)
_URL_IN_QUOTES = {'"': re.compile(r'[^"\n]*+'), "'": re.compile(r"[^'\n]*+")}
_URL_STOP = re.compile(r"[/?#\s]", re.ASCII)
_PORT = re.compile(r"[0-9]+", re.ASCII)
# Credentials before a host with no scheme in front: `rsync user:password@host:/data`. The user
# stays. Neither part may hold a bracket, so a marker is never read as a password.
_BARE_USERINFO = re.compile(
    r"(?<![\w.%+:/@\[\]-])([A-Za-z0-9._%+-]{1,64}):([^\s:@/\"'<>\[\]]{1,128})@(?=[A-Za-z0-9-])",
    re.ASCII,
)

# A flag on a logged command line followed by its value, as in `--password x`. The value may
# start with a dash (`--password -x9F`), but a long option after it is the next flag.
# `--password=x` is a pair like any other.
_FLAG = re.compile(
    r"(?<!\S)(-{1,2}[A-Za-z][\w.-]*+)([ \t]++)"
    r"(\"(?:[^\"\\\n]|\\.)*+\"?|'(?:[^'\\\n]|\\.)*+'?|(?!--[A-Za-z])[^\s\"']\S*+)",
    re.ASCII,
)

# Short flags that carry a password, for the tools that use them. A short flag means something
# else elsewhere (`docker run -u 1000:1000`, `nginx -p /etc/nginx`), so these apply only on a
# line that runs one of the tools, from its name to the end of the line. `user:password` keeps
# the user.
# The name may be the last part of a path (`/usr/bin/mysql`, `./curl`). The path is read once,
# from the token's start, and possessively, so a path that does not end in a tool fails at once.
_TOOL = re.compile(
    r"(?<![\w./-])(?:[\w.-]*+/)*+(curl|redis-cli|sshpass|mysql|mysqldump|mysqladmin|mariadb|mariadb-dump"
    r"|mosquitto_pub|mosquitto_sub)(?![\w.-])",
    re.ASCII,
)
_AFTER_COLON, _WHOLE = range(2)
_TOOL_FLAGS = {
    "curl": {
        "-u": _AFTER_COLON,
        "--user": _AFTER_COLON,
        "-U": _AFTER_COLON,
        "--proxy-user": _AFTER_COLON,
    },
    "redis-cli": {"-a": _WHOLE},
    "sshpass": {"-p": _WHOLE},
    "mosquitto_pub": {"-P": _WHOLE},
    "mosquitto_sub": {"-P": _WHOLE},
    **{
        name: {"-p": _WHOLE}
        for name in ("mysql", "mysqldump", "mysqladmin", "mariadb", "mariadb-dump")
    },
}
_ARGUMENT = re.compile(r"[ \t]++(\S++)", re.ASCII)

# An XML or HTML element, with its text when it has no child elements.
_XML_ELEMENT = re.compile(r"<([A-Za-z_][\w.:-]*+)(?:[ \t][^<>\n]*+)?>([^<\n]*+)</\1>", re.ASCII)
_INPUT_TAG = re.compile(r"<input\b[^<>\n]*+>", re.IGNORECASE | re.ASCII)
_ATTRIBUTE = re.compile(r"([\w:-]++)[ \t]*=[ \t]*(\"[^\"\n]*+\"|'[^'\n]*+')", re.ASCII)

# A sensitive word, then a blank, then a long token with no separator: `Token <token>`,
# `refresh_token <token> revoked`, `API key <key> is invalid`.
# The lookbehind keeps out every character the word can hold, so that a long dotted run
# (`a.b.c.…`) is read from its start only, not again from after each dot.
_WORD_THEN_TOKEN = re.compile(
    r"(?<![\w.-])([A-Za-z][\w.-]*+)([ \t]++)([A-Za-z0-9._~+/-]{20,}+=*+)(?![^\s,;)\]}])",
    re.ASCII,
)

# --- which keys are sensitive --------------------------------------------------------------------

# Key names are split into words at separators and at case changes, so that `dbPassword`,
# `DB_PASSWORD` and `db.password` read the same.
_KEY_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", re.ASCII)

_NOT_SENSITIVE, _SENSITIVE, _IF_RANDOM = range(3)

# Looked for in the words joined together, so that `api_key`, `apiKey` and `X-Api-Key` match.
_SENSITIVE_IN_NAME = (
    "password",
    "passwort",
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
    "token",
    "session",
    "sessid",
    "cookie",
    "signature",
)
# Short words that only count as a whole word of the name: `pass`, but not `passage`; `auth`,
# but not `author`, `authority` or `oauth`. A word that ends in `pass` (`DBPASS`, `PGPASS`)
# counts too, unless it is one of the innocent words below.
_SENSITIVE_WORDS = frozenset(
    {
        "pass",
        "pw",
        "creds",
        "cred",
        "auth",
        "basicauth",
        "httpauth",
        "proxyauth",
        "sid",
        "sig",
        "csrf",
        "xsrf",
    }
)
# Words that contain a sensitive one without being about a secret.
_INNOCENT_WORDS = frozenset(
    {
        "author",
        "authors",
        "authority",
        "authorities",
        "bypass",
        "compass",
        "encompass",
        "overpass",
        "surpass",
        "trespass",
        "underpass",
        "keyboard",
        "monkey",
        "passenger",
        "passport",
        "tokenization",
        "tokenize",
        "tokenized",
        "tokenizer",
        "tokenizers",
    }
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
        "at",
        "count",
        "counts",
        "dir",
        "enabled",
        "endpoint",
        "expiration",
        "expires",
        "expiry",
        "file",
        "interval",
        "issuer",
        "kind",
        "len",
        "length",
        "limit",
        "max",
        "method",
        "min",
        "mode",
        "name",
        "num",
        "path",
        "policy",
        "required",
        "scope",
        "scopes",
        "size",
        "strength",
        "timeout",
        "total",
        "ttl",
        "type",
        "uri",
        "url",
        "version",
    }
)
_DESCRIPTIVE_FIRST = frozenset({"max", "min", "num", "total"})


def _words(key: str) -> list[str]:
    return [word.lower() for word in _KEY_WORD.findall(key)]


def _sensitivity(words: list[str]) -> int:
    words = [word for word in words if word not in _INNOCENT_WORDS]
    if not words or words[-1] in _DESCRIPTIVE_LAST:
        return _NOT_SENSITIVE
    if len(words) > 1 and words[0] in _DESCRIPTIVE_FIRST:
        return _NOT_SENSITIVE
    joined = "".join(words)
    if (
        any(name in joined for name in _SENSITIVE_IN_NAME)
        or any(word in _SENSITIVE_WORDS or "pwd" in word or word.endswith("pass") for word in words)
        or any(
            word in ("key", "keys") and words[index - 1] in _KEY_OWNERS
            for index, word in enumerate(words)
            if index
        )
    ):
        return _SENSITIVE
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


# A value that is one of these words states that there is no secret, or what kind it would be,
# and is kept after any sensitive key: `auth=None`, `token: expired`, `"secret": null`.
_STATUS_WORDS = frozenset(
    {
        "basic",
        "bearer",
        "cookie",
        "denied",
        "digest",
        "disabled",
        "empty",
        "enabled",
        "expired",
        "failed",
        "false",
        "invalid",
        "jwt",
        "missing",
        "nil",
        "no",
        "none",
        "not",
        "null",
        "oauth",
        "oauth2",
        "ok",
        "optional",
        "required",
        "revoked",
        "session",
        "token",
        "true",
        "undefined",
        "unavailable",
        "unknown",
        "unset",
        "yes",
    }
)
# The first word of a message after `key: `, kept only where the line reads as a sentence: see
# _reads_as_prose. A password could be one of these words, but a short list of the words that
# such messages use costs little, where judging a value by its shape let real secrets through.
_ORDINARY_WORDS = _STATUS_WORDS | frozenset(
    {
        "a",
        "already",
        "an",
        "and",
        "are",
        "at",
        "by",
        "can",
        "cannot",
        "changed",
        "closed",
        "client",
        "connection",
        "context",
        "could",
        "created",
        "deleted",
        "dial",
        "did",
        "does",
        "eof",
        "error",
        "for",
        "found",
        "from",
        "had",
        "has",
        "have",
        "header",
        "in",
        "incorrect",
        "is",
        "loaded",
        "lookup",
        "malformed",
        "mismatch",
        "must",
        "of",
        "on",
        "or",
        "pending",
        "read",
        "refresh",
        "refused",
        "rejected",
        "request",
        "reset",
        "response",
        "rotated",
        "server",
        "should",
        "signature",
        "still",
        "the",
        "timed",
        "timeout",
        "tls",
        "to",
        "unable",
        "unexpected",
        "updated",
        "user",
        "valid",
        "verification",
        "verified",
        "was",
        "were",
        "will",
        "with",
        "write",
        "x509",
    }
)
# Words that follow `Bearer` or `Basic` in a sentence: `Bearer token missing`, `Bearer
# realm="example"`, `basic authentication`, `bearer of bad news`.
_SCHEME_PROSE = _ORDINARY_WORDS | frozenset(
    {
        "access",
        "auth",
        "authentication",
        "authorisation",
        "authorization",
        "credential",
        "credentials",
        "realm",
        "scheme",
        "tokens",
    }
)
_BASE64_MARK = re.compile(r"[+/=]", re.ASCII)
# Keys that name how many there are: a small number after one is a count.
_PLURAL_WORDS = frozenset(
    {"cookies", "credentials", "keys", "passwords", "secrets", "sessions", "signatures", "tokens"}
)
_COUNT = re.compile(r"[0-9]{1,6}", re.ASCII)


def _keeps(value: str, words: list[str], sensitivity: int, prose: bool) -> bool:
    """Whether a value after a sensitive key is not a secret."""
    if REDACTED in value:
        # Part of it was a secret to an earlier stage; the rest goes with it.
        return False
    lowered = value.lower()
    if lowered in _STATUS_WORDS:
        return True
    if words and words[-1] in _PLURAL_WORDS and _COUNT.fullmatch(value):
        return True
    if sensitivity == _IF_RANDOM and not _looks_random(value):
        return True
    return prose and lowered in _ORDINARY_WORDS


_AUTHORIZATION_WORDS = ("authorization", "authorisation")
_COOKIE_WORDS = ("cookie", "cookie2")

# --- key and value pairs -------------------------------------------------------------------------

_SEPARATOR = re.compile(r"[=:]")
_KEY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-[]")
_QUOTES = "\"'`"
# A value ends at white space or at the punctuation that ends a value in a query string, a list,
# a call or an object.
# A marker from an earlier stage is part of the value it sits in, so `postgres://[redacted]@db`
# and `x[redacted]` are read whole rather than stopping at the marker's `]`.
_BARE_VALUE = re.compile(r"(?:\[redacted\]|[^\s&,;)}\]\"'`])*+", re.ASCII)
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


# The parts of a container: a marker, a bracket or brace, a quote, a scalar, blanks, or any other
# single character (punctuation, a backslash, a line break).
_CONTAINER_PART = re.compile(
    r"(?P<marker>\[redacted\])"
    r"|(?P<open>[\[{])"
    r"|(?P<close>[\]}])"
    r"|(?P<quote>\\[\"']|[\"'`])"
    r"|(?P<scalar>[^\s\[\]{}(),:;=\"'`\\]++)"
    r"|(?P<blank>[ \t]++)"
    r"|(?P<other>.)",
    re.ASCII | re.DOTALL,
)


def _is_key(text: str, end: int) -> bool:
    """Whether the quoted string that ends at `end` is a key: a `:` follows, after blanks."""
    while end < len(text) and _blank(text[end]):
        end += 1
    return text[end : end + 1] == ":"


def _redact_container(text: str, start: int) -> tuple[int, str]:
    """Redact every scalar in the object or list at `start`, keeping keys and structure.

    Used when the key that holds the container is sensitive: `"credentials": {"user": "a",
    "value": "b"}` loses both values, where the pairs inside would only lose the second. Every
    bare scalar goes, and every quoted one but a key (a quoted string before `:`). A container
    that does not close by the end of the line is redacted to there.
    """
    pieces: list[str] = []
    depth = 0
    position = start
    while position < len(text):
        part = _CONTAINER_PART.match(text, position)
        if part is None or part.group() == "\n":
            break
        kind, piece, position = part.lastgroup, part.group(), part.end()
        if kind == "open":
            depth += 1
        elif kind == "close":
            depth -= 1
        elif kind == "quote":
            value = _QUOTED[piece].match(text, part.start())
            if value is not None:
                position = value.end()
                piece = value.group()
                if value.group(1) and not _is_key(text, position):
                    piece = f"{text[part.start() : part.end()]}{REDACTED}{value.group(2)}"
        elif kind == "scalar":
            # Only a quoted key is kept: a bare word before `:` or `=` may be a secret too
            # (`[s3cret=]`, `{abc123: }`), and nothing in a list is a key at all.
            piece = REDACTED
        pieces.append(piece)
        if depth <= 0:
            break
    return position, "".join(pieces)


_SCHEME = re.compile(
    r"(?:bearer|basic|digest|token|negotiate|ntlm|bot|apikey|key|oauth|aws4-hmac-sha256|hoba"
    r"|mutual|sharedkey|ssws)[ \t]+",
    re.IGNORECASE | re.ASCII,
)
# A cookie's name. `&` is allowed in a token but never seen in a name, and keeping it out stops
# `cookie=abc&x=1` in a query string being read as a cookie named `abc&x`.
_COOKIE_NAME = re.compile(r"[!#$%'*+.^_`|~0-9A-Za-z-]+", re.ASCII)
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


def _depth(text: str, depth: int, start: int, end: int) -> int:
    """How many brackets and braces are open at `end`, given `depth` open at `start`.

    Counted on the current line only, and roughly (a bracket inside a quoted string counts), which
    is enough to tell a structure dump from a sentence. Each call takes up where the last one
    stopped, so a line is counted once.
    """
    line_start = text.rfind("\n", start, end)
    if line_start >= 0:
        start, depth = line_start + 1, 0
    opened = text.count("{", start, end) + text.count("[", start, end)
    closed = text.count("}", start, end) + text.count("]", start, end)
    return max(depth + opened - closed, 0)


def _reads_as_prose(
    text: str, key_start: int, floor: int, after_separator: int, depth: int
) -> bool:
    """Whether `key: value` reads as a sentence (`failed to refresh token: connection refused`).

    Only with a blank after the separator, and not inside a structure: not within brackets or
    braces, and not directly after `{` or `,`. Go and YAML dumps (`{Host:db Token:x}`,
    `{user: a, token: x}`) are data, whatever words they hold.
    """
    if depth or not _blank(text[after_separator : after_separator + 1] or "x"):
        return False
    start = key_start
    while start > floor and _blank(text[start - 1]):
        start -= 1
    return start == 0 or text[start - 1] not in "{,"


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


# A YAML block scalar's indicator: `|`, `>`, with chomping and indentation marks.
_BLOCK_INDICATOR = re.compile(r"[|>][0-9]?[+-]?[0-9]?", re.ASCII)
_INDENT = re.compile(r"[ \t]*+", re.ASCII)


def _redact_block(text: str, start: int, key_indent: int) -> tuple[int, str]:
    """Redact the lines of a YAML block scalar that starts on the line at `start`.

    The block is every following line indented at least as far as its first non-empty line,
    which must be indented further than the key; blank lines inside it are kept as they are.
    Returns where the block ends and what replaces it.
    """
    pieces: list[str] = []
    position, block_indent = start, -1
    while position < len(text):
        indent_end = _end(_INDENT, text, position)
        line_end = _end(_TO_LINE_END, text, indent_end)
        indent = indent_end - position
        if indent_end < line_end:
            if block_indent < 0:
                if indent <= key_indent:
                    break
                block_indent = indent
            elif indent < block_indent:
                break
            pieces.append(text[position:indent_end] + REDACTED)
        else:
            pieces.append(text[position:line_end])
        if line_end >= len(text):
            return line_end, "\n".join(pieces)
        position = line_end + 1
    # The line that ended the block is not part of it, and neither is the break before it.
    return max(position - 1, start), "\n".join(pieces)


@dataclass(frozen=True, slots=True)
class _Pair:
    """A sensitive key that a separator was found after, and where its value starts."""

    text: str
    key: str
    key_start: int
    floor: int  # where the scan that found this key began
    quoted_key: bool
    separator: str
    separator_end: int
    start: int
    words: list[str]
    sensitivity: int

    @property
    def joined(self) -> str:
        return "".join(self.words)

    @property
    def opener(self) -> str:
        """The character just before an unquoted key, which may be a quote the pair sits in."""
        return self.text[self.key_start - 1] if self.key_start and not self.quoted_key else ""


class _Edit(NamedTuple):
    """Replace `text[start:end]` with `replacement`, or leave it; the scan resumes at `end`."""

    start: int
    end: int
    replacement: str | None


class _Depth:
    """How many brackets are open at a position, counted forward once across a scan."""

    __slots__ = ("_at", "_depth", "_text")

    def __init__(self, text: str) -> None:
        self._text, self._depth, self._at = text, 0, 0

    def at(self, position: int) -> int:
        self._depth = _depth(self._text, self._depth, self._at, position)
        self._at = position
        return self._depth


def _read_pair(text: str, at: int, floor: int) -> tuple[_Pair | None, int]:
    """Read the key before the separator at `at`; return the pair, if sensitive, and the new floor.

    A key is read leftwards over blanks, an optional closing quote, and key characters, never
    below `floor`, so that each character is read once in a whole scan.
    """
    after = text[at + 1 : at + 3]
    before = text[at - 1] if at else ""
    if text[at] == ":":
        if after[:1] == ":" or after == "//" or after == "\\/":
            # `::` in code and `scheme://` are not pairs.
            return None, at + 2
        separator = ":=" if after[:1] == "=" else ":"
    else:
        if after[:1] == "=" or before in ("!", "<", ">", "="):
            return None, at + 2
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
    if sensitivity == _NOT_SENSITIVE:
        return None, separator_end

    start = separator_end
    while start < len(text) and _blank(text[start]):
        start += 1
    if start >= len(text) or text[start] == "\n":
        return None, separator_end
    if _end(_BARE_VALUE, text, start) == start + len(REDACTED) and text.startswith(REDACTED, start):
        return None, start + len(REDACTED)
    pair = _Pair(
        text, key, key_start, floor, quoted_key, separator, separator_end, start, words, sensitivity
    )
    return pair, separator_end


def _quoted_value(pair: _Pair) -> _Edit:
    text, start = pair.text, pair.start
    quote = text[start : start + 2] if text[start] == "\\" else text[start]
    value = _QUOTED[quote].match(text, start)
    if value is None:
        return _Edit(start, start, None)
    content = value.group(1)
    if not content or content.lower() in _STATUS_WORDS:
        return _Edit(start, value.end(), None)
    inside = _redact_cookies(content) if pair.joined.endswith(_COOKIE_WORDS) else REDACTED
    return _Edit(start, value.end(), f"{quote}{inside}{value.group(2)}")


def _container_value(pair: _Pair) -> _Edit:
    end, replacement = _redact_container(pair.text, pair.start)
    return _Edit(pair.start, end, replacement)


def _header_value(pair: _Pair) -> _Edit:
    """An `Authorization` header: the value runs to the end of the line and may hold spaces.

    The scheme is kept, since which one was used can explain a failure. The value is not empty,
    and the space a scheme needs after it is not in it, so something always remains to redact.
    """
    text, start = pair.text, pair.start
    end = _value_end(text, start, pair.opener)
    if text[start:end].lower() in _STATUS_WORDS:
        return _Edit(start, end, None)
    scheme = _SCHEME.match(text, start, end)
    return _Edit(start if scheme is None else scheme.end(), end, REDACTED)


def _cookie_value(pair: _Pair) -> _Edit:
    """A key ending in a cookie word: to the end of the line, each cookie keeping its name."""
    text, start = pair.text, pair.start
    end = _value_end(text, start, pair.opener)
    if text[start:end].lower() in _STATUS_WORDS:
        return _Edit(start, end, None)
    return _Edit(start, end, _redact_cookies(text[start:end]))


def _block_value(pair: _Pair, line_end: int) -> _Edit:
    """A YAML block scalar (`password: |`): the secret is on the lines below."""
    text = pair.text
    line_start = text.rfind("\n", 0, pair.key_start) + 1
    key_indent = _end(_INDENT, text, line_start) - line_start
    block_end, block = _redact_block(text, line_end + 1, key_indent)
    return _Edit(line_end + 1, max(block_end, line_end + 1), block)


def _bare_value(pair: _Pair, depth: _Depth) -> _Edit:
    text, start = pair.text, pair.start
    if "authoriz" in pair.joined or "authoris" in pair.joined:
        scheme = _SCHEME.match(text, start)
        if scheme is not None:
            start = scheme.end()
    if pair.key_start and text[pair.key_start - 1] == ";":
        # In a connection string a value runs to the next `;` and may have spaces.
        end = _value_end(text, start, ";")
    else:
        end = _end(_BARE_VALUE, text, start)
    value = text[start:end]

    line_end = end
    while line_end < len(text) and _blank(text[line_end]):
        line_end += 1
    if line_end < len(text) and text[line_end] == "\n" and _BLOCK_INDICATOR.fullmatch(value):
        return _block_value(pair, line_end)

    # Empty, or the marker after a kept scheme, as in `Authorization=Bearer [redacted]`.
    if not value or value == REDACTED:
        return _Edit(start, end, None)
    prose = False
    if value.lower() in _ORDINARY_WORDS and not pair.quoted_key:
        prose = _reads_as_prose(
            text, pair.key_start, pair.floor, pair.separator_end, depth.at(pair.key_start)
        )
    if _keeps(value, pair.words, pair.sensitivity, prose):
        return _Edit(start, end, None)
    return _Edit(start, end, REDACTED)


def _value_edit(pair: _Pair, depth: _Depth) -> _Edit:
    text, start = pair.text, pair.start
    first = text[start]
    if first in _QUOTES or text.startswith(('\\"', "\\'"), start):
        return _quoted_value(pair)
    if first in "{[" and not text.startswith(REDACTED, start):
        return _container_value(pair)
    unquoted = not pair.quoted_key
    if pair.separator == ":" and unquoted and pair.joined.endswith(_AUTHORIZATION_WORDS):
        return _header_value(pair)
    if pair.joined.endswith(_COOKIE_WORDS):
        return _cookie_value(pair)
    return _bare_value(pair, depth)


def _redact_pairs(text: str) -> str:
    """Find each separator, read the key before it, and redact the value after a sensitive one."""
    pieces: list[str] = []
    copied = 0  # text before this is in pieces
    floor = 0  # a key cannot start before this
    depth = _Depth(text)
    while (found := _SEPARATOR.search(text, floor)) is not None:
        pair, floor = _read_pair(text, found.start(), floor)
        if pair is None:
            continue
        edit = _value_edit(pair, depth)
        if edit.replacement is not None:
            pieces.append(text[copied : edit.start])
            pieces.append(edit.replacement)
            copied = edit.end
        floor = max(edit.end, pair.separator_end)
    pieces.append(text[copied:])
    return "".join(pieces)


# --- the stages, in order ------------------------------------------------------------------------


def _private_key(found: re.Match[str]) -> str:
    return f"{found.group(1)}{REDACTED}{found.group(2) or ''}"


def _scheme_word(credential: str) -> bool:
    """Whether what follows `Bearer` or `Basic` is a word of a sentence rather than a secret."""
    return credential.rstrip("=").lower() in _SCHEME_PROSE


def _is_pair(found: re.Match[str]) -> bool:
    """Whether the run after a scheme word is a `name=value` pair rather than a credential.

    Only a lower-case name, one `=`, and then more characters or a marker (which the pair rule
    put there on an earlier pass). Base64 padding at the end is not a pair.
    """
    credential = found.group(2)
    name = _PAIR_NAME.match(credential)
    if name is None:
        return False
    return name.end() < len(credential) or found.string.startswith(REDACTED, found.end())


def _bearer(found: re.Match[str]) -> str | None:
    if _scheme_word(found.group(2)) or _is_pair(found):
        return None
    return found.group(1) + REDACTED


def _basic(found: re.Match[str]) -> str | None:
    credential = found.group(2)
    if _scheme_word(credential) or _is_pair(found):
        return None
    # `Basic` written as the header writes it takes any credential. In other cases the word is
    # common in prose (`basic configuration`), so the credential has to look like base64.
    if not found.group(1).startswith("Basic") and not (
        len(credential) >= 8
        and (len(credential) >= 16 or _DIGIT.search(credential) or _BASE64_MARK.search(credential))
    ):
        return None
    return found.group(1) + REDACTED


def _webhook(found: re.Match[str]) -> str:
    return found.group(1) + REDACTED


def _smtp_auth(found: re.Match[str]) -> str | None:
    mechanism = found.group(2).split("-")[0].upper()
    return None if mechanism in _SASL_MECHANISMS else found.group(1) + REDACTED


def _sub_declining(
    pattern: re.Pattern[str], text: str, replace: Callable[[re.Match[str]], str | None]
) -> str:
    """Like `pattern.sub`, but a match that is declined gives back all but its first group.

    In `Basic Basic dXNlcjpwYXNz` the first match is declined, and its "credential" is the
    scheme word of the second, which a plain `sub` would already have stepped over; in
    `--verbose -password x` the value of the first flag is the second flag.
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


def _userinfo_end(url: str) -> int:
    """Where the user information of a URL (without its scheme) ends, or -1 if it has none.

    The usual case is an `@` before the first `/`, `?`, `#` or blank, and the last such `@`
    ends it. A password can hold those characters unencoded, so when no `@` comes before them,
    a colon before them that is not a port (`u:pa/ss@host`) means credentials up to the last `@`.
    Without that colon, `host/path/user@example` is a path and is left alone.
    """
    last = url.rfind("@")
    if last <= 0:
        return -1
    stop = _URL_STOP.search(url, 0, last)
    if stop is None:
        return last
    early = url.rfind("@", 0, stop.start())
    if early >= 0:
        return early
    colon = url.find(":", 0, stop.start())
    if colon >= 0 and _PORT.fullmatch(url, colon + 1, stop.start()) is None:
        return last
    return -1


def _redact_userinfo(text: str) -> str:
    """Replace the user information of every URL, keeping the scheme and the host.

    The user name goes too: it is often a token, and the host is what diagnoses a failure. The
    scan moves past each URL it reads, so a long run of URL-like text is read once.
    """
    pieces: list[str] = []
    copied = position = 0
    while (found := _URL_START.search(text, position)) is not None:
        start = found.end()
        opener = text[found.start() - 1] if found.start() else ""
        end = _end(_URL_IN_QUOTES.get(opener, _URL_EXTENT), text, start)
        userinfo = _userinfo_end(text[start:end])
        if userinfo > 0:
            pieces.append(text[copied:start])
            pieces.append(REDACTED)
            copied = start + userinfo
        position = max(end, start)
    pieces.append(text[copied:])
    return "".join(pieces)


def _flag(found: re.Match[str]) -> str | None:
    name, space, value = found.groups()
    words = _words(name)
    sensitivity = _sensitivity(words)
    if sensitivity == _NOT_SENSITIVE or _keeps(value, words, sensitivity, prose=False):
        return None
    quote = value[0] if value[0] in _QUOTES else ""
    closing = quote if quote and len(value) > 1 and value.endswith(quote) else ""
    return f"{name}{space}{quote}{REDACTED}{closing}"


def _bare_userinfo(found: re.Match[str]) -> str:
    return f"{found.group(1)}:{REDACTED}@"


def _attached_flag(word: str, flags: dict[str, int]) -> tuple[int, int] | None:
    """The length of a flag written onto its value (`-pSECRET`, `--user=a:b`), and its mode."""
    for flag, mode in flags.items():
        attached = flag + "=" if flag.startswith("--") else flag
        if len(word) > len(attached) and word.startswith(attached):
            return len(attached), mode
    return None


def _redact_tool_flags(text: str) -> str:
    pieces: list[str] = []
    copied = position = 0
    while (tool := _TOOL.search(text, position)) is not None:
        flags = _TOOL_FLAGS[tool.group(1)]
        position = tool.end()
        while (argument := _ARGUMENT.match(text, position)) is not None:
            word, position = argument.group(1), argument.end()
            mode = flags.get(word)
            start = argument.start(1)
            if mode is not None:
                value = _ARGUMENT.match(text, position)
                if value is None or value.group(1).startswith("-"):
                    continue
                start, position = value.start(1), value.end()
            else:
                attached = _attached_flag(word, flags)
                if attached is None:
                    continue
                start += attached[0]
                mode = attached[1]
            value_text = text[start:position]
            if mode == _AFTER_COLON:
                colon = value_text.find(":")
                if colon < 0:
                    continue
                start += colon + 1
            if text[start:position] and text[start:position] != REDACTED:
                pieces.append(text[copied:start])
                pieces.append(REDACTED)
                copied = position
    pieces.append(text[copied:])
    return "".join(pieces)


def _xml_element(found: re.Match[str]) -> str | None:
    name, content = found.group(1), found.group(2)
    if (
        _sensitivity(_words(name)) != _SENSITIVE
        or not content.strip()
        or content == REDACTED
        or content.lower() in _STATUS_WORDS
    ):
        return None
    return found.group(0)[: found.start(2) - found.start()] + REDACTED + f"</{name}>"


def _input_tag(found: re.Match[str]) -> str:
    tag = found.group(0)
    attributes = {name.lower(): value[1:-1] for name, value in _ATTRIBUTE.findall(tag)}
    secret = attributes.get("type", "").lower() == "password" or any(
        _sensitivity(_words(attributes.get(name, ""))) != _NOT_SENSITIVE for name in ("name", "id")
    )
    if not secret:
        return tag

    def value(attribute: re.Match[str]) -> str:
        if attribute.group(1).lower() != "value" or len(attribute.group(2)) <= 2:
            return attribute.group(0)
        quote = attribute.group(2)[0]
        return (
            attribute.group(0)[: attribute.start(2) - attribute.start()] + quote + REDACTED + quote
        )

    return _ATTRIBUTE.sub(value, tag)


def _word_then_token(found: re.Match[str]) -> str | None:
    words = _words(found.group(1))
    sensitivity = _sensitivity(words)
    if sensitivity == _NOT_SENSITIVE or (
        sensitivity == _IF_RANDOM and not _looks_random(found.group(3))
    ):
        return None
    return found.group(1) + found.group(2) + REDACTED


def _built_in(text: str) -> str:
    text = _PRIVATE_KEY.sub(_private_key, text)
    text = _TOKENS.sub(REDACTED, text)
    text = _WEBHOOK.sub(_webhook, text)
    text = _sub_declining(_SMTP_AUTH, text, _smtp_auth)
    text = _sub_declining(_BEARER, text, _bearer)
    text = _sub_declining(_BASIC, text, _basic)
    text = _redact_userinfo(text)
    text = _BARE_USERINFO.sub(_bare_userinfo, text)
    text = _redact_tool_flags(text)
    text = _sub_declining(_XML_ELEMENT, text, _xml_element)
    text = _INPUT_TAG.sub(_input_tag, text)
    text = _sub_declining(_FLAG, text, _flag)
    text = _sub_declining(_WORD_THEN_TOKEN, text, _word_then_token)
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
