import random
import time

import pytest

from corpus.secrets import (
    ADJACENT_TOKEN_CASES,
    AWS_KEY_ID,
    AWS_SECRET,
    BASIC,
    BLOB,
    CASES,
    CONTAINER_CASES,
    COOKIE_CASES,
    CURL,
    JWT,
    KEEP,
    KEY_BODY,
    KEY_LOOKING_CASES,
    LONG_TOKEN,
    MORE_CASES,
    MORE_KEEP,
    OPAQUE,
    OPAQUE_2,
    ORDINARY_DIAGNOSTICS,
    PASSWORD,
    SCHEME_CASES,
    SHAPED_TOKENS,
    SHORT,
    SHORT_2,
    SHORT_3,
    SHORT_VALUE_CASES,
    SLACK_HOOK_PATH,
    SMTP_PLAIN,
    TOOL_PATH_CASES,
    TOOL_PATH_KEEP,
    URL_CASES,
    URL_PASSWORDS,
)
from panoptes.pipeline.redact import REDACTED, Redactor

# Armour lines are built, not written out, so that a secret scanner reading this file does not
# take the strings below for a key.
DASHES = "-" * 5


# --- the corpus ------------------------------------------------------------------------------


def test_the_corpus_is_big_and_every_secret_is_in_its_line() -> None:
    assert len(CASES) >= 40
    assert len({line for line, _ in CASES}) == len(CASES), "a duplicate line adds nothing"
    for line, secrets in CASES:
        assert secrets, line
        assert all(secret in line for secret in secrets), line
    assert len(KEEP) == len(set(KEEP))


