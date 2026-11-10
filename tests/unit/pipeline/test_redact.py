import random
import time

import pytest

from corpus.secrets import BASIC, BLOB, CASES, JWT, KEEP, KEY_BODY, OPAQUE, OPAQUE_2, PASSWORD
from panoptes.pipeline.redact import REDACTED, Redactor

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
            f'"auth": {{"user": "a", "token": "{REDACTED}"}}',
        ),
        (f'"tokens": ["{OPAQUE}", "{OPAQUE_2}"]', f'"tokens": [{REDACTED}]'),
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
        (f'{{"cookie": "a={OPAQUE}; b=1"}}', f'{{"cookie": "{REDACTED}"}}'),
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
        "set cookie: quota exceeded",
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
        # The exception is for the weaker words only.
        ("bad password: hunter", f"bad password: {REDACTED}"),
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
# Armour lines are built, not written out, so that a secret scanner reading this file does not
# take the strings below for a key.
DASHES = "-" * 5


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


def test_the_same_input_always_gives_the_same_output() -> None:
    first, second = Redactor(), Redactor()
    assert [first.redact(line) for line, _ in CASES] == [second.redact(line) for line, _ in CASES]


def test_the_marker_is_never_mangled() -> None:
    for text in [REDACTED, f"[{REDACTED}]", f'"{REDACTED}"', f"{REDACTED}{REDACTED}"]:
        assert Redactor().redact(text) == text
    assert Redactor().redact(f"token: {REDACTED}") == f"token: {REDACTED}"
