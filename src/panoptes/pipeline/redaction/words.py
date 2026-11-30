"""Which names hold a secret, and which words are ordinary enough to be left in a sentence.

A key name is put in one of four classes. A *secret* key (`password`, `api_key`, `client_secret`
and any name with such a part) always loses its value. A *prose* key is sensitive only through
a word that is also an English noun in messages (`token`, `session`, `auth`, `signature`), so in
a sentence the ordinary words after it are kept. A bare `key` loses a value that looks random.
Everything else is left alone.

No list here ever keeps the value of a secret key, and none judges a value by its shape: the
ordinary words are a fixed vocabulary of what diagnostics say, not a guess at what a secret
looks like.
"""

import re
from typing import NamedTuple

from panoptes.pipeline.redaction.text import lower_ascii

NOT_SENSITIVE, SECRET, PROSE, IF_RANDOM = range(4)

# Key names are split into words at separators and at case changes, so that `dbPassword`,
# `DB_PASSWORD`, `db.password` and `config['password']` read the same.
_KEY_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", re.ASCII)
# Every sensitive name holds one of these, whatever its spelling, so a name without one is
# dismissed before it is split: most separators in a log line follow an ordinary name.
_MAY_BE_SENSITIVE = re.compile(
    r"pass|pw|secret|key|cred|auth|token|sess|sid|sig|csrf|xsrf|cookie|bearer",
    re.IGNORECASE | re.ASCII,
)