@pytest.mark.parametrize(("line", "secrets"), CASES)
def test_no_secret_survives(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize("line", KEEP)
def test_ordinary_words_are_left_alone(line: str) -> None:
    assert Redactor().redact(line) == line


@pytest.mark.parametrize(("line", "_"), CASES)
def test_redaction_is_idempotent(line: str, _: list[str]) -> None:
    once = Redactor().redact(line)
    assert Redactor().redact(once) == once


# --- what is kept around a secret ------------------------------------------------------------


def test_keeps_enough_to_diagnose() -> None:
    out = Redactor().redact(
        'mqtt connect failed for mqtt://panoptes:hunter2secret@broker:1883 (password="hunter2secret")'  # noqa: E501
    )
    assert out == f'mqtt connect failed for mqtt://{REDACTED}@broker:1883 (password="{REDACTED}")'


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"PASSWORD = {PASSWORD}", f"PASSWORD = {REDACTED}"),
        (f"password:{PASSWORD} next", f"password:{REDACTED} next"),
        (f"'api-key': '{OPAQUE}'", f"'api-key': '{REDACTED}'"),
        (f'"secret" : "{OPAQUE}",', f'"secret" : "{REDACTED}",'),
        (f"?access_token={OPAQUE}&state=1", f"?access_token={REDACTED}&state=1"),
        (f"(token={OPAQUE})", f"(token={REDACTED})"),
        (f"{{token={OPAQUE}}}", f"{{token={REDACTED}}}"),
        (f"token={OPAQUE};", f"token={REDACTED};"),
        (f"token={OPAQUE},x=1", f"token={REDACTED},x=1"),
        (f"--password {PASSWORD} --port 1", f"--password {REDACTED} --port 1"),
        (f"--password={PASSWORD} --port 1", f"--password={REDACTED} --port 1"),
        (f"MYSQL_ROOT_PASSWORD={PASSWORD}\nnext", f"MYSQL_ROOT_PASSWORD={REDACTED}\nnext"),
        ('password="a \\"b\\" c" user=x', f'password="{REDACTED}" user=x'),
        ("password='it''s' x", f"password='{REDACTED}''s' x"),
        (f'password="{PASSWORD}', f'password="{REDACTED}'),
        (
            f'"auth": {{"user": "a", "token": "{OPAQUE}"}}',
            f'"auth": {{"user": "{REDACTED}", "token": "{REDACTED}"}}',
        ),
        (f'"tokens": ["{OPAQUE}", "{OPAQUE_2}"]', f'"tokens": ["{REDACTED}", "{REDACTED}"]'),
        ("Server=db;Password=a b;Database=x", f"Server=db;Password={REDACTED};Database=x"),
        (f"password\u00a0=\u00a0{PASSWORD}", f"password\u00a0=\u00a0{REDACTED}"),
        (f"{{\\'password\\': \\'{PASSWORD}\\'}}", f"{{\\'password\\': \\'{REDACTED}\\'}}"),
        (f"`password` = `{PASSWORD}`", f"`password` = `{REDACTED}`"),
    ],
)
def test_the_syntax_around_a_value_is_kept(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"Authorization: Bearer {OPAQUE}", f"Authorization: Bearer {REDACTED}"),
        (f"authorization: basic {OPAQUE}  ", f"authorization: basic {REDACTED}  "),
        (f"Authorization: {OPAQUE} and more", f"Authorization: {REDACTED}"),
        ('Authorization: Digest username="a", response="b"', f"Authorization: Digest {REDACTED}"),
        (
            f"curl -H 'Authorization: Bearer {OPAQUE}' -H 'Accept: */*'",
            f"curl -H 'Authorization: Bearer {REDACTED}' -H 'Accept: */*'",
        ),
        (f"Authorization=Bearer {OPAQUE} next=1", f"Authorization=Bearer {REDACTED} next=1"),
        (f"used Bearer {OPAQUE}.", f"used Bearer {REDACTED}"),
    ],
)
def test_an_authorization_header_keeps_its_scheme(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            f"Cookie: sid={OPAQUE}; theme=dark",
            f"Cookie: sid={REDACTED}; theme={REDACTED}",
        ),
        (
            f"Set-Cookie: sid={OPAQUE}; Path=/; Expires=Wed, 11 Nov 2026 03:04:05 GMT; HttpOnly",
            f"Set-Cookie: sid={REDACTED}; Path=/; Expires=Wed, 11 Nov 2026 03:04:05 GMT; HttpOnly",
        ),
        (f"Cookie: {OPAQUE}", f"Cookie: {REDACTED}"),
        (f"Cookie: odd name={OPAQUE}", f"Cookie: {REDACTED}"),
        (f'{{"cookie": "a={OPAQUE}; b=1"}}', f'{{"cookie": "a={REDACTED}; b={REDACTED}"}}'),
    ],
)
def test_cookies_lose_their_values_and_keep_their_names(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"redis://:{PASSWORD}@cache:6379", f"redis://{REDACTED}@cache:6379"),
        (f"https://{OPAQUE}@git.example.invalid/r", f"https://{REDACTED}@git.example.invalid/r"),
        (f"postgres://u:p@ss{PASSWORD}@db/app", f"postgres://{REDACTED}@db/app"),
        (
            "https://host.example.invalid/path?email=a@b.example",
            "https://host.example.invalid/path?email=a@b.example",
        ),
    ],
)
def test_a_url_keeps_its_scheme_and_host(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


def test_a_private_key_block_keeps_its_armour_lines() -> None:
    begin, end = f"{DASHES}BEGIN EC PRIVATE KEY{DASHES}", f"{DASHES}END EC PRIVATE KEY{DASHES}"
    block = "\n".join([begin, *KEY_BODY, end])
    assert Redactor().redact(f"key {block} loaded") == f"key {begin}{REDACTED}{end} loaded"
    # A block that the line limit cut before its end is redacted to the end of the text.
    cut = "\n".join([begin, *KEY_BODY[:2]])
    assert Redactor().redact(cut) == f"{begin}{REDACTED}"
    # A public key or a certificate is not a secret.
    public = f"{DASHES}BEGIN PUBLIC KEY{DASHES}\nMFkwEwYHKoZIzj0CAQ\n{DASHES}END PUBLIC KEY{DASHES}"
    assert Redactor().redact(public) == public


def test_a_declined_scheme_word_does_not_hide_the_credential_after_it() -> None:
    assert Redactor().redact(f"Basic Basic {BASIC}") == f"Basic Basic {REDACTED}"
    assert Redactor().redact(f"bearer Bearer {OPAQUE}") == f"bearer Bearer {REDACTED}"


def test_a_token_is_replaced_whole() -> None:
    assert Redactor().redact(f"token {JWT} ok") == f"token {REDACTED} ok"
    assert Redactor().redact(f"key={BLOB}") == f"key={REDACTED}"


@pytest.mark.parametrize(
    "line",
    [
        "invalid token: connection reset",
        "refresh Token: expired",
        "lost session: closed by peer",
    ],
)
def test_a_sensitive_word_in_a_sentence_keeps_an_ordinary_word_after_it(line: str) -> None:
    assert Redactor().redact(line) == line


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # Not mid-sentence: at the start of the line or indented, it is a key.
        ("token: hunter", f"token: {REDACTED}"),
        ("  token: hunter", f"  token: {REDACTED}"),
        # Mid-sentence, but the word after it looks like a secret.
        ("bad token: abc123", f"bad token: {REDACTED}"),
        ("bad session: a=b", f"bad session: {REDACTED}"),
        (f"bad token: {'x' * 16}", f"bad token: {REDACTED}"),
        ("bad password: hunter", f"bad password: {REDACTED}"),
        # A cookie header always loses its value.
        ("set cookie: quota exceeded", f"set cookie: {REDACTED}"),
    ],
)
def test_a_sensitive_word_as_a_key_still_loses_its_value(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    "key",
    [
        "PassWord=",
        "dbPassword=",
        "DB_PASS=",
        "x-auth-token: ",
        "authToken=",
        "basicAuth=",
        "PHPSESSID=",
        "JSESSIONID=",
        "_csrf=",
        "X-Amz-Signature=",
        "sig=",
        "encryption_key=",
        "APP_KEY=",
        "api.key=",
        "apikey=",
        "ACCESS_KEY=",
        "privkey=",
        "creds=",
        "pw=",
        "auth=",
        "authorization_code=",
        "session_id=",
        "Set-Cookie2: ",
        "PGPASS=",
        "DBPASS=",
        "smtppass: ",
    ],
)
def test_key_names_in_any_style_are_recognised(key: str) -> None:
    assert Redactor().redact(key + OPAQUE) == key + REDACTED


