"""The redaction rules crossed with each other, generated.

The corpus holds the lines someone thought of. This file builds the combinations nobody wrote
down: every spelling of a key with every separator, value form, prefix and follower; every
token shape touching every other; every scheme word with every follower; every tool with every
way of writing its flag. For each one it asserts that no part of the secret is left, and it
reports every failing combination of a class in one failure.

A combination that is a documented gap is excluded by name, with its reason beside it, never by
narrowing a generator. Everything is built here from harmless pieces, as in the corpus.
"""

import itertools
import string
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence

import pytest

from corpus import secrets as corpus
from corpus.secrets import CURL, GITHUB_PAT_CLASSIC, JWT, PANOPTES_TOKENS, SHAPED_TOKENS
from leaks import survives
from panoptes.pipeline.normalise import to_events
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.pipeline.redaction.words import ORDINARY_WORDS
from panoptes.pipeline.select import is_candidate
from panoptes.pipeline.types import Level, RawLine

REDACTOR = Redactor()


def _body(alphabet: str, length: int) -> str:
    return (alphabet * (length // len(alphabet) + 1))[:length]


# One secret of each kind that a rule might treat differently. None is recognisable by shape.
LETTERS = "letmein" + "now"  # short, all letters
MIXED = "Zq9x" + "Lm2w"  # short, mixed
LONG = "tk" + _body("A7f", 38)  # a long token
PADDED = "QmFzZTY0" + "cGFkZGVk" + "Zg=="  # base64 with padding
WORD = "refused"  # a value that is an ordinary word
SECRETS = (LETTERS, MIXED, LONG, PADDED, WORD)
assert WORD in ORDINARY_WORDS


def _report(failures: list[tuple[str, str, str]], total: int) -> None:
    """Fail once, with the count by class and the first combinations of each class."""
    if not failures:
        return
    by_class = Counter(kind for kind, _, _ in failures)
    shown: Counter[str] = Counter()
    lines = [f"{len(failures)} of {total} combinations failed: {dict(by_class)}"]
    for kind, line, out in failures:
        shown[kind] += 1
        if shown[kind] <= 8:
            lines.append(f"[{kind}] {line!r}\n    -> {out!r}")
    pytest.fail("\n".join(lines), pytrace=False)


# --- pairs -----------------------------------------------------------------------------------

# Keys whose value always goes, in every spelling a log uses: snake, kebab, camel, upper,
# dotted, subscripted and environment-style.
SECRET_KEYS = (
    "password",
    "Password",
    "PASSWORD",
    "db_password",
    "db-password",
    "dbPassword",
    "DB_PASSWORD",
    "db.password",
    "config['password']",
    'env["DB_PASSWORD"]',
    "MYSQL_ROOT_PASSWORD",
    "passwd",
    "pwd",
    "secret",
    "client_secret",
    "clientSecret",
    "api_key",
    "api-key",
    "apiKey",
    "apikey",
    "X-Api-Key",
    "access_key",
    "private_key",
    "credential",
    "credentials",
    "Authorization",
)
# Keys that are sensitive only through a word that is also a noun in messages.
PROSE_KEYS = (
    "token",
    "Token",
    "TOKEN",
    "session",
    "auth",
    "signature",
    "authentication",
    "access_token",
    "refreshToken",
    "X-Auth-Token",
    "session_id",
    "sessionId",
    "oauth_token",
    "oauth",
    "authcode",
    "authdata",
    "authentication_string",
    "bearer",
    "app.auth.token",
    "config['token']",
)
COOKIE_KEYS = ("cookie", "Cookie", "session_cookie", "Set-Cookie")
KEYS = SECRET_KEYS + PROSE_KEYS + COOKIE_KEYS

SEPARATORS = ("=", ":", " = ", ": ", "=>", " => ", ":=", ":\t", "\t=\t")

FORMS: dict[str, Callable[[str], str]] = {
    "bare": lambda s: s,
    "double quotes": lambda s: f'"{s}"',
    "single quotes": lambda s: f"'{s}'",
    "backticks": lambda s: f"`{s}`",
    "escaped quotes": lambda s: f'\\"{s}\\"',
    "escaped quotes inside": lambda s: f'"a\\"{s}\\"b"',
    "bytes, single quotes": lambda s: f"b'{s}'",
    "bytes, double quotes": lambda s: f'b"{s}"',
    "a wrapper": lambda s: f'Some("{s}")',
    "triple quotes": lambda s: f'"""{s}"""',
    "a list": lambda s: f'["{s}"]',
    "a bare list": lambda s: f"[{s}]",
    "an object": lambda s: f'{{"value": "{s}"}}',
    "a bare object": lambda s: f"{{value: {s}}}",
    "a list over lines": lambda s: f'[\n  "{s}"\n]',
    "ending in =": lambda s: f"{s}=",
    "ending in ==": lambda s: f"{s}==",
    "a marker after": lambda s: f"{s}{REDACTED}",
    "a marker before": lambda s: f"{REDACTED}{s}",
}


class Prefix:
    """What stands around a pair: text before and after it, and how that changes the rules."""

    def __init__(
        self, before: str, after: str = "", *, quoted_key: bool = False, scheme: bool = False
    ) -> None:
        self.before, self.after = before, after
        self.quoted_key, self.scheme = quoted_key, scheme
        # Inside a structure a pair is never part of a sentence.
        self.structure = bool(after)


PREFIXES: dict[str, Prefix] = {
    "none": Prefix(""),
    "a timestamp": Prefix("2026-11-10T03:04:05Z "),
    "a level": Prefix("ERROR "),
    "a Compose service": Prefix("web-1  | "),
    "a logger name": Prefix("[app.worker] "),
    "JSON": Prefix('{"user": "bob", ', "}", quoted_key=True),
    "a Go struct dump": Prefix("&{Host:db ", " Port:5432}"),
    "a YAML flow map": Prefix("{user: bob, ", "}"),
    "Bearer": Prefix("Bearer ", scheme=True),
    "basic": Prefix("basic ", scheme=True),
}

FOLLOWERS = (
    "",
    *string.punctuation,
    " user=bob",
    ", user=bob",
    "; user=bob",
    "\nnext line",
)

# The words that may end a word of a sentence without making it something else.
_SENTENCE_PUNCTUATION = ".:!?"


def _in_sentence(key: str, separator: str, prefix: Prefix) -> bool:
    """Whether a pair is where an ordinary word after a prose key is kept, by design."""
    return (
        key in PROSE_KEYS
        and "-" not in key  # a header name
        and "[" not in key  # a subscript
        and separator[-1] in " \t"
        and not prefix.structure
        and not prefix.quoted_key
    )


def _pair_cases(
    keys: Iterable[str],
    separators: Iterable[str],
    forms: Iterable[str],
    secrets: Iterable[str],
    prefixes: Iterable[str] = ("none",),
    followers: Iterable[str] = ("",),
) -> Iterator[tuple[str, str, str, str]]:
    """Yield each combination as its class, its line, its key and its secret."""
    for name, key, separator, form, secret, follower in itertools.product(
        prefixes, keys, separators, forms, secrets, followers
    ):
        prefix = PREFIXES[name]
        # Excluded: a prose key in a sentence keeps an ordinary word, and that is the rule,
        # not a gap. The keep matrix below asserts those lines come back unchanged.
        if secret == WORD and form == "bare" and _in_sentence(key, separator, prefix):
            continue
        written = f'"{key}"' if prefix.quoted_key else key
        line = f"{prefix.before}{written}{separator}{FORMS[form](secret)}{follower}{prefix.after}"
        kind = f"pair: {form}, after {name}" if name != "none" else f"pair: {form}"
        # After a scheme word the name of a pair may itself be the credential, so it goes too.
        yield kind, line, "" if prefix.scheme else key, secret


def _check_pairs(cases: Iterable[tuple[str, str, str, str]]) -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for kind, line, key, secret in cases:
        total += 1
        out = REDACTOR.redact(line)
        if survives(secret, out) or key not in out or REDACTED not in out:
            failures.append((kind, line, out))
    _report(failures, total)


def test_every_key_with_every_separator_and_value_form() -> None:
    _check_pairs(_pair_cases(KEYS, SEPARATORS, FORMS, SECRETS))


def test_a_pair_after_every_prefix() -> None:
    keys = ("password", "DB_PASSWORD", "apiKey", "client_secret", "token", "auth", "session_id")
    forms = (
        "bare",
        "double quotes",
        "single quotes",
        "a bare list",
        "an object",
        "a list over lines",
        "ending in ==",
    )
    _check_pairs(_pair_cases(keys, ("=", ": ", ":", " = "), forms, SECRETS, prefixes=PREFIXES))


def test_a_pair_before_every_follower() -> None:
    keys = ("password", "api_key", "token", "auth", "X-Api-Key", "cookie")
    forms = ("bare", "ending in =", "double quotes", "bytes, single quotes", "a bare list")
    secrets = (LETTERS, PADDED, WORD)
    _check_pairs(_pair_cases(keys, ("=", ": ", ":"), forms, secrets, followers=FOLLOWERS))


# --- a pair after a pair ---------------------------------------------------------------------

# A value that is kept (it says there is no value, or is a count or a marker) takes up only
# itself, and one that goes takes up no more than it is: either way the pair that follows it,
# however it is joined on, is read as a pair and loses its value.
EARLIER = "Hj4k" + "Vb7n"  # the first pair's secret, where it has one
KEPT_VALUES = (
    "null",
    "None",
    "nil",
    "undefined",
    "<nil>",
    "(null)",
    "",
    '""',
    "''",
    '"null"',
    REDACTED,
    f'"{REDACTED}"',
    "9",
    "0",
    SHAPED_TOKENS[0],  # a marker by the time the pair is read
    SHAPED_TOKENS[-1],
)
REDACTED_FORMS = (
    "bare",
    "double quotes",
    "single quotes",
    "escaped quotes",
    "bytes, single quotes",
    "a list",
    "a bare list",
    "an object",
    "ending in =",
    "a marker after",
    "a marker before",
)
FIRST_VALUES = (*KEPT_VALUES, *(FORMS[form](EARLIER) for form in REDACTED_FORMS))
FIRST_KEYS = ("password", "token", "tokens", "sessions", "cookie")
FIRST_SEPARATORS = ("=", ":", ": ")
PAIR_JOINERS = (",", "&", ";", "|", " ", "", ", ", "},{")
# How the second pair is written. The third is JSON's `,"k":` once a comma joins it on. The
# last two are no pair at all, but a credential announced by a word, which a value glued on in
# front of them must not hide either.
SECOND_PAIRS: dict[str, Callable[[str, str], str]] = {
    "key=value": lambda key, s: f"{key}={s}",
    "key:value": lambda key, s: f"{key}:{s}",
    "quoted key and value": lambda key, s: f'"{key}":"{s}"',
    "a blank after the colon": lambda key, s: f"{key}: {s}",
    "a blank around =": lambda key, s: f"{key} = {s}",
    "a blank around :": lambda key, s: f"{key} : {s}",
    "a blank around :=": lambda key, s: f"{key} := {s}",
    "a blank around =>": lambda key, s: f"{key} => {s}",
    "a quoted key and a blank around =": lambda key, s: f'"{key}" = "{s}"',
    "a scheme word": lambda _, s: f"Bearer {s}",
    "a flag": lambda _, s: f"--password {s}",
    # A quoted value with blanks in it, which runs past the end of a bare value glued in front.
    "a quoted value with blanks": lambda key, s: f'"{key}":"one two {s}"',
    # The same inside a string that holds a structure, its quotes escaped.
    "an escaped quoted value with blanks": lambda key, s: f'\\"{key}\\":\\"one two {s}\\"',
}
# The forms whose value follows a blank, where an ordinary word after a prose key is kept. A
# quoted value goes whole, whatever its words.
_AFTER_A_BLANK = frozenset(
    name
    for name, write in SECOND_PAIRS.items()
    if " s" in write("k", "s") and not name.endswith("quoted value with blanks")
)
SECOND_KEYS = ("api_key", "token")
SECOND_SECRETS = (MIXED, WORD)
# What the two pairs stand in: a log line or a JSON object.
SURROUNDINGS = ("INFO {} user=bob", '{{"name":"bob",{},"email":"a@b"}}')


def _kept_after_a_blank(second: str, second_key: str) -> bool:
    """Whether an ordinary word as the second value is kept by design, not by a gap."""
    if second == "a scheme word":
        return True  # `Bearer refused` is a sentence
    return second_key in PROSE_KEYS and second in _AFTER_A_BLANK and second != "a flag"


def _not_a_word_start(second: str, before: str, joiner: str) -> bool:
    """Whether a scheme word or a flag is glued to what is before it, which makes it no word.

    Excluded, as documented gaps: a flag is a flag only at the start of an argument (`x,--password
    y` is one argument), and a scheme word glued to a letter or a digit (`xBearer y`) is part of
    a longer word.
    """
    if second == "a flag":
        return not joiner[-1:].isspace()
    if second == "a scheme word" and not joiner:
        return before[-1:].isalnum()
    return False


def _pair_after_pair_cases() -> Iterator[tuple[str, str, tuple[str, ...]]]:
    for value, key, separator, joiner, second, second_key, secret, around in itertools.product(
        FIRST_VALUES,
        FIRST_KEYS,
        FIRST_SEPARATORS,
        PAIR_JOINERS,
        SECOND_PAIRS,
        SECOND_KEYS,
        SECOND_SECRETS,
        SURROUNDINGS,
    ):
        # Excluded: an ordinary word after a prose key and a blank is kept where the pair is
        # in a sentence, which is the rule and not a gap. Whether this one is depends on the
        # joiner, and the keep matrix below is what pins those lines.
        if secret == WORD and _kept_after_a_blank(second, second_key):
            continue
        # Excluded: a key glued straight on to a provider token, with its own value after a
        # blank. The token's shape runs through the letters of the key (`AKIA…token` is one
        # word to any reader), so no key is left to say that the next word is a value.
        if value in SHAPED_TOKENS and not joiner and second in _AFTER_A_BLANK:
            continue
        if _not_a_word_start(second, value, joiner):
            continue
        first_key = f'"{key}"' if around.startswith("{{") else key
        pairs = f"{first_key}{separator}{value}{joiner}{SECOND_PAIRS[second](second_key, secret)}"
        # Excluded: the first secret under a cookie key, which with the second pair glued to
        # it may be the name of a cookie (`x|token=y` is a cookie called `x|token`), and a
        # cookie's name is kept by design. The second secret still has to go.
        secrets = (secret,) if key in COOKIE_KEYS else (secret, EARLIER)
        yield f"pair after pair: joined by {joiner!r}", around.format(pairs), secrets


# A credential that a rule before the pair rule redacts: a tool's flag, SMTP, SQL, a scheme word.
# Each runs to the next blank, so what is glued on to it is part of what that rule reads.
CREDENTIALS = (
    f"{CURL} -u bob:{EARLIER}",
    f"mysql -p{EARLIER}",
    f"AUTH PLAIN {EARLIER}",
    f"ALTER USER app PASSWORD '{EARLIER}'",
    f"IDENTIFIED BY '{EARLIER}'",
    f"Bearer {EARLIER}",
    f"Basic {EARLIER}",
    f"--password {EARLIER}",
    f"--password '{EARLIER}'",
)


def _pair_after_credential_cases() -> Iterator[tuple[str, str, tuple[str, ...]]]:
    for credential, joiner, second, second_key, secret, around in itertools.product(
        CREDENTIALS,
        PAIR_JOINERS,
        SECOND_PAIRS,
        SECOND_KEYS,
        SECOND_SECRETS,
        ("INFO {} user=bob", "{}"),
    ):
        if secret == WORD and _kept_after_a_blank(second, second_key):
            continue
        if _not_a_word_start(second, credential, joiner):
            continue
        line = around.format(f"{credential}{joiner}{SECOND_PAIRS[second](second_key, secret)}")
        yield f"pair after a credential: joined by {joiner!r}", line, (secret, EARLIER)


def _check_both(cases: Iterable[tuple[str, str, tuple[str, ...]]]) -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for kind, line, secrets in cases:
        total += 1
        out = REDACTOR.redact(line)
        if any(survives(secret, out) for secret in secrets):
            failures.append((kind, line, out))
    _report(failures, total)


def test_a_pair_after_any_value_and_any_joiner_is_redacted() -> None:
    _check_both(_pair_after_pair_cases())


def test_a_pair_after_a_credential_that_no_pair_holds_is_redacted() -> None:
    _check_both(_pair_after_credential_cases())


# --- secrets with punctuation in them ---------------------------------------------------------

# A password may start with, hold or end in any punctuation character. Unquoted, it runs to the
# next blank whatever that character is.
PLACES: dict[str, Callable[[str], str]] = {
    "leading": lambda mark: f"{mark}{MIXED}",
    "inner": lambda mark: f"{MIXED[:4]}{mark}{MIXED[4:]}",
    "trailing": lambda mark: f"{MIXED}{mark}",
}


def _is_no_pair(key: str, separator: str, place: str, mark: str) -> bool:
    """The combinations that are not a key and its value, by the syntax itself."""
    if place == "leading" and separator[-1] == mark and mark in "=:":
        return True  # `password==x` is a comparison and `password::x` a scope
    # In a cookie header `name=value` is a cookie, and the name is kept by design.
    return key in COOKIE_KEYS and mark == "=" and place == "inner"


def test_a_bare_value_with_punctuation_anywhere_in_it() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for key, separator, place, mark in itertools.product(
        KEYS, SEPARATORS, PLACES, string.punctuation
    ):
        if _is_no_pair(key, separator, place, mark):
            continue
        for line in (
            f"{key}{separator}{PLACES[place](mark)}",
            f"ERROR {key}{separator}{PLACES[place](mark)} user=bob",
        ):
            total += 1
            out = REDACTOR.redact(line)
            if survives(MIXED, out) or key not in out:
                failures.append((f"{place} {mark!r}", line, out))
    _report(failures, total)


def test_a_credential_with_punctuation_anywhere_in_it() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for scheme, place, mark in itertools.product(SCHEMES, PLACES, string.punctuation):
        for line in (
            f"retry {scheme} {PLACES[place](mark)}",
            f"retry {scheme} {PLACES[place](mark)} after 401",
        ):
            total += 1
            out = REDACTOR.redact(line)
            if survives(MIXED, out) or scheme not in out:
                failures.append((f"scheme, {place} {mark!r}", line, out))
    _report(failures, total)


def test_the_fixed_text_of_the_matrix_holds_no_part_of_a_secret() -> None:
    # Otherwise a survivor could be reported that was never part of a secret.
    fixed = [
        *KEYS,
        *FOLLOWERS,
        *(text for prefix in PREFIXES.values() for text in (prefix.before, prefix.after)),
        *(form("") for form in FORMS.values()),
        *KEPT_VALUES,
        *PAIR_JOINERS,
        *SURROUNDINGS,
        *(pair(key, "") for pair in SECOND_PAIRS.values() for key in SECOND_KEYS),
        *LOG_PREFIXES,
        *KEY_LEADS,
        *(block("") for block in BLOCKS.values()),
        *BLOCK_FOLLOWERS,
        *(body(name, "") for body in ELEMENT_BODIES.values() for name in ELEMENTS),
        *OPEN_TAGS,
        *(reading("") for reading in GLUED_READINGS.values()),
    ]
    for secret in (*SECRETS, EARLIER):
        assert not any(survives(secret, text) for text in fixed), secret


# --- a value on the lines after its key, as the joiner hands it over -------------------------

# The corpus and the matrix above give a multi-line value as bare text, but in a real event the
# first line carries the logger's prefix and the joiner decides which lines follow it. So these
# cases are written as a container would write them, line by line, joined by `to_events`, and
# each event that the runner would keep text of is redacted as the runner redacts it: one with
# a level, at the lowest minimum a user can set, or one that reads badly without one.
LOG_PREFIXES = (
    "",
    "ERROR ",
    "WARN  ",
    "2026-11-10 10:00:00 ERROR [app] ",
    "web-1  | 2026-11-10T03:04:05Z ERROR ",
)
KEY_LEADS = ("", "invalid settings: ")
BLOCK_SEPARATORS = (":", " :", "=")
BLOCKS: dict[str, Callable[[str], str]] = {
    "indented": lambda s: f"  {s}",
    "deeper": lambda s: f"      {s}",
    "a tab": lambda s: f"\t{s}",
    "a list item": lambda s: f"  - {s}",
    "an inner pair": lambda s: f"  value: {s}",
    "a secret as a key": lambda s: f"  {s}: service",
    "after a field": lambda s: f"  user: app\n  value: {s}",
    "an environment entry": lambda s: f"  - name: x\n    value: {s}",
    "a quoted line": lambda s: f'  "{s}"',
}
BLOCK_FOLLOWERS = ("", "\nnext line")
_EVENT_LINE_BYTES = 16_384


def _redacted_events(lines: Sequence[str]) -> list[str]:
    raw = [RawLine(i, line) for i, line in enumerate(lines)]
    return [
        REDACTOR.redact(event.text)
        for event in to_events(raw, _EVENT_LINE_BYTES)
        if is_candidate(event, Level.DEBUG)
    ]


def _check_events(cases: Iterable[tuple[str, str, Sequence[str]]]) -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for kind, text, secrets in cases:
        total += 1
        out = "\n".join(_redacted_events(text.split("\n")))
        if any(survives(secret, out) for secret in secrets):
            failures.append((kind, text, out))
    _report(failures, total)


def _block_cases(keys: Sequence[str] = SECRET_KEYS) -> Iterator[tuple[str, str, Sequence[str]]]:
    for prefix, lead, key, separator, block, secret, follower in itertools.product(
        LOG_PREFIXES, KEY_LEADS, keys, BLOCK_SEPARATORS, BLOCKS, SECRETS, BLOCK_FOLLOWERS
    ):
        # Excluded: an ordinary word used as a key inside a block reads as the name of a
        # field, which a block keeps (as `password:\n  refused: x` does with no prefix).
        if block == "a secret as a key" and secret == WORD:
            continue
        text = f"{prefix}{lead}{key}{separator}\n{BLOCKS[block](secret)}{follower}"
        yield f"block: {block}, after {prefix or 'nothing'!r}", text, (secret,)


def test_a_secret_key_that_ends_its_line_takes_the_lines_after_it() -> None:
    _check_events(_block_cases())


# A token-class key that is a name, not a word of a sentence: it says more than one word
# (`access_token`, `sessionId`, `X-Auth-Token`), or it is a cookie header. The words `token`,
# `session` and `auth` alone are left out, since `could not read token:` ends a sentence.
TOKEN_NAME_KEYS = (
    "access_token",
    "refreshToken",
    "X-Auth-Token",
    "session_id",
    "sessionId",
    "oauth_token",
    "authentication_string",
    "app.auth.token",
)
TOKEN_BLOCK_KEYS = TOKEN_NAME_KEYS + COOKIE_KEYS


def test_a_token_name_that_ends_its_line_takes_the_lines_after_it() -> None:
    _check_events(_block_cases(TOKEN_BLOCK_KEYS))


PROSE_WORD_KEYS = ("token", "Token", "TOKEN", "session", "auth", "signature", "bearer")
STACK_TRACES = ('  File "app.py", line 3, in main', "\tat app.Main.run(Main.java:3)")


def test_a_prose_word_that_ends_a_sentence_keeps_the_trace_after_it() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for prefix, key, separator, trace in itertools.product(
        LOG_PREFIXES[1:], (*PROSE_WORD_KEYS, "key"), BLOCK_SEPARATORS[:1], STACK_TRACES
    ):
        total += 1
        text = f"{prefix}could not read {key}{separator}\n{trace}"
        out = "\n".join(_redacted_events(text.split("\n")))
        if out != text:
            failures.append((f"prose word {key!r}", text, out))
    _report(failures, total)


ELEMENTS = ("password", "secret", "client_secret", "ns:password")
ELEMENT_BODIES: dict[str, Callable[[str, str], str]] = {
    "closed on its own line": lambda name, s: f"<{name}>\n  {s}\n</{name}>",
    "closed after its text": lambda name, s: f"<{name}>\n  {s}</{name}>",
    "never closed": lambda name, s: f"<{name}>\n  {s}",
    "text on the tag's line": lambda name, s: f"<{name}>{s}\n</{name}>",
    "CDATA closed": lambda name, s: f"<{name}><![CDATA[{s}]]></{name}>",
}


def test_a_sensitive_element_over_lines_is_redacted() -> None:
    _check_events(
        (f"element: {body}", f"{prefix}could not parse {ELEMENT_BODIES[body](name, s)}", (s,))
        for prefix, name, body, s in itertools.product(
            LOG_PREFIXES, ELEMENTS, ELEMENT_BODIES, SECRETS
        )
    )


OPEN_TAGS = ("<password>", "<secret>", '<entry key="password">', "<client_secret>", "<token>")
GLUED_READINGS: dict[str, Callable[[str], str]] = {
    "a quoted pair": lambda s: f'secret="{s}"/>',
    "a JSON pair": lambda s: f'{{"password"= "{s}"}}',
    "a pair after a blank": lambda s: f"api_key: {s}",
    "AUTH PLAIN": lambda s: f"AUTH PLAIN {s}",
    "AUTH LOGIN": lambda s: f"AUTH LOGIN {s}",
    "Bearer": lambda s: f"Bearer {s}",
    "basic": lambda s: f"basic {s} done",
    "a flag": lambda s: f"--password {s}",
    "the value itself": lambda s: f"{s} more",
}


SCHEME_READINGS = frozenset({"AUTH PLAIN", "AUTH LOGIN", "Bearer", "basic"})


def test_what_another_rule_reads_after_an_open_tag_is_redacted() -> None:
    # The value glued to an open tag on one line is redacted last, after every other rule has
    # read the line, so a pair, a scheme or a flag glued to the tag keeps its own reading.
    _check_events(
        (f"open tag: {reading}", f"{prefix}{tag}{GLUED_READINGS[reading](s)}", (s,))
        for prefix, tag, reading, s in itertools.product(
            LOG_PREFIXES, OPEN_TAGS, GLUED_READINGS, SECRETS
        )
        # Excluded: an ordinary word after a scheme word is not its credential, by design of
        # the scheme rules (`AUTH PLAIN refused`), wherever the scheme word stands.
        if not (s == WORD and reading in SCHEME_READINGS)
    )


def _corpus_cases() -> Iterator[tuple[str, list[str]]]:
    for name in sorted(dir(corpus)):
        cases = getattr(corpus, name)
        if name.endswith("CASES") and isinstance(cases, list):
            yield from cases


MULTI_LINE_CASES = sorted(
    {text: secrets for text, secrets in _corpus_cases() if "\n" in text}.items()
)


def test_every_multi_line_case_of_the_corpus_after_a_log_prefix() -> None:
    _check_events(
        (f"corpus, after {prefix or 'nothing'!r}", f"{prefix}{text}", secrets)
        for prefix in LOG_PREFIXES
        for text, secrets in MULTI_LINE_CASES
    )


# --- the keep matrix -------------------------------------------------------------------------

# A sentence that ends in a prose key, a colon and a blank: where ordinary words are kept.
SENTENCES = ("failed to refresh {key}: {word}", "{key}: {word}", "2026-11-10 WARN {key}: {word}")
PLAIN_PROSE_KEYS = tuple(key for key in PROSE_KEYS if "-" not in key and "[" not in key)


def test_an_ordinary_word_after_a_prose_key_in_a_sentence_is_kept() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for sentence, key, word in itertools.product(SENTENCES, PLAIN_PROSE_KEYS, ORDINARY_WORDS):
        for line in (
            sentence.format(key=key, word=word),
            sentence.format(key=key, word=f"{word} {word}."),
        ):
            total += 1
            out = REDACTOR.redact(line)
            if out != line:
                failures.append(("kept", line, out))
    _report(failures, total)


def test_an_ordinary_word_after_a_secret_key_is_redacted() -> None:
    # No word list ever keeps the value of a secret key, wherever the pair sits.
    templates = ("{key}: {word}", "INFO {key}: {word}", "{key}={word}", '{{"{key}": "{word}"}}')
    failures: list[tuple[str, str, str]] = []
    total = 0
    for template, key, word in itertools.product(templates, SECRET_KEYS, ORDINARY_WORDS):
        if "[" in key and template.startswith("{{"):
            continue  # a subscript is not a JSON key
        total += 1
        line = template.format(key=key, word=word)
        out = REDACTOR.redact(line)
        if out == line or REDACTED not in out or out.endswith(word):
            failures.append(("secret key", line, out))
    _report(failures, total)


def test_a_secret_after_ordinary_words_is_redacted_for_every_key() -> None:
    # An ordinary first word must not let the rest of a value through.
    failures: list[tuple[str, str, str]] = []
    total = 0
    for key, word, joiner in itertools.product(
        KEYS, sorted(ORDINARY_WORDS)[::7], (" ", ", ", "\t", ".", "/", ":", "=")
    ):
        # Excluded: after a subscripted key the pair is part of a structure, where a comma
        # separates it from the next element and so ends its value.
        if "[" in key and joiner == ", ":
            continue
        total += 1
        line = f"{key}: {word}{joiner}{MIXED}"
        out = REDACTOR.redact(line)
        if survives(MIXED, out):
            failures.append(("after an ordinary word", line, out))
    _report(failures, total)


# --- touching tokens -------------------------------------------------------------------------

JOINERS = ("", *string.punctuation, " ")


def _token_secret(token: str) -> str:
    """The part of a token that is the secret: all of it but a prefix anyone may know."""
    return token[6:] if len(token) > 24 else token


def test_every_pair_of_token_shapes_with_every_joiner() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for first, second, joiner in itertools.product(SHAPED_TOKENS, SHAPED_TOKENS, JOINERS):
        total += 1
        line = f"{first}{joiner}{second}"
        out = REDACTOR.redact(line)
        if survives(_token_secret(first), out) or survives(_token_secret(second), out):
            failures.append((f"tokens joined by {joiner!r}", line, out))
        elif REDACTOR.redact(out) != out:
            failures.append((f"tokens joined by {joiner!r}, second pass", line, out))
    _report(failures, total)


def test_every_token_shape_next_to_a_marker_and_inside_text() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    arrangements = ("{marker}{token}", "{token}{marker}", "{marker}{token}{marker}", "x {token}.")
    for token, arrangement in itertools.product(SHAPED_TOKENS, arrangements):
        total += 1
        line = arrangement.format(marker=REDACTED, token=token)
        out = REDACTOR.redact(line)
        if survives(_token_secret(token), out) or REDACTOR.redact(out) != out:
            failures.append(("token and marker", line, out))
    _report(failures, total)


# --- Panoptes's own tokens ----------------------------------------------------------------

# Where each of Panoptes's tokens must go. The shape is exact, a prefix and 43 characters of the
# base64url alphabet, so a token counts wherever it starts, as `AIza` does: after a scheme word,
# touching another credential, and glued to the end of a word or a time.
PANOPTES_PLACES: dict[str, Callable[[str], str]] = {
    "alone": lambda t: t,
    "in a sentence": lambda t: f"retrying with {t} now",
    "quoted": lambda t: f'{{"token": "{t}"}}',
    "after a newline": lambda t: f"token follows\n{t}",
    "after a tab": lambda t: f"token\t{t}",
    "after Bearer": lambda t: f"Authorization: Bearer {t}",
    "after Bearer and a colon": lambda t: f"Bearer:{t}",
    "after Bearer, quoted": lambda t: f'auth="Bearer {t}"',
    "after an encoded Bearer": lambda t: f"?auth=Bearer%20{t}",
    "after an encoded space": lambda t: f"x%20{t}",
    "glued to a time": lambda t: f"12:00:01{t}",
    "glued to a letter": lambda t: f"x{t}",
    "glued to digits": lambda t: f"build 1{t} done",
    "inside a word": lambda t: f"snapshot v2{t}.tar",
    "after a word that holds a prefix": lambda t: f"mypna_token_{t}",
    "before another of its own": lambda t: f"{t},{PANOPTES_TOKENS[1]}",
    "glued to another of its own": lambda t: f"{t}{PANOPTES_TOKENS[3]}",
    "after a GitHub token": lambda t: f"{GITHUB_PAT_CLASSIC}{t}",
    "before a GitHub token": lambda t: f"{t} {GITHUB_PAT_CLASSIC}",
    "after a JWT": lambda t: f"{JWT}.{t}",
}


def test_panoptes_tokens_go_wherever_they_start() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for token, (place, build) in itertools.product(PANOPTES_TOKENS, PANOPTES_PLACES.items()):
        total += 1
        line = build(token)
        out = REDACTOR.redact(line)
        if survives(token[4:], out) or REDACTOR.redact(out) != out:
            failures.append((place, line, out))
    _report(failures, total)


def test_a_panoptes_token_in_a_longer_run_takes_the_whole_run() -> None:
    # The run goes with the token, so that a longer one is never left half-shown.
    for token in PANOPTES_TOKENS:
        assert REDACTOR.redact(f"seen {token}Zq9Xw-Lm done") == f"seen {REDACTED} done"


# --- scheme words ----------------------------------------------------------------------------

SCHEMES = ("Bearer", "bearer", "BEARER", "Basic", "basic", "BASIC")
# What may stand between a scheme word and its credential.
LEADS = (" ", "  ", "\t", "\u00a0", ": ", ":", ' "', " '", " token ", " auth: ")


def _followed_by(mark: str) -> Callable[[str], str]:
    return lambda secret: f"{secret}{mark}tail"


# The forms a credential, or a pair in its place, can take after a scheme word.
SCHEME_FORMS: dict[str, Callable[[str], str]] = {
    "bare": lambda s: s,
    **{f"then {mark!r}": _followed_by(mark) for mark in string.punctuation},
    "an encoded part before": lambda s: f"abc%2F{s}",
    "a name and =": lambda s: f"x={s}",
    "a word and =": lambda s: f"user={s}",
    "a key and =": lambda s: f"expires_in={s}",
    "a sensitive key and :": lambda s: f"api_key: {s}",
    "a sensitive key and quotes": lambda s: f'access_token="{s}"',
    "a sensitive key and spaces": lambda s: f"session_id = {s}",
    "a key and an object": lambda s: f'client_secret: {{"value": "{s}"}}',
}


def test_every_scheme_word_with_every_follower() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    secrets = (LETTERS, MIXED, LONG, PADDED)
    for scheme, lead, form, secret in itertools.product(SCHEMES, LEADS, SCHEME_FORMS, secrets):
        # Excluded: a quote before a credential that holds quotes of its own closes at the
        # first of them, which makes a different text from the one this row means to write.
        if lead[-1] in "\"'" and '"' in SCHEME_FORMS[form](""):
            continue
        total += 1
        line = f"retry {scheme}{lead}{SCHEME_FORMS[form](secret)}"
        out = REDACTOR.redact(line)
        if survives(secret, out) or scheme not in out:
            failures.append((f"scheme: {form}", line, out))
    _report(failures, total)


def test_a_separator_after_a_scheme_word_is_never_part_of_a_credential() -> None:
    # The scheme word is then the key of a pair: the separator stays and the value goes.
    for scheme, separator in itertools.product(SCHEMES, (" = ", " == ", "=", " : ", " => ", ":=")):
        for line in (f"auth.{scheme}{separator}{MIXED}", f"retry {scheme}{separator}{MIXED}"):
            assert REDACTOR.redact(line) == line.replace(MIXED, REDACTED), line


# --- tool flags ------------------------------------------------------------------------------

# Each tool with the flags that carry its password: (flag, value written after the flag).
TOOL_FLAGS: dict[str, tuple[tuple[str, str], ...]] = {
    CURL: (
        ("-u", "bob:{s}"),
        ("--user", "bob:{s}"),
        ("-U", "bob:{s}"),
        ("--proxy-user", "bob:{s}"),
    ),
    "redis-cli": (("-a", "{s}"),),
    "sshpass": (("-p", "{s}"),),
    "mysql": (("-p", "{s}"),),
    "mysqldump": (("-p", "{s}"),),
    "mysqladmin": (("-p", "{s}"),),
    "mariadb": (("-p", "{s}"),),
    "mariadb-dump": (("-p", "{s}"),),
    "mosquitto_pub": (("-P", "{s}"),),
    "mosquitto_sub": (("-P", "{s}"),),
    "mongosh": (("-p", "{s}"),),
    "docker login": (("-p", "{s}"),),
    "sqlcmd": (("-P", "{s}"),),
}
PATHS = (
    "{tool}",
    "/usr/bin/{tool}",
    "./{tool}",
    '"/usr/local/bin/{tool}"',
    "C:\\tools\\{tool}.exe",
)
QUOTINGS = ("{value}", "'{value}'", '"{value}"')
# What stands around a command. A shell operator ends a command with or without blanks.
COMMANDS = (
    "exec: {command}",
    "redis-cli -a x && {command} && echo done",
    "nginx -p /etc/nginx; {command} | tee out",
    "$ sudo {command}",
    "redis-cli -a x&&{command}",
    "mysql -pq;{command}",
    "echo start|{command}",
    "true||{command}",
    "sleep 1&{command}",
)


def _flag_forms(flag: str, value: str) -> Iterator[str]:
    yield f"{flag} {value}"
    if flag.startswith("--"):
        yield f"{flag}={value}"
    else:
        yield f"{flag}{value}"


def _tool_cases() -> Iterator[tuple[str, str]]:
    for tool, flags in TOOL_FLAGS.items():
        for (flag, shape), path, quoting, command in itertools.product(
            flags, PATHS, QUOTINGS, COMMANDS
        ):
            # Excluded: `docker login` is recognised by its two words, which a quoted path or
            # an `.exe` suffix on the first of them separates.
            if " " in tool and path not in ("{tool}", "/usr/bin/{tool}", "./{tool}"):
                continue
            value = quoting.format(value=shape.format(s=MIXED))
            for written in _flag_forms(flag, value):
                invocation = f"{path.format(tool=tool)} -h db {written} extra"
                yield f"tool: {tool} {flag}", command.format(command=invocation)
        # A logged argument list, one quoted argument at a time.
        flag, shape = flags[0]
        if " " not in tool:
            arguments = [tool, flag, shape.format(s=MIXED), "extra"]
            for quote in ("'", '"'):
                listed = ", ".join(f"{quote}{argument}{quote}" for argument in arguments)
                yield f"tool: {tool} in a list", f"Command '[{listed}]' returned 1"


# What a first value of a tool's password flag may end in that makes a rule read on past it: a
# scheme word, glued or not, a flag, or a key with its separator, glued on or after a blank.
GLUED_ENDINGS = (
    "basic",
    "Basic",
    "xbasic",
    "xBearer",
    "b,Bearer",
    "b,--password",
    "b,--api-key",
    "b,password:",
    "b,token:",
    "b,password =",
    "b,token =",
    'b,"password" =',
    "b,bearer =",
    "pw1",
)
# What may stand between that value and the second password flag of the same tool.
BETWEEN_FLAGS = ("", " ok", " -h h", " db", " ok ok")


def _second_flag_cases() -> Iterator[tuple[str, str]]:
    for tool, flags in TOOL_FLAGS.items():
        for (flag, shape), (second, second_shape), ending, between in itertools.product(
            flags, flags, GLUED_ENDINGS, BETWEEN_FLAGS
        ):
            first = shape.format(s=ending)
            value = second_shape.format(s=MIXED)
            line = f"{tool} {flag} {first}{between} {second} {value} extra"
            yield f"second flag: {tool} {second} after {ending!r}", line


def test_a_second_password_flag_of_the_same_tool_is_still_read() -> None:
    # A value that a rule reads on past must not take the tool's next password flag for the
    # word it names: the flag's own value is the secret.
    failures: list[tuple[str, str, str]] = []
    total = 0
    for kind, line in _second_flag_cases():
        total += 1
        out = REDACTOR.redact(line)
        if survives(MIXED, out) or "extra" not in out:
            failures.append((kind, line, out))
    _report(failures, total)


# A sensitive flag reached by another rule (glued into a value, after a scheme word, after SMTP
# `AUTH`): its value goes as the flag rule takes it, even an ordinary word or one that also
# begins a reading somewhere else.
FLAG_LEADS = (
    "AUTH PLAIN x,{flag}",
    "{curl} -u a:b,{flag}",
    "mysql -px,{flag}",
    "Bearer {flag}",
    "Basic: {flag}",
    "Bearer x {flag}",
    "AUTH PLAIN {flag}",
    "x,password = {flag}",
)
SENSITIVE_FLAGS = ("--password", "--api-key", "--client-secret", "--token")
# Not a scheme word: after a flag one announces a credential afresh, which its rule reads.
FLAG_VALUES = (MIXED, WORD, "auth", "identified", "api_key")


def _flag_value_cases() -> Iterator[tuple[str, str, str]]:
    for lead, flag, value, after in itertools.product(
        FLAG_LEADS, SENSITIVE_FLAGS, FLAG_VALUES, ("", " user=bob", " AUTH PLAIN")
    ):
        line = lead.format(flag=flag, curl=CURL) + f" {value}{after}"
        yield f"flag value: {lead.format(flag=flag, curl=CURL)}", line, value


def test_the_value_of_a_sensitive_flag_another_rule_reached_is_redacted() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for kind, line, value in _flag_value_cases():
        total += 1
        out = REDACTOR.redact(line)
        lead = line[: line.rindex(value)]
        if value in out[len(REDACTOR.redact(lead.rstrip())) :] or REDACTED not in out:
            failures.append((kind, line, out))
    _report(failures, total)


# A scheme word, in any spelling, then a sensitive flag whose value holds a sensitive word, then
# a word that is not ordinary: the value is the flag's, whatever it looks like.
SCHEME_SPELLINGS = (
    "Bearer",
    "BEARER",
    "bEaReR",
    "basic",
    "Bearer:",
    "basic=",
    "Bearer=>",
    "bearer:=",
)
VALUE_FLAGS = (
    "--password",
    "--passwd",
    "--secret",
    "--client-secret",
    "--db-password",
    "--token",
    "--access-token",
    "--auth-token",
    "--apikey",
    "--api_key",
    "--auth",
    "--passphrase",
)
NAMED_VALUES = ("Password1!", "MySecret99", "tokenX7k2", "X-Auth-Token9", "api_key Zq9xLm2w")
FOLLOWING = ("", " -u bob", " --region eu", " https://api.example.org", " done")


def _scheme_flag_cases() -> Iterator[tuple[str, str, str]]:
    for scheme, flag, value, following in itertools.product(
        SCHEME_SPELLINGS, VALUE_FLAGS, NAMED_VALUES, FOLLOWING
    ):
        secret = value.split()[-1]
        yield f"scheme flag: {scheme} {flag}", f"{scheme} {flag} {value}{following}", secret


def test_a_sensitive_flag_after_a_scheme_word_loses_its_value() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for kind, line, secret in _scheme_flag_cases():
        total += 1
        out = REDACTOR.redact(line)
        if secret in out:
            failures.append((kind, line, out))
    _report(failures, total)


def test_every_tool_with_every_way_of_writing_its_flag() -> None:
    failures: list[tuple[str, str, str]] = []
    total = 0
    for kind, line in _tool_cases():
        total += 1
        out = REDACTOR.redact(line)
        if survives(MIXED, out) or "extra" not in out:
            failures.append((kind, line, out))
    _report(failures, total)


def test_curl_keeps_the_user_and_takes_combined_flags() -> None:
    assert REDACTOR.redact(f"{CURL} -su bob:{MIXED} x") == f"{CURL} -su bob:{REDACTED} x"
    assert REDACTOR.redact(f"{CURL} -sSLu bob:{MIXED} x") == f"{CURL} -sSLu bob:{REDACTED} x"
    # With no password after the colon, the user may itself be a key.
    assert REDACTOR.redact(f"{CURL} -u {MIXED}: x") == f"{CURL} -u {REDACTED} x"


def test_the_matrix_is_as_big_as_it_claims() -> None:
    pairs = sum(1 for _ in _pair_cases(KEYS, SEPARATORS, FORMS, SECRETS))
    tokens = len(SHAPED_TOKENS) ** 2 * len(JOINERS)
    schemes = len(SCHEMES) * len(LEADS) * len(SCHEME_FORMS) * 4
    tools = sum(1 for _ in _tool_cases())
    second_flags = sum(1 for _ in _second_flag_cases())
    after_pairs = sum(1 for _ in _pair_after_pair_cases())
    after_credentials = sum(1 for _ in _pair_after_credential_cases())
    assert pairs > 40_000 and tokens > 15_000 and schemes > 9_000 and tools > 900
    assert after_pairs > 200_000 and after_credentials > 4_000 and second_flags > 1_500
    assert sum(1 for _ in _block_cases()) > 50_000 and len(MULTI_LINE_CASES) >= 13