# Looked for in the words joined together, so that `api_key`, `apiKey` and `X-Api-Key` match.
_SECRET_IN_NAME = (
    "password",
    "passwort",
    "passwd",
    "passphrase",
    # A tracker's per-user key, in the query of a torrent feed a reverse proxy logs.
    "passkey",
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
_PROSE_IN_NAME = ("token", "session", "sessid", "cookie", "signature")
# Short words that only count as a whole word of the name: `pass`, but not `passage`. A word
# that ends in `pass` (`DBPASS`, `PGPASS`) or holds `pwd` counts too.
_SECRET_WORDS = frozenset({"pass", "pw", "creds", "cred"})
# A word that starts or ends with `auth` counts as well (`authcode`, `authentication`, `oauth`,
# `basicauth`), unless it is one of the innocent words below.
_PROSE_WORDS = frozenset({"sid", "sig", "csrf", "xsrf", "bearer"})
# Words that contain a sensitive one without being about a secret.
_INNOCENT_WORDS = frozenset(
    {
        "authentic",
        "authenticate",
        "authenticated",
        "authenticates",
        "authenticating",
        "author",
        "authored",
        "authoring",
        "authorised",
        "authoritative",
        "authorities",
        "authority",
        "authorized",
        "authors",
        "authorship",
        "bypass",
        "compass",
        "encompass",
        "keyboard",
        "monkey",
        "overpass",
        "passenger",
        "passport",
        "surpass",
        "tokenization",
        "tokenize",
        "tokenized",
        "tokenizer",
        "tokenizers",
        "trespass",
        "underpass",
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
# `token_ttl`, `session_count`, `auth_url`, `POSTGRES_PASSWORD_FILE`, `oauth_provider`.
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
        "provider",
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
# Keys that name how many there are: a small number after one is a count.
_PLURAL_WORDS = frozenset(
    {"cookies", "credentials", "keys", "passwords", "secrets", "sessions", "signatures", "tokens"}
)
_COOKIE_WORDS = ("cookie", "cookie2")
_AUTHORIZATION_WORDS = ("authorization", "authorisation")


class Key(NamedTuple):
    """A key name's class, and what else its words say about its value."""

    kind: int
    counts: bool = False  # a plural, whose value may be a number of things
    cookie: bool = False  # the value is a cookie header's
    authorization: bool = False  # the value may start with a scheme word
    header: bool = False  # an `Authorization` header, whose value runs to the end of the line


_ORDINARY_KEY = Key(NOT_SENSITIVE)


def words_of(name: str) -> list[str]:
    return [word.lower() for word in _KEY_WORD.findall(name)]


def _is_secret(words: list[str], joined: str) -> bool:
    return (
        any(part in joined for part in _SECRET_IN_NAME)
        or any(word in _SECRET_WORDS or "pwd" in word or word.endswith("pass") for word in words)
        or any(
            word in ("key", "keys") and words[index - 1] in _KEY_OWNERS
            for index, word in enumerate(words)
            if index
        )
        # The owner and `key` written as one word: `masterkey`, `SIGNINGKEY`.
        or any(
            word.removesuffix("s").removesuffix("key") in _KEY_OWNERS
            for word in words
            if word.endswith(("key", "keys"))
        )
    )


def _is_prose(words: list[str], joined: str) -> bool:
    return any(part in joined for part in _PROSE_IN_NAME) or any(
        word in _PROSE_WORDS or word.startswith("auth") or word.endswith("auth") for word in words
    )


def classify(name: str) -> Key:
    """The class of a key, flag or element name."""
    if _MAY_BE_SENSITIVE.search(name) is None:
        return _ORDINARY_KEY
    words = [word for word in words_of(name) if word not in _INNOCENT_WORDS]
    if not words or words[-1] in _DESCRIPTIVE_LAST:
        return _ORDINARY_KEY
    if len(words) > 1 and words[0] in _DESCRIPTIVE_FIRST:
        return _ORDINARY_KEY
    joined = "".join(words)
    if _is_secret(words, joined):
        kind = SECRET
    elif _is_prose(words, joined):
        kind = PROSE
    elif words[-1] in ("key", "keys"):
        kind = IF_RANDOM
    else:
        return _ORDINARY_KEY
    return Key(
        kind,
        counts=words[-1] in _PLURAL_WORDS,
        cookie=joined.endswith(_COOKIE_WORDS),
        authorization="authoriz" in joined or "authoris" in joined,
        header=joined.endswith(_AUTHORIZATION_WORDS),
    )


_RANDOM = re.compile(r"[A-Za-z0-9+/_-]{20,}+={0,2}", re.ASCII)
_DIGIT = re.compile(r"[0-9]", re.ASCII)
_LETTER = re.compile(r"[A-Za-z]", re.ASCII)
COUNT = re.compile(r"[0-9]{1,6}", re.ASCII)


def looks_random(value: str) -> bool:
    """Whether a value after a bare `key` is a blob rather than a name: `key=user:42` is kept."""
    return (
        _RANDOM.fullmatch(value) is not None
        and _DIGIT.search(value) is not None
        and _LETTER.search(value) is not None
    )


def looks_random_to(text: str, start: int, end: int) -> bool:
    """The same of `text[start:end]`, read no further than the first character it cannot hold."""
    found = _RANDOM.match(text, start, end)
    return found is not None and found.end() == end and looks_random(text[start:end])


# The literals that say there is no value. Nothing else is kept after a secret key, so a
# password that is exactly one of these words is not redacted.
_NULL_WORDS = frozenset({"nil", "none", "null", "undefined"})
_NULL_WRAPPERS = (("<", ">"), ("(", ")"))


def is_null(value: str) -> bool:
    """Whether a value says there is none: `null`, `None`, Go's `<nil>`, C's `(null)`."""
    for opening, closing in _NULL_WRAPPERS:
        if value.startswith(opening) and value.endswith(closing):
            value = value[1:-1]
            break
    return lower_ascii(value) in _NULL_WORDS


# Words that follow `Bearer` or `Basic` to describe a credential rather than be one: `Bearer
# token …`, `basic authentication header …`. They are stepped over, and the word after them is
# looked at in turn.
SCHEME_DESCRIPTORS = frozenset(
    {
        "access",
        "auth",
        "authentication",
        "authorisation",
        "authorization",
        "basic",
        "bearer",
        "credential",
        "credentials",
        "header",
        "http",
        "scheme",
        "token",
        "tokens",
    }
)
# The parameters of an authentication challenge (`WWW-Authenticate: Bearer realm="example"`),
# which follow a scheme word and hold no credential.
CHALLENGE_PARAMETERS = frozenset(
    {"charset", "error", "error_description", "error_uri", "realm", "scope"}
)
# The mechanisms a mail server lists after `AUTH`.
SASL_MECHANISMS = frozenset(
    {"cram", "digest", "gssapi", "login", "ntlm", "oauthbearer", "plain", "scram", "xoauth2"}
)

# What diagnostics say after `token:`, `session:` or `auth:`. After a prose key in a sentence
# the leading run of these words is kept and the first word that is not one of them is
# redacted, so a word missing from the list costs one word of a message, and a word on it
# would let through only a secret that is exactly that word.
ORDINARY_WORDS = SCHEME_DESCRIPTORS | frozenset(
    {
        "a",
        "aborted",
        "about",
        "accepted",
        "active",
        "added",
        "after",
        "again",
        "all",
        "allowed",
        "already",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "attempt",
        "attempts",
        "available",
        "bad",
        "be",
        "because",
        "been",
        "before",
        "being",
        "but",
        "by",
        "cache",
        "cached",
        "call",
        "can",
        "cannot",
        "certificate",
        "changed",
        "check",
        "checked",
        "client",
        "closed",
        "code",
        "complete",
        "completed",
        "config",
        "configuration",
        "configured",
        "connect",
        "connected",
        "connection",
        "context",
        "cookie",
        "could",
        "created",
        "data",
        "deadline",
        "decode",
        "decoded",
        "deleted",
        "denied",
        "dial",
        "did",
        "disabled",
        "disconnected",
        "do",
        "does",
        "done",
        "due",
        "during",
        "empty",
        "enabled",
        "ended",
        "eof",
        "error",
        "errors",
        "exceeded",
        "exists",
        "expected",
        "expired",
        "expires",
        "failed",
        "failure",
        "false",
        "fetch",
        "fetched",
        "for",
        "forbidden",
        "format",
        "found",
        "from",
        "generated",
        "get",
        "given",
        "got",
        "granted",
        "had",
        "handshake",
        "has",
        "have",
        "host",
        "if",
        "ignored",
        "in",
        "incorrect",
        "info",
        "init",
        "initialised",
        "initialized",
        "internal",
        "into",
        "invalid",
        "invalidated",
        "is",
        "issued",
        "it",
        "its",
        "jwt",
        "length",
        "limit",
        "loaded",
        "loading",
        "locked",
        "logged",
        "login",
        "logout",
        "long",
        "lookup",
        "lost",
        "malformed",
        "may",
        "message",
        "method",
        "mismatch",
        "missing",
        "must",
        "name",
        "need",
        "needed",
        "needs",
        "network",
        "new",
        "news",
        "no",
        "not",
        "now",
        "oauth",
        "oauth2",
        "of",
        "off",
        "ok",
        "okay",
        "old",
        "on",
        "only",
        "open",
        "opened",
        "optional",
        "or",
        "out",
        "parse",
        "parsed",
        "passed",
        "password",
        "peer",
        "pending",
        "permission",
        "present",
        "provided",
        "read",
        "ready",
        "reason",
        "received",
        "refresh",
        "refreshed",
        "refreshing",
        "refused",
        "rejected",
        "removed",
        "renewed",
        "request",
        "requested",
        "required",
        "reset",
        "response",
        "retry",
        "retrying",
        "returned",
        "revoked",
        "rotated",
        "saved",
        "secret",
        "sent",
        "server",
        "session",
        "set",
        "setup",
        "short",
        "should",
        "signature",
        "skipped",
        "started",
        "starting",
        "state",
        "status",
        "still",
        "stopped",
        "store",
        "stored",
        "succeeded",
        "success",
        "successful",
        "successfully",
        "support",
        "supported",
        "tcp",
        "that",
        "the",
        "then",
        "this",
        "time",
        "timed",
        "timeout",
        "tls",
        "to",
        "too",
        "true",
        "type",
        "udp",
        "unable",
        "unauthenticated",
        "unauthorised",
        "unauthorized",
        "unavailable",
        "unexpected",
        "unknown",
        "unset",
        "unsupported",
        "until",
        "up",
        "updated",
        "use",
        "used",
        "user",
        "using",
        "valid",
        "validated",
        "validation",
        "value",
        "verification",
        "verified",
        "verify",
        "was",
        "were",
        "when",
        "while",
        "will",
        "with",
        "without",
        "write",
        "wrong",
        "x509",
        "yes",
        "yet",
    }
)


def is_ordinary(word: str) -> bool:
    """Whether a word of a sentence is one that diagnostics use, or says there is no value."""
    lowered = lower_ascii(word)
    return lowered in ORDINARY_WORDS or lowered in _NULL_WORDS or is_null(word)


# The names of fields that sit beside a secret in an object, as opposed to a secret used as a
# key (`api_keys: {"<key>": "service"}`). Inside the value of a sensitive key, an inner key is
# kept only if every word of it is on this list, an ordinary word, or part of the vocabulary
# of sensitive names.
_FIELD_WORDS = frozenset(
    {
        "account",
        "audience",
        "domain",
        "email",
        "env",
        "expiry",
        "group",
        "groups",
        "headers",
        "hostname",
        "id",
        "key",
        "keys",
        "kind",
        "mode",
        "options",
        "params",
        "path",
        "port",
        "provider",
        "realm",
        "region",
        "role",
        "roles",
        "scope",
        "scopes",
        "settings",
        "tenant",
        "uri",
        "url",
        "username",
        "values",
        "version",
    }
)
_NAME_WORDS = (
    ORDINARY_WORDS
    | _FIELD_WORDS
    | _SECRET_WORDS
    | _PROSE_WORDS
    | _KEY_OWNERS
    | _PLURAL_WORDS
    | frozenset(_SECRET_IN_NAME)
    | frozenset(_PROSE_IN_NAME)
    | frozenset({"api", "digest", "passwd", "pwd", "refresh"})
)
_SHORT_NUMBER = re.compile(r"[0-9]{1,2}", re.ASCII)
_NAME = re.compile(r"[A-Za-z0-9_.-]++", re.ASCII)


def is_field_name(name: str) -> bool:
    """Whether a key inside the value of a sensitive key is a field's name, not a secret."""
    words = words_of(name)
    return (
        _NAME.fullmatch(name) is not None
        and all(word in _NAME_WORDS or _SHORT_NUMBER.fullmatch(word) for word in words)
        and any(word in _NAME_WORDS for word in words)
    )