@pytest.mark.parametrize(
    "line",
    [
        "password_length=12",
        "token_ttl=3600",
        "max_session=4",
        "session_timeout=30",
        "password_policy=strict",
        "token_type=bearer",
        "secret_file=/run/secrets/x",
        "author: alice",
        "authority: ca",
        "authenticated=true",
        "unauthorized=true",
        "routing_key=a",
        "key=short",
        "oauth_provider=github",
        "keyboard=us",
        "bypass=true",
        "overpass=north",
        "compass: north",
        "key=not.a.blob.but.long.enough",
    ],
)
def test_keys_that_only_look_sensitive_are_kept(line: str) -> None:
    assert Redactor().redact(line) == line


# --- extra patterns --------------------------------------------------------------------------


def test_extra_pattern() -> None:
    assert Redactor([r"cust-\d{6}"]).redact("id cust-123456 ok") == f"id {REDACTED} ok"


def test_invalid_extra_pattern_is_named() -> None:
    with pytest.raises(ValueError, match=r"\(unclosed"):
        Redactor(["(unclosed"])


@pytest.mark.parametrize("pattern", ["a{99999999999999}", "(" * 5000 + ")" * 5000, "(?L)a"])
def test_a_pattern_that_cannot_compile_for_any_reason_is_a_value_error(pattern: str) -> None:
    with pytest.raises(ValueError, match="redaction pattern"):
        Redactor([pattern])


def test_a_bytes_pattern_is_refused() -> None:
    with pytest.raises(ValueError, match="redaction pattern"):
        Redactor([b"x"])  # type: ignore[list-item]


def test_one_string_is_not_taken_for_a_list_of_one_character_patterns() -> None:
    with pytest.raises(TypeError):
        Redactor("abc")


def test_extra_patterns_apply_after_the_built_in_ones_and_never_touch_the_marker() -> None:
    redactor = Redactor([r"dacted", r"x*", r"\w+"])
    out = redactor.redact(f"password={PASSWORD} host")
    assert out == f"{REDACTED}={REDACTED} {REDACTED}"
    assert redactor.redact(out) == out


def test_an_empty_match_inserts_nothing() -> None:
    assert Redactor([r"q*"]).redact("abc") == "abc"


def test_a_failure_while_redacting_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    class Exploding:
        def sub(self, repl: object, text: str) -> str:
            raise MemoryError

    redactor = Redactor()
    monkeypatch.setattr(redactor, "_extra", (Exploding(),))
    assert redactor.redact(f"password={PASSWORD}") == REDACTED


# --- untrusted input -------------------------------------------------------------------------

SIZE = 200_000


def _repeat(unit: str) -> str:
    return (unit * (SIZE // len(unit) + 1))[:SIZE]


PATHOLOGICAL = {
    "pairs": _repeat("a="),
    "equals": "=" * SIZE,
    "colons": ":" * SIZE,
    "double quotes": '"' * SIZE,
    "single quotes": "'" * SIZE,
    "escaped quotes": '\\"' * (SIZE // 2),
    "backslashes": "\\" * SIZE,
    "key then open quote": _repeat('password="'),
    "key then escaped quote": _repeat('password=\\"'),
    "keys and spaces": _repeat("password = "),
    "keys and colons": _repeat("token: "),
    "keys and brackets": _repeat("token=["),
    "keys and braces": _repeat("token={"),
    "semicolon keys": _repeat(";password="),
    "a long key": "a" * SIZE + "_password=x",
    "a long value": "password=" + "x" * SIZE,
    "a long quoted value": 'password="' + "x" * SIZE,
    "a long run of key characters": "a" * SIZE,
    "words then a colon": _repeat("token ") + ":",
    "spaces then a key": " " * SIZE + "token: x",
    "no-break spaces then a key": "\u00a0" * SIZE + "token: x",
    "key then backtick": _repeat("password=`"),
    "key then escaped single quote": _repeat("password=\\'"),
    "jwt starts": _repeat("eyJ"),
    "jwt segments": _repeat("eyJa."),
    "jwt with long segments": "eyJ" + "a" * SIZE + "." + "b" * SIZE,
    "private key headers": _repeat(f"{DASHES}BEGIN RSA PRIVATE KEY{DASHES}"),
    "begin markers": _repeat(f"{DASHES}BEGIN"),
    "dashes": "-" * SIZE,
    "scheme separators": _repeat("://"),
    "schemes": _repeat("a://"),
    "schemes and colons": _repeat(":a://x:"),
    "at signs": "@" * SIZE,
    "a url with a long authority": "a://" + "x" * SIZE,
    "a url with many at signs": "a://" + "@" * SIZE,
    "bearers": _repeat("Bearer "),
    "bearer and a long token": "Bearer " + "a" * SIZE,
    "basics": _repeat("Basic "),
    "authorization headers": _repeat("Authorization: "),
    "cookie headers": _repeat("Cookie: a=b; "),
    "cookie segments": "Cookie: " + ";" * SIZE,
    "flags": _repeat("--password "),
    "flag names": "--" + "a" * SIZE,
    "aws prefixes": _repeat("AKIA"),
    "github prefixes": _repeat("ghp_"),
    "slack prefixes": _repeat("xoxb-"),
    "sk prefixes": _repeat("sk-"),
    "markers": _repeat(REDACTED),
    "markers as values": _repeat(f"token={REDACTED}"),
    "brackets": "[" * SIZE,
    "newlines": "\n" * SIZE,
    "camel case": _repeat("aB"),
    "upper case": "A" * SIZE + "=x",
    # Hostile to the rules added after review.
    "ordinary words after keys": _repeat("x token: expired "),
    "keys inside braces": "{" * (SIZE // 2) + _repeat("Token:x "),
    "a sensitive container that never closes": "token: " + "{" * SIZE,
    "a sensitive list of many values": "token: [" + _repeat('"a", '),
    "nested sensitive containers": _repeat('{"secret": ['),
    "cookie keys": _repeat("cookie="),
    "cookie keys with segments": "x_cookie: " + _repeat("a=b;c "),
    "urls with colons and slashes": _repeat("a://u:p/"),
    "a url in quotes with spaces": '"a://' + " " * SIZE,
    "a url with many at signs and slashes": "a://u:" + _repeat("/@"),
    "bare userinfo": _repeat("u:p@"),
    "bare userinfo users": "a" * SIZE + ":p@h",
    "tool names": _repeat("curl -u "),
    "tool flags": "mysql" + _repeat(" -p"),
    "attached tool flags": "mysql -p" + "x" * SIZE,
    "xml elements": _repeat("<password>"),
    "xml elements with text": "<password>" + "x" * SIZE,
    "input tags": _repeat("<input "),
    "input tag attributes": "<input " + _repeat('name="token" '),
    "words then tokens": _repeat("token " + "a" * 20 + " "),
    "a word then a long token": "token " + "a" * SIZE,
    "dotted words": _repeat("eyJ."),
    "dotted short words": _repeat("a."),
    "dotted sensitive words": _repeat("token."),
    "slashed words": _repeat("token/"),
    "deep paths": _repeat("/a"),
    "a deep path then a tool": "/a" * (SIZE // 4) + "/mysql -px",
    "paths ending in a tool": _repeat("/usr/bin/mysql -p"),
    "paths ending near a tool": _repeat("/usr/bin/mysqlx/"),
    "bearer pairs": _repeat("Bearer a=a"),
    "bearer equals": "Bearer " + "=" * SIZE,
    "bearer then a long name": "Bearer " + "a" * SIZE + "=x",
    "keys in a sensitive object": "secret: {" + _repeat('"a": b, '),
    "smtp auth": _repeat("AUTH PLAIN "),
    "telegram digits": _repeat("1234567890:"),
    "webhook prefixes": _repeat("hooks.slack.com/services/"),
    "lower-case basic": _repeat("basic "),
    "yaml blocks": _repeat("password: |\n"),
    "a yaml block with many lines": "password: |\n" + _repeat("  x\n"),
    "adjacent aws ids": _repeat("AKIA" + "A" * 16),
    "aws ids and secrets": _repeat("AKIA" + "A" * 16 + ":"),
}


@pytest.mark.parametrize("name", PATHOLOGICAL)
def test_pathological_input_is_fast(name: str) -> None:
    text = PATHOLOGICAL[name]
    redactor = Redactor()
    started = time.perf_counter()
    out = redactor.redact(text)
    assert time.perf_counter() - started < 1.0
    assert isinstance(out, str)


PIECES = [
    "=",
    ":",
    "=>",
    ":=",
    "==",
    "::",
    '"',
    "'",
    '\\"',
    "\\'",
    "`",
    "\u00a0",
    "\\",
    ";",
    "&",
    ",",
    ")",
    "}",
    "{",
    "[",
    "]",
    " ",
    "  ",
    "\t",
    "\n",
    "@",
    "://",
    ":\\/\\/",
    "eyJ",
    "eyJa.eyJb.",
    f"{DASHES}BEGIN RSA PRIVATE KEY{DASHES}",
    f"{DASHES}END RSA PRIVATE KEY{DASHES}",
    f"{DASHES}BEGIN",
    "Bearer ",
    "bearer ",
    "Basic ",
    "Authorization: ",
    "authorization=",
    "Cookie: ",
    "Set-Cookie: ",
    "Path=/",
    "password",
    "PASSWORD",
    "passwd",
    "token",
    "Token",
    "session",
    "secret",
    "api-key",
    "auth",
    "author",
    "key",
    "_count",
    "--password ",
    "--",
    "-",
    "AKIA",
    "ghp_",
    "github_pat_",
    "xoxb-",
    "sk-",
    "sk_live_",
    "mqtt://",
    "user:pw@",
    REDACTED,
    "[redacted",
    "redacted]",
    "0123456789",
    "abcdefghijklmnopqrst",
    # Added after review: the shapes in full, their new neighbours, and the new rules' words.
    *SHAPED_TOKENS,
    *(first + second for first in SHAPED_TOKENS[:6] for second in SHAPED_TOKENS[::4]),
    "curl -u ",
    "mysql -p",
    "<password>",
    "</password>",
    '<input type="password" value="',
    "AUTH PLAIN ",
    "cookie=",
    "Cookie: ",
    "token: {",
    "secret: [",
    "password: |\n  ",
    "u:p@h",
    " expired",
    " connection",
    "none",
]
ALPHABETS = [
    "abcxyz019 ",
    "ABCXYZ_-.",
    "é ü ß ñ ÿ",
    "\u0130\u0131\u017f\u212a",
    "\x00\x01\x1b\x7f\x85\xa0\u2028",
    "=:\"';&",
]


def _generated(rng: random.Random) -> str:
    parts: list[str] = []
    for _ in range(rng.randint(0, 14)):
        if rng.random() < 0.6:
            word = rng.choice(PIECES)
            # Swap some letters for look-alikes, which is where case folding goes wrong.
            word = "".join(
                rng.choice("\u0130\u0131\u017f\u212a")
                if c in "iIsSkK" and rng.random() < 0.3
                else c
                for c in word
            )
            parts.append(word)
        else:
            alphabet = rng.choice(ALPHABETS)
            parts.append("".join(rng.choice(alphabet) for _ in range(rng.randint(1, 10))))
    return "".join(parts)


def test_redact_never_raises_and_is_idempotent_for_any_text() -> None:
    rng = random.Random(20261110)  # noqa: S311 -- reproducible test data, not security
    redactor = Redactor()
    for _ in range(20_000):
        text = _generated(rng)
        once = redactor.redact(text)
        assert isinstance(once, str)
        assert redactor.redact(once) == once, repr(text)


def _pieces_only(rng: random.Random) -> str:
    """Text made only of pieces, which puts secret shapes and rule words side by side."""
    return "".join(rng.choice(PIECES) for _ in range(rng.randint(1, 10)))


def test_one_call_reaches_the_fixed_point() -> None:
    rng = random.Random(1110)  # noqa: S311 -- reproducible test data, not security
    redactor = Redactor()
    changed = [
        text
        for text in (_pieces_only(rng) for _ in range(20_000))
        if redactor.redact(redactor.redact(text)) != redactor.redact(text)
    ]
    assert changed == []


def test_the_same_input_always_gives_the_same_output() -> None:
    first, second = Redactor(), Redactor()
    assert [first.redact(line) for line, _ in CASES] == [second.redact(line) for line, _ in CASES]


def test_the_marker_is_never_mangled() -> None:
    for text in [REDACTED, f"[{REDACTED}]", f'"{REDACTED}"', f"{REDACTED}{REDACTED}"]:
        assert Redactor().redact(text) == text
    assert Redactor().redact(f"token: {REDACTED}") == f"token: {REDACTED}"


# --- fix round 1 -----------------------------------------------------------------------------
# Each test is named after the review finding it pins.


@pytest.mark.parametrize(("line", "secrets"), SHORT_VALUE_CASES)
def test_r1_a_short_value_after_a_sensitive_word_is_redacted(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"level=info token:{SHORT}", f"level=info token:{REDACTED}"),
        (f"&{{Host:db User:app Token:{SHORT}}}", f"&{{Host:db User:app Token:{REDACTED}}}"),
        (f"{{user: a, token: {SHORT}}}", f"{{user: a, token: {REDACTED}}}"),
        (f"[mqtt] auth: {SHORT_2}", f"[mqtt] auth: {REDACTED}"),
        # Kept: a blank after the separator, outside a structure, and an ordinary word.
        (
            "failed to refresh token: connection refused",
            "failed to refresh token: connection refused",
        ),
        ("2026-11-10T03:04:05Z auth: ok", "2026-11-10T03:04:05Z auth: ok"),
        ("{user: a, token: expired}", "{user: a, token: expired}"),
    ],
)
def test_r1_only_an_ordinary_word_is_kept_after_a_sensitive_word(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize("line", ORDINARY_DIAGNOSTICS)
def test_r2_a_diagnostic_without_a_secret_is_left_alone(line: str) -> None:
    assert Redactor().redact(line) == line


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("sessions=12 password=7", f"sessions=12 password={REDACTED}"),
        (f"password={SHORT} password=none", f"password={REDACTED} password=none"),
        ('{"token": null, "secret": "null"}', '{"token": null, "secret": "null"}'),
    ],
)
def test_r2_status_words_and_counts_are_values_too(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), URL_CASES)
def test_s1_a_password_with_url_punctuation_is_redacted(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"postgres://app:{URL_PASSWORDS[0]}@db:5432/x", f"postgres://{REDACTED}@db:5432/x"),
        (f"postgres://u:{URL_PASSWORDS[1]}@db/x", f"postgres://{REDACTED}@db/x"),
        (
            f"dsn 'redis://:pa ss{SHORT_3}@cache' rejected",
            f"dsn 'redis://{REDACTED}@cache' rejected",
        ),
        # Credentials, then a path with an `@` in it: the host and the path stay.
        (
            f"https://u:{SHORT}@h.example.invalid/users/bob@example.invalid",
            f"https://{REDACTED}@h.example.invalid/users/bob@example.invalid",
        ),
        # No colon before the path: a path with an `@` in it, not credentials.
        ("https://h.example.invalid/u@x", "https://h.example.invalid/u@x"),
        # A colon that is a port: not credentials either.
        ("https://h.example.invalid:8443/u@x", "https://h.example.invalid:8443/u@x"),
        # Unquoted, a space ends the URL.
        (
            "see redis://h.example.invalid and mail bob@x",
            "see redis://h.example.invalid and mail bob@x",
        ),
        # Quoted, a space without a colon before it is not inside a password.
        ('"https://a.example.invalid -d user@x"', '"https://a.example.invalid -d user@x"'),
    ],
)
def test_s1_the_userinfo_rule(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("--password -x9Fq2", f"--password {REDACTED}"),
        ("--token -abc next", f"--token {REDACTED} next"),
        ("--verbose -password hunter", f"--verbose -password {REDACTED}"),
        # A long option after a sensitive flag is the next flag, not its value.
        ("--password --verbose", "--password --verbose"),
    ],
)
def test_s2_a_sensitive_flag_redacts_a_value_that_starts_with_a_dash(
    line: str, expected: str
) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), CONTAINER_CASES)
def test_s3_every_scalar_under_a_sensitive_key_is_redacted(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            f'"credentials": {{"user": "app", "value": "{SHORT}"}}, "port": 5432',
            f'"credentials": {{"user": "{REDACTED}", "value": "{REDACTED}"}}, "port": 5432',
        ),
        (f"password: ['{SHORT}']", f"password: ['{REDACTED}']"),
        (f"token: {{{SHORT}}} next", f"token: {{{REDACTED}}} next"),
        # A container that never closes is redacted to the end of the line.
        (f"secret=[{SHORT}, {SHORT_2}\nnext=1", f"secret=[{REDACTED}, {REDACTED}\nnext=1"),
        (
            f'"auth": {{"basic": {{"u": "a", "pw": [1, "{SHORT}"]}}}} "x": 1',
            f'"auth": {{"basic": {{"u": "{REDACTED}", "pw": [{REDACTED}, "{REDACTED}"]}}}} "x": 1',
        ),
        ('"headers": {"accept": "*/*"}', '"headers": {"accept": "*/*"}'),
        ('"token": {}', '"token": {}'),
    ],
)
def test_s3_a_container_keeps_its_structure(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), COOKIE_CASES)
def test_s4_any_cookie_key_goes_through_the_cookie_rule(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"cookie=sid={SHORT}; theme=dark", f"cookie=sid={REDACTED}; theme={REDACTED}"),
        (
            f'{{"Cookie": "sid={SHORT}; theme=dark"}}',
            f'{{"Cookie": "sid={REDACTED}; theme={REDACTED}"}}',
        ),
        (f"Set-Cookie2: sid={SHORT}; Version=1", f"Set-Cookie2: sid={REDACTED}; Version=1"),
        (f"?cookie={SHORT}&x=1", f"?cookie={REDACTED}"),
    ],
)
def test_s4_cookie_names_stay_and_values_go(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), ADJACENT_TOKEN_CASES)
def test_r3_adjacent_tokens_go_in_one_call(line: str, secrets: list[str]) -> None:
    once = Redactor().redact(line)
    assert all(s not in once for s in secrets)
    assert Redactor().redact(once) == once


@pytest.mark.parametrize(
    "line",
    [
        AWS_KEY_ID + AWS_KEY_ID,
        "Basic 0/authorization=apiNonesession",
        f"{REDACTED}{AWS_KEY_ID}",
    ],
)
def test_r3_one_call_reaches_the_fixed_point(line: str) -> None:
    once = Redactor().redact(line)
    assert Redactor().redact(once) == once


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("secret=postgres://u:pw9x@db/x", f"secret={REDACTED}"),
        (f"password=x{REDACTED}", f"password={REDACTED}"),
        (f"password={REDACTED}x", f"password={REDACTED}"),
        (f"password={REDACTED} next", f"password={REDACTED} next"),
        # Whatever key, a value that an earlier stage redacted part of goes whole.
        (f"key={AWS_KEY_ID}x1x1x1x1x1", f"key={REDACTED}"),
        (f"key=x{REDACTED}", f"key={REDACTED}"),
        (f"{AWS_KEY_ID}x1x1 next", f"{REDACTED} next"),
    ],
)
def test_r4_a_value_holding_a_marker_ends_cleanly(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), MORE_CASES)
def test_r5_more_exposures_are_redacted(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize("line", MORE_KEEP)
def test_r5_near_misses_are_kept(line: str) -> None:
    assert Redactor().redact(line) == line


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"exec: {CURL} -u alice:{SHORT} https://x", f"exec: {CURL} -u alice:{REDACTED} https://x"),
        (f"exec: mysql -uroot -p{SHORT} app", f"exec: mysql -uroot -p{REDACTED} app"),
        (f"exec: redis-cli -a {SHORT} ping", f"exec: redis-cli -a {REDACTED} ping"),
        (f"<password>{SHORT}</password>", f"<password>{REDACTED}</password>"),
        (
            f'<input type="password" name="pw" value="{SHORT}">',
            f'<input type="password" name="pw" value="{REDACTED}">',
        ),
        (f"Token {LONG_TOKEN} ok", f"Token {REDACTED} ok"),
        (f"C: AUTH PLAIN {SMTP_PLAIN}", f"C: AUTH PLAIN {REDACTED}"),
        (f"creds {AWS_KEY_ID}:{AWS_SECRET} x", f"creds {REDACTED} x"),
        (
            f"POST https://hooks.slack.com/services/{SLACK_HOOK_PATH}",
            f"POST https://hooks.slack.com/services/{REDACTED}",
        ),
        (f"retrying with Bearer {SHORT}", f"retrying with Bearer {REDACTED}"),
        ("Bearer token missing from request", "Bearer token missing from request"),
    ],
)
def test_r5_what_is_kept_around_the_new_rules(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


# Lines from the review's own probes that still leaked or changed after the items above.
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("token_type=Bearer expires_in=3600", "token_type=Bearer expires_in=3600"),
        (
            "Error: auth: failed to fetch token: dial tcp 192.0.2.1:443: i/o timeout",
            "Error: auth: failed to fetch token: dial tcp 192.0.2.1:443: i/o timeout",
        ),
        (
            f"private_key: |\n  {KEY_BODY[0]}\n  {KEY_BODY[1]}\nnext: 1",
            f"private_key: |\n  {REDACTED}\n  {REDACTED}\nnext: 1",
        ),
        (f"password: >-\n    {SHORT}\n  user: app", f"password: >-\n    {REDACTED}\n  user: app"),
        ("description: |\n  plain text", "description: |\n  plain text"),
        (
            f"rsync user:{SHORT}@backup.example.invalid:/data",
            f"rsync user:{REDACTED}@backup.example.invalid:/data",
        ),
        (f"ssh app:{SHORT}@host:22", f"ssh app:{REDACTED}@host:22"),
        ("mail alice@example.invalid at 12:00", "mail alice@example.invalid at 12:00"),
    ],
)
def test_probe_follow_ups(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


# Findings from the security review of the fix round.


@pytest.mark.parametrize(("line", "secrets"), SCHEME_CASES)
def test_t1_a_credential_followed_by_any_other_character_is_redacted(
    line: str, secrets: list[str]
) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"Bearer {OPAQUE}:x", f"Bearer {REDACTED}:x"),
        (f"Bearer {OPAQUE}=x", f"Bearer {REDACTED}"),
        # The narrow exception: a lower-case name, `=`, and more, is a pair.
        ("token_type=Bearer expires_in=3600", "token_type=Bearer expires_in=3600"),
        (f"Bearer token_x={SHORT}", f"Bearer token_x={REDACTED}"),
    ],
)
def test_t1_what_follows_a_scheme_word(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), KEY_LOOKING_CASES)
def test_t2_a_value_that_looks_like_a_key_is_redacted(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"password: [{SHORT}=]", f"password: [{REDACTED}=]"),
        (f"credentials: {{{SHORT}: }}", f"credentials: {{{REDACTED}: }}"),
        (
            f'secret: {{"user": "a", {SHORT}: 1}}',
            f'secret: {{"user": "{REDACTED}", {REDACTED}: {REDACTED}}}',
        ),
        # A quoted key before a colon is still a key.
        (f"secret: {{'user': '{SHORT}'}}", f"secret: {{'user': '{REDACTED}'}}"),
    ],
)
def test_t2_only_a_quoted_key_before_a_colon_is_kept(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), TOOL_PATH_CASES)
def test_t3_a_tool_called_by_a_path_or_after_a_prefix(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize("line", TOOL_PATH_KEEP)
def test_t3_near_misses_are_kept(line: str) -> None:
    assert Redactor().redact(line) == line
