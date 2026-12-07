import random
import re
import string
import sys
import time
from collections.abc import Callable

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
    DIGIT_PASSWORD_CASES,
    HEX,
    JWT,
    KEEP,
    KEY_BODY,
    KEY_LOOKING_CASES,
    LONG_TOKEN,
    LOWER_CASE_CASES,
    LOWER_CASE_KEEP,
    MORE_CASES,
    MORE_KEEP,
    NEW_SHAPE_CASES,
    NEW_SHAPE_KEEP,
    OPAQUE,
    OPAQUE_2,
    ORDINARY_DIAGNOSTICS,
    ORDINARY_FIRST_WORD_CASES,
    ORDINARY_VALUE_CASES,
    PADDED_COOKIE_CASES,
    PADDED_ONE,
    PASSWORD,
    REALISTIC_CASES,
    SCHEME_CASES,
    SCHEME_PAIR_CASES,
    SCHEME_SEPARATOR_CASES,
    SHAPED_TOKENS,
    SHORT,
    SHORT_2,
    SHORT_3,
    SHORT_6,
    SHORT_7,
    SHORT_VALUE_CASES,
    SLACK_HOOK_PATH,
    SMTP_PLAIN,
    TELEGRAM,
    TOOL_CASES,
    TOOL_KEEP,
    TOOL_PATH_CASES,
    TOOL_PATH_KEEP,
    TOUCHING_CASES,
    URL_CASES,
    URL_PASSWORDS,
    WORD_THEN_TOKEN_CASES,
)
from panoptes.pipeline import redact
from panoptes.pipeline.normalise import TRUNCATED, clean_text
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.pipeline.redaction import text as redaction_text
from panoptes.pipeline.redaction.words import (
    IF_RANDOM,
    NOT_SENSITIVE,
    ORDINARY_WORDS,
    PROSE,
    SECRET,
    classify,
    is_field_name,
    is_null,
)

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
        # A bare value runs to the next blank: the punctuation after it may be part of it.
        (f"?access_token={OPAQUE}&state=1", f"?access_token={REDACTED}"),
        (f"(token={OPAQUE})", f"(token={REDACTED}"),
        (f"{{token={OPAQUE}}}", f"{{token={REDACTED}"),
        (f"token={OPAQUE};", f"token={REDACTED}"),
        (f"token={OPAQUE},x=1", f"token={REDACTED}"),
        (f"token={OPAQUE}, x=1", f"token={REDACTED} x=1"),
        (f"--password {PASSWORD} --port 1", f"--password {REDACTED} --port 1"),
        (f"--password={PASSWORD} --port 1", f"--password={REDACTED} --port 1"),
        (f"MYSQL_ROOT_PASSWORD={PASSWORD}\nnext", f"MYSQL_ROOT_PASSWORD={REDACTED}\nnext"),
        ('password="a \\"b\\" c" user=x', f'password="{REDACTED}" user=x'),
        # A doubled quote is SQL's escape: the string goes on, and so does the secret.
        ("password='it''s' x", f"password='{REDACTED}' x"),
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


def test_a_secret_the_hub_holds_is_redacted_whatever_its_shape() -> None:
    held = "plain-words-" + "not-a-shape"
    redactor = Redactor(literals=[held, "short"])
    assert redactor.redact(f"loaded config value={held}; reading") == (
        f"loaded config value={REDACTED}; reading"
    )
    # A secret the hub holds goes even glued to other characters.
    assert redactor.redact(f"echo {held}{held}") == f"echo {REDACTED}{REDACTED}"
    assert redactor.redact(f"echo x{held}") == f"echo x{REDACTED}"
    # A part of an address goes only as a whole token, never inside a longer word.
    part = "Xk7q" + "2Lm9Pw4Rt8Zv"
    parts = Redactor(token_literals=[part])
    assert parts.redact(f"GET /{part}?a=1") == f"GET /{REDACTED}?a=1"
    assert parts.redact(f"id x{part}y") == f"id x{part}y"
    # A short value would take ordinary words with it, so it is not held as a literal.
    assert redactor.redact("a short line") == "a short line"
    assert Redactor().redact(f"echo {held}") == f"echo {held}"


def test_a_word_encoded_once_is_read_decoded() -> None:
    redactor = Redactor()
    assert redactor.redact("q=a%3D1%26b%3D2 ok") == "q=a%3D1%26b%3D2 ok"
    out = redactor.redact("body user%3Dbob%26password%3D" + "Zq9x" + "Lm2w")
    assert "Zq9x" not in out and REDACTED in out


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
    # The shapes, the decoded words and the slashed user information added in the security pass.
    "fireworks prefixes": _repeat("fw_"),
    "together prefixes": _repeat("tgp_v1_"),
    "sendgrid prefixes": _repeat("SG."),
    "groq prefixes": _repeat("gsk_"),
    "age prefixes": _repeat("AGE-SECRET-KEY-1"),
    "encoded separators": _repeat("password%3D"),
    "encoded words": _repeat("a%3Db%26 "),
    "encoded headers": _repeat("Authorization%3A%20Bearer%20"),
    "slashed user information": _repeat("//a:b@"),
    "tool values and separators": "mysql -p " + _repeat("'a' = "),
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
    # Hostile to the rules as they are now: each rule's own start, repeated, and joined by
    # the characters its run can hold.
    "token prefixes inside a body": _repeat("ghp_" + "a" * 19),
    "touching github tokens": _repeat("ghp_" + "a" * 20),
    "touching sk keys": _repeat("sk-" + "a" * 20),
    "stripe prefixes": _repeat("sk_live_" + "a" * 15),
    "hugging face prefixes": _repeat("hf_" + "a" * 29),
    "an aws id and a long secret": "AKIA" + "A" * 16 + ":" + "a" * SIZE,
    "aws ids inside a secret": "AKIA" + "A" * 16 + ":" + _repeat("AKIA" + "A" * 15 + "/"),
    "telegram tokens": _repeat("123456789:" + "a" * 35),
    "telegram digits and colons": _repeat("12345678:"),
    "jwt dotted segments": _repeat("eyJa.b.c."),
    "jwt starts in one segment": _repeat("eyJ") + ".a.b",
    "jwt starts after letters": _repeat("xeyJa."),
    "scheme words": _repeat("Bearer token basic auth "),
    "scheme words and colons": _repeat("Bearer:"),
    "scheme words in one token": "Bearer x" + _repeat(":Bearer"),
    "scheme pairs": _repeat("Bearer a: b "),
    "scheme words and equals": _repeat("Bearer = "),
    "a scheme word and quotes": _repeat('Bearer "'),
    "a scheme name and a container": _repeat("Bearer a={"),
    "smtp auth in lower case": _repeat("auth plain "),
    "tools chained": _repeat("mysql -px && "),
    "tools in a list": _repeat("'mysql', '-px', "),
    "tool arguments in quotes": "mysql" + _repeat(" '-p x'"),
    "a tool and one long argument": "mysql -p'" + "x" * SIZE,
    "tool names in quotes": _repeat('"mysql" '),
    "docker and blanks": _repeat("docker ") + "login -p x",
    "windows paths": _repeat("\\a"),
    "sentences after a prose key": "token: " + _repeat("is not "),
    "sentences after a secret key": "password: " + _repeat("is not "),
    "sentences with commas": "token: " + _repeat("is, "),
    "prose keys in sentences": _repeat("token: is not valid "),
    "secret keys in sentences": _repeat("password: is not valid "),
    "subscripted keys": _repeat("x['password']="),
    "subscript brackets": _repeat("']="),
    "value prefixes": _repeat("password=b'"),
    "wrappers": _repeat('password=Some("'),
    "wrapper names": "password=" + "a" * SIZE + '("x")',
    "triple quotes": _repeat('password="""'),
    "a triple quote that never closes": 'password="""' + "x\n" * (SIZE // 2),
    "adjacent quoted strings": "password=" + _repeat('"a"'),
    "a quoted value and a long tail": 'password="a"' + "x" * SIZE,
    "a list over many lines": "password: [" + _repeat('\n "a",'),
    "an object of unknown keys": "secret: {" + _repeat('"zq": 1, '),
    "sensitive containers on every line": _repeat("token: [\n"),
    "a yaml list": "password:\n" + _repeat("  - x\n"),
    "a yaml mapping": "credentials:\n" + _repeat("  value: x\n"),
    "yaml keys with no value": _repeat("password:\n"),
    "yaml keys and deeper lines": _repeat("password:\n  a:\n"),
    "a long line before an empty key": "x" * SIZE + "\npassword:\n  y",
    "padded cookies": "cookie=" + _repeat("a=;"),
    "cookie equals": "cookie=" + "=" * SIZE,
    "xml attribute tags": _repeat('<add key="password" value="x"/>'),
    "xml tags without values": _repeat('<add key="password"/>'),
    "an xml element over lines": "<password>" + "x\n" * (SIZE // 2),
    "urls with ports and paths": _repeat("a://h:1/@"),
    "a quoted url with escapes": '"a://u:' + '\\"' * (SIZE // 2),
    "image references": _repeat("a:b@sha256:"),
    "null words": _repeat("password=null "),
    "markers in a row after a key": "password=" + _repeat(REDACTED),
    # A long run inside a tag, which an attribute pattern must not read from every character.
    "a data uri in a tag": '<img alt="value" src=data:image/png;base64,' + "A" * SIZE + ">",
    "a dashed run in a tag": "<p value " + "a-" * (SIZE // 2) + ">",
    "attributes in a tag": "<p value " + _repeat('a="b" ') + ">",
    "a word run in a tag": "<x value " + "a" * SIZE + ">",
    "sensitive elements never closed": _repeat("<password>x"),
    "sensitive elements and one close": _repeat("<password>") + "</a>",
    "elements named by attributes": _repeat('<p name="password">x'),
    "cdata sections": _repeat("<password><![CDATA[x]]>"),
    "cdata openers with no end": _repeat("<password><![CDATA["),
    "cdata openers and one end": _repeat("<password><![CDATA[") + "]]>",
    "cdata openers over lines, one end": _repeat("<password><![CDATA[\n") + "]]></password>",
    "cdata openers and a close": _repeat("<password><![CDATA[") + "</a>",
    "token names ending a line": _repeat("access_token:\n"),
    "token names and deeper lines": _repeat("ERROR access_token:\n  a:\n"),
    "name and value pairs": _repeat('{"name": "password", "value": "x"}, '),
    "value keys": _repeat("value: "),
    "value keys and quotes": _repeat('value: "'),
    "name keys": _repeat("name: password "),
    "operators in one argument": "mysql -p" + _repeat("x;"),
    "operators and paths": "mysql " + _repeat(";/a/a"),
    "operators in quotes": "mysql " + _repeat("';'"),
    "a secret of punctuation": "password=" + _repeat(",;)&"),
    "null and its neighbours": _repeat('password=null,"a":'),
    "yaml anchors": _repeat("password: &a "),
    "sql passwords": _repeat("PASSWORD '"),
    "identified by": _repeat("identified by "),
    "authorization and schemes": _repeat("Authorization: Bearer "),
    "long jwt segments": _repeat("xeyJ" + "a" * 30 + "."),
    "joined key owners": _repeat("masterkey=x "),
    # A kept value ends where it does, so each pair of a long run must not read the whole run.
    "null pairs with no blank": _repeat("password=null,"),
    "null pairs in an object": _repeat('"password":null,'),
    "counts with no blank": _repeat("tokens=9&"),
    "marker pairs with no blank": _repeat(f"password={REDACTED};"),
    "bare keys with no blank": _repeat("key=a,"),
    "bare keys and colons": _repeat("key=a:"),
    "null and closing marks": _repeat("password=null)]}"),
    # A value that ends in a key, whose separator is read again.
    "values ending in a key": _repeat("password=x,token: "),
    "values ending in a quoted key": _repeat('password="x, "token": '),
    "a long value ending in a key": "password=" + "a" * SIZE + "token: x",
    "keys after comparisons": _repeat("x!=token: "),
    "quoted values running on into keys": "password=" + _repeat('"a"token":'),
    "credentials running on into keys": "Bearer " + _repeat('"a"token":'),
    "flag values running on into keys": "--password " + _repeat('"a"token":'),
    "sql passwords running on into keys": "PASSWORD " + _repeat("'a'token':"),
    "flag values ending in a key": _repeat("--password x,token: y "),
    "tool flags ending in a key": "mysql " + _repeat("-px,token: y "),
    "credentials ending in a key": _repeat("Bearer x,token: y "),
    "ordinary words after a key in a value": "--password x,token: " + _repeat("the "),
    "operators and subshells": "mysql -p" + _repeat("x;$("),
    "set password for": _repeat("set password for a="),
    "set password for and no equals": "set password for " + "a" * SIZE,
    "cookie attributes": "Set-Cookie: a=b; " + _repeat("Path=/1:2; "),
    # A credential glued to a key with a spaced separator, a scheme word or a flag.
    "smtp credentials ending in a spaced key": _repeat("AUTH PLAIN x,password = "),
    "smtp credentials ending in a quoted spaced key": _repeat('AUTH PLAIN x,"password" = '),
    "smtp credentials ending in a scheme word": _repeat("AUTH PLAIN x,Bearer "),
    "tool flags ending in a spaced key": "mysql " + _repeat("-px,token = "),
    "flag values ending in a flag": _repeat("--password x,--password "),
    "a scheme word before flags": "Bearer " + _repeat("--password "),
    "a key and blanks before the separator": "AUTH PLAIN x,password" + " " * SIZE + "= y",
    "a long credential ending in a key": "AUTH PLAIN " + "a" * SIZE + "password = y",
    "a credential of glued scheme words": "AUTH PLAIN " + _repeat("xBearer") + " y",
    "header names before a line break": _repeat("authorization=\nBearer x "),
    # A secret key that ends a line after a prefix takes the indented lines below it.
    "prefixed keys ending lines": _repeat("ERROR password:\n"),
    "prefixed keys over deeper lines": _repeat("ERROR password:\n  a\n"),
    "prefixed keys at deepening indents": "".join(f"{' ' * i}x secret:\n" for i in range(600)),
    "a prefixed key over a long block": "ERROR password:\n" + _repeat("  x: y\n"),
    "unclosed elements over lines": _repeat("ERROR <password>\n  x\n"),
    "unclosed elements with a word on one line": _repeat("<password> x"),
    "unclosed elements glued on one line": _repeat("<password>ab"),
    "unclosed elements with loose attributes": _repeat("<token id=4 x>\n"),
    "unclosed elements with padded values": _repeat("<password>a=="),
    "unclosed elements with ordinary words": _repeat("<password>basic "),
    "an unclosed element before a long run of padding": "<password>" + "=" * SIZE,
    "an unclosed element before many joined pieces": "<password>" + _repeat("a,"),
    "unclosed elements named in an attribute": _repeat('<entry key="password">x '),
    "unclosed elements before flags": _repeat("<password>--p "),
}


@pytest.mark.alone
def test_a_long_run_inside_a_tag_stays_linear_at_two_megabytes() -> None:
    # Reading an attribute name from every character of the run took 37 s at 200 kB.
    for text in (
        '<img alt="value" src=data:image/png;base64,' + "A" * 2_000_000 + ">",
        "<p value " + "a-" * 1_000_000 + ">",
    ):
        started = time.perf_counter()
        assert Redactor().redact(text) == text
        assert time.perf_counter() - started < 5.0


@pytest.mark.alone
@pytest.mark.parametrize("name", PATHOLOGICAL)
def test_pathological_input_is_fast(name: str) -> None:
    text = PATHOLOGICAL[name]
    redactor = Redactor()
    started = time.perf_counter()
    out = redactor.redact(text)
    # Backtracking took seconds to minutes; a shared CI runner takes just over one on a good input.
    assert time.perf_counter() - started < 2.0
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
    # Where a line was cut at the length limit, as cleaning marks it.
    TRUNCATED,
    TRUNCATED + "\n",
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


# The first line of an event as loggers write it, and what a value on the lines below may be.
EVENT_HEADS = ("ERROR ", "WARN  ", "2026-11-10 10:00:00 ERROR [app] ", "x: ", "failed, ")
EVENT_KEYS = ("password:", "api_key:", "secret :", "Authorization:", "credentials:", "<password>")
EVENT_TAILS = ("", " ", "\t", " x", ":")
EVENT_VALUE_LINES = ("  {s}", "    - {s}", "\t{s}", "  a: {s}", "  {s}: b", '  "{s}"', "  {s} x")
EVENT_AFTER = ("", "\nnext", "\n  more", "\n\n  more", "\n</password>")


def test_a_secret_below_a_prefixed_key_never_survives_and_reaches_the_fixed_point() -> None:
    rng = random.Random(20261111)  # noqa: S311 -- reproducible test data, not security
    redactor = Redactor()
    secret = "Zq9x" + "Lm2w"
    leaks: list[str] = []
    for _ in range(5_000):
        head = rng.choice(EVENT_HEADS) + _generated(rng).replace("\n", " ")[:20]
        key, tail = rng.choice(EVENT_KEYS), rng.choice(EVENT_TAILS)
        text = f"{head} {key}{tail if tail != ':' or key.endswith('>') else ''}\n"
        text += rng.choice(EVENT_VALUE_LINES).format(s=secret) + rng.choice(EVENT_AFTER)
        once = redactor.redact(text)
        assert redactor.redact(once) == once, repr(text)
        # A blank or a word after the key on its own line makes the key's value that word, and
        # an earlier rule may have taken the key itself for a credential (`curl -u password:`).
        if tail in ("", ":") and key.rstrip(": ") in once and secret in once:
            leaks.append(text)
    assert leaks == []


# A pair appended to a text: how it is joined on, its key, and how its value is written.
APPENDED_JOINERS = (",", "&", ";", "|", " ", "", ", ", "\n")
APPENDED_KEYS = ("password", "api_key", "client_secret", "DB_PASSWORD", "token", "session_id")
APPENDED_SECRETS = ("Zq9x" + "Lm2w", "Zq9x" + ".Lm2w", "Zq9x" + "!Lm2w")
APPENDED_FORMS = (
    "{key}={secret}",
    "{key}:{secret}",
    "{key}: {secret}",
    '"{key}":"{secret}"',
    "{key} = {secret}",
    "{key} : {secret}",
    "{key} := {secret}",
    "{key}=>{secret}",
    "{key} => {secret}",
    "'{key}':'{secret}'",
    "'{key}' = '{secret}'",
)
# A credential announced by a word rather than by a key. A flag counts only at the start of an
# argument, so it follows a blank.
APPENDED_CREDENTIALS = ("Bearer {secret}", "basic {secret}")
APPENDED_FLAGS = ("--password {secret}", "--api-key {secret}", "--client-secret={secret}")
# What may follow the pair, so that it is not always the end of the text.
APPENDED_TAILS = ("", "", " done", ",x=1", "}", " user=bob", '"', "\nnext")


def _with_a_pair_appended(rng: random.Random, text: str) -> tuple[str, str]:
    key, joiner = rng.choice(APPENDED_KEYS), rng.choice(APPENDED_JOINERS)
    secret = rng.choice(APPENDED_SECRETS)
    form = rng.choice((*APPENDED_FORMS, *APPENDED_FORMS, *APPENDED_CREDENTIALS, *APPENDED_FLAGS))
    # A key glued to the end of a word is another key (`max_` and `token`), and one glued to
    # a provider token is part of that token, so with no joiner the pair follows only what
    # neither a key nor a token can hold.
    if not joiner and text and (text[-1].isalnum() or text[-1] in "_.-[]=/+"):
        joiner = rng.choice(APPENDED_JOINERS[:5])
    if form in APPENDED_FLAGS:
        joiner = " "
    written = form.format(key=key, secret=secret)
    return f"{text}{joiner}{written}{rng.choice(APPENDED_TAILS)}", secret


@pytest.mark.parametrize(("generate", "seed"), [(_generated, 20261111), (_pieces_only, 1111)])
def test_a_secret_pair_appended_to_any_text_is_redacted(
    generate: Callable[[random.Random], str], seed: int
) -> None:
    # Whatever a text ends in (a kept value, a redacted one, half a rule's own start), no rule
    # may read past it in a way that hides the pair that follows.
    rng = random.Random(seed)  # noqa: S311 -- reproducible test data, not security
    redactor = Redactor()
    survived = []
    for _ in range(20_000):
        text, secret = _with_a_pair_appended(rng, generate(rng))
        out = redactor.redact(text)
        if any(secret[i : i + 4] in out for i in range(len(secret) - 3)):
            survived.append((text, out))
    assert survived[:20] == [], len(survived)


# What may stand before a sensitive flag on a logged line: a tool, a scheme word in any spelling,
# SMTP and SQL words, punctuation. None of them may keep the flag's value from going.
BEFORE_A_FLAG = (
    "mysqldump", "mongosh", "sqlcmd", "mosquitto_sub", "podman login", "redis-cli",
    "/usr/bin/curl", "curl.exe", "-u bob", "-h db", "BEARER", "bEaReR", "Basic", "Bearer:",
    "basic=", "Bearer=>", "bearer:=", "Digest", "NTLM", "auth login", "AUTH XOAUTH2",
    "Auth OAuthBearer", "IDENTIFIED BY", "SET PASSWORD FOR app =", "(", "[", ";", "&&", "|",
    "x", "ok", "the", "secret", "PASSWD", "X-Auth-Token", "--host", "--user",
)  # fmt: skip
SENSITIVE_FLAGS = (
    "--password", "--passwd", "--secret", "--client-secret", "--db-password", "--token",
    "--access-token", "--auth-token", "--apikey", "--api_key", "--passphrase", "--cookie",
    "--signature", "--session", "-password",
)  # fmt: skip
AFTER_A_VALUE = ("", " ", " -u bob", " --region eu", " done", " x=1", " AUTH PLAIN", " Bearer")


def test_a_secret_after_any_sensitive_flag_never_survives() -> None:
    rng = random.Random(20261112)  # noqa: S311 -- reproducible test data, not security
    redactor = Redactor()
    alphabet = string.ascii_letters + string.digits
    survived = []
    for _ in range(20_000):
        before = " ".join(rng.choice(BEFORE_A_FLAG) for _ in range(rng.randint(0, 3)))
        body = "".join(rng.choice(alphabet) for _ in range(rng.randint(6, 12)))
        secret = "Q" + body + rng.choice(("", "!", ".", "/"))
        line = f"{before} {rng.choice(SENSITIVE_FLAGS)} {secret}{rng.choice(AFTER_A_VALUE)}"
        out = redactor.redact(line)
        if secret[:7] in out:
            survived.append((line, out))
    assert survived[:20] == [], len(survived)


@pytest.mark.parametrize(("line", "secrets"), REALISTIC_CASES)
def test_a_realistic_second_credential_is_redacted(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets), out


def test_the_same_input_always_gives_the_same_output() -> None:
    first, second = Redactor(), Redactor()
    assert [first.redact(line) for line, _ in CASES] == [second.redact(line) for line, _ in CASES]


def test_the_marker_is_never_mangled() -> None:
    for text in [REDACTED, f"[{REDACTED}]", f'"{REDACTED}"', f"{REDACTED}{REDACTED}"]:
        assert Redactor().redact(text) == text
    assert Redactor().redact(f"token: {REDACTED}") == f"token: {REDACTED}"


# --- gaps found in review -----------------------------------------------------------------


@pytest.mark.parametrize(("line", "secrets"), SHORT_VALUE_CASES)
def test_a_short_value_after_a_sensitive_word_is_redacted(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"level=info token:{SHORT}", f"level=info token:{REDACTED}"),
        (f"&{{Host:db User:app Token:{SHORT}}}", f"&{{Host:db User:app Token:{REDACTED}"),
        (f"{{user: a, token: {SHORT}}}", f"{{user: a, token: {REDACTED}"),
        (f"[mqtt] auth: {SHORT_2}", f"[mqtt] auth: {REDACTED}"),
        # Kept: a blank after the separator, outside a structure, and an ordinary word.
        (
            "failed to refresh token: connection refused",
            "failed to refresh token: connection refused",
        ),
        ("2026-11-10T03:04:05Z auth: ok", "2026-11-10T03:04:05Z auth: ok"),
        # Inside a structure a pair is data, whatever word its value is.
        ("{user: a, token: expired}", f"{{user: a, token: {REDACTED}}}"),
    ],
)
def test_only_an_ordinary_word_is_kept_after_a_sensitive_word(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize("line", ORDINARY_DIAGNOSTICS)
def test_a_diagnostic_without_a_secret_is_left_alone(line: str) -> None:
    assert Redactor().redact(line) == line


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("sessions=12 password=7", f"sessions=12 password={REDACTED}"),
        (f"password={SHORT} password=none", f"password={REDACTED} password=none"),
        ('{"token": null, "secret": "null"}', '{"token": null, "secret": "null"}'),
    ],
)
def test_status_words_and_counts_are_values_too(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), URL_CASES)
def test_a_password_with_url_punctuation_is_redacted(line: str, secrets: list[str]) -> None:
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
def test_the_userinfo_rule(line: str, expected: str) -> None:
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
def test_a_sensitive_flag_redacts_a_value_that_starts_with_a_dash(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), CONTAINER_CASES)
def test_every_scalar_under_a_sensitive_key_is_redacted(line: str, secrets: list[str]) -> None:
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
        # A container that never closes is redacted to the end of the text: it spans lines.
        (
            f"secret=[{SHORT}, {SHORT_2}\nnext=1",
            f"secret=[{REDACTED}, {REDACTED}\n{REDACTED}={REDACTED}",
        ),
        # An inner key is kept where it is the name of a field (`basic`, `pw`), and not
        # otherwise (`u`): it could be a secret used as a key.
        (
            f'"auth": {{"basic": {{"u": "a", "pw": [1, "{SHORT}"]}}}} "x": 1',
            f'"auth": {{"basic": {{"{REDACTED}": "{REDACTED}", "pw": [{REDACTED}, "{REDACTED}"]}}}}'
            ' "x": 1',
        ),
        ('"headers": {"accept": "*/*"}', '"headers": {"accept": "*/*"}'),
        ('"token": {}', '"token": {}'),
    ],
)
def test_a_container_keeps_its_structure(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), COOKIE_CASES)
def test_any_cookie_key_goes_through_the_cookie_rule(line: str, secrets: list[str]) -> None:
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
def test_cookie_names_stay_and_values_go(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), ADJACENT_TOKEN_CASES)
def test_adjacent_tokens_go_in_one_call(line: str, secrets: list[str]) -> None:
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
def test_touching_shapes_reach_the_fixed_point_in_one_call(line: str) -> None:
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
def test_a_value_holding_a_marker_ends_cleanly(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), MORE_CASES)
def test_more_exposures_are_redacted(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize("line", MORE_KEEP)
def test_near_misses_of_the_wider_rules_are_kept(line: str) -> None:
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
def test_what_is_kept_around_the_new_rules(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


# Lines from the review's own probes that still leaked or changed after the items above.
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # What follows a scheme word is its credential, whatever it looks like.
        ("token_type=Bearer expires_in=3600", f"token_type=Bearer {REDACTED}"),
        # The first word that is not an ordinary one goes, here an address.
        (
            "Error: auth: failed to fetch token: dial tcp 192.0.2.1:443: i/o timeout",
            f"Error: auth: failed to fetch token: dial tcp {REDACTED} i/o timeout",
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


# Bypasses of the rules above.


@pytest.mark.parametrize(("line", "secrets"), SCHEME_CASES)
def test_a_credential_followed_by_any_other_character_is_redacted(
    line: str, secrets: list[str]
) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # The credential is the whole token, to the next blank.
        (f"Bearer {OPAQUE}:x", f"Bearer {REDACTED}"),
        (f"Bearer {OPAQUE}=x", f"Bearer {REDACTED}"),
        (f"Bearer token_x={SHORT}", f"Bearer {REDACTED}"),
    ],
)
def test_a_credential_is_the_whole_token(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), KEY_LOOKING_CASES)
def test_a_value_that_looks_like_a_key_is_redacted(line: str, secrets: list[str]) -> None:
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
def test_only_a_quoted_key_before_a_colon_is_kept(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), TOOL_PATH_CASES)
def test_a_tool_called_by_a_path_or_after_a_prefix(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize("line", TOOL_PATH_KEEP)
def test_near_misses_of_tool_paths_are_kept(line: str) -> None:
    assert Redactor().redact(line) == line


# --- one model for every rule -------------------------------------------------------------
# The generated matrix covers the combinations; these pin single lines and exact outputs.


@pytest.mark.parametrize(("line", "secrets"), TOUCHING_CASES)
def test_no_part_of_two_touching_tokens_is_left(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and Redactor().redact(out) == out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (TELEGRAM + TELEGRAM, REDACTED),
        (f"{AWS_KEY_ID}:{AWS_SECRET}{JWT}", REDACTED),
        (f"{JWT}{JWT}", REDACTED),
        (f"{JWT}.", f"{REDACTED}."),
        # A token is taken with the rest of the run it sits in, and no further.
        (f"{AWS_KEY_ID}x1 next", f"{REDACTED} next"),
        (f"{TELEGRAM}x1/sendMessage", f"{REDACTED}/sendMessage"),
        # A prefix that also ends ordinary words needs a boundary; an unmistakable one does not.
        (f"task-{'1' * 20} finished", f"task-{'1' * 20} finished"),
        (f"x{AWS_KEY_ID} next", f"x{REDACTED} next"),
        (f"key_eyJ{'a' * 20}.eyJ{'b' * 20}.{'c' * 20}", f"key_{REDACTED}"),
        # Inside a word (`keyJob.run.now`) those letters are not a token, but a later start
        # in the same run still is one.
        ("monkeyJob.run.now", "monkeyJob.run.now"),
        (f"aeyJx_eyJ{'a' * 9}.eyJ{'b' * 9}.{'c' * 9}", f"aeyJx_{REDACTED}"),
        # After an encoded separator there is no boundary, but segments this long are a token.
        (f"Bearer%20eyJ{'a' * 20}.eyJ{'b' * 20}.{'c' * 20}", f"Bearer%20{REDACTED}"),
        # An unsigned token ends in a dot, which is kept apart from a sentence's full stop.
        (f"eyJ{'a' * 20}.eyJ{'b' * 20}. next", f"{REDACTED} next"),
    ],
)
def test_tokens_that_touch_become_one_marker(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), WORD_THEN_TOKEN_CASES)
def test_a_token_after_a_sensitive_word_goes_whatever_follows_it(
    line: str, secrets: list[str]
) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(("line", "secrets"), TOOL_CASES)
def test_every_tool_on_a_line_has_its_own_flags(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            f"redis-cli -a x && /usr/bin/{CURL} -u a:{SHORT_6} y",
            f"redis-cli -a {REDACTED} && /usr/bin/{CURL} -u a:{REDACTED} y",
        ),
        (f"sshpass -p '{SHORT_6} {SHORT_7}' ssh h", f"sshpass -p '{REDACTED}' ssh h"),
        (f"mysql -uroot -p'{SHORT_6} x' app", f"mysql -uroot -p{REDACTED} app"),
        (
            f"Command '['mysql', '-p{SHORT_6}']' returned 1",
            f"Command '['mysql', '-p{REDACTED}']' returned 1",
        ),
        (f'args=["{CURL}", "-u", "a:{SHORT_6}"]', f'args=["{CURL}", "-u", "a:{REDACTED}"]'),
        (f"{CURL} --user={SHORT_6} x", f"{CURL} --user={REDACTED} x"),
        # A value may start with a dash; a long option is the next flag.
        (f"sshpass -p -{SHORT_6} ssh h", f"sshpass -p {REDACTED} ssh h"),
        ("mysql -p --host db", "mysql -p --host db"),
        # One tool's flags stop at the next tool and at a shell operator.
        ("mysql -e x; nginx -p /etc/nginx", "mysql -e x; nginx -p /etc/nginx"),
        (f"mysql -e x &&{CURL} -u a:{SHORT_6}", f"mysql -e x &&{CURL} -u a:{REDACTED}"),
        (f"mysql -e x | grep -p {SHORT_6}", f"mysql -e x | grep -p {SHORT_6}"),
    ],
)
def test_what_is_kept_around_a_tool_flag(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # The user is kept only where it is a plain name before a password.
        (f"{CURL} -u bob:{SHORT_6} x", f"{CURL} -u bob:{REDACTED} x"),
        (f"{CURL} -u {SHORT_6} x", f"{CURL} -u {REDACTED} x"),
        (f"{CURL} -u name={SHORT_6}:{SHORT_7} x", f"{CURL} -u {REDACTED} x"),
        (f"{CURL} -u 'bob:{SHORT_6} {SHORT_7}' x", f"{CURL} -u 'bob:{REDACTED}' x"),
        # A tool named inside a quoted argument is not a command of its own.
        (f"mysql -e '{CURL} -u a:b' -p{SHORT_6}", f"mysql -e '{CURL} -u a:b' -p{REDACTED}"),
        (f"sshpass -p '{CURL} -u a:{SHORT_6}' ssh h", f"sshpass -p '{REDACTED}' ssh h"),
    ],
)
def test_a_tool_flag_value_is_read_once(line: str, expected: str) -> None:
    out = Redactor().redact(line)
    assert out == expected and Redactor().redact(out) == out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"--api-key '{SHORT_6} {SHORT_7}' next", f"--api-key '{REDACTED}' next"),
        ("--password none --port 1", "--password none --port 1"),
        ("--tokens 3 --sessions 12", "--tokens 3 --sessions 12"),
        ("--key user:42", "--key user:42"),
        (f"--key {HEX}{SHORT_6}", f"--key {REDACTED}"),
        (f"--key x{REDACTED}", f"--key {REDACTED}"),
        ("S: 250 AUTH PLAIN XOAUTH2 CRAM-MD5", "S: 250 AUTH PLAIN XOAUTH2 CRAM-MD5"),
    ],
)
def test_what_a_flag_or_a_mechanism_list_keeps(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), LOWER_CASE_CASES)
def test_basic_and_smtp_auth_in_any_case(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize("line", [*TOOL_KEEP, *LOWER_CASE_KEEP, *NEW_SHAPE_KEEP])
def test_round_2_near_misses_are_kept(line: str) -> None:
    assert Redactor().redact(line) == line


@pytest.mark.parametrize(("line", "secrets"), SCHEME_SEPARATOR_CASES)
def test_a_separator_is_never_taken_for_a_credential(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert out == line.replace(secrets[0], REDACTED)


@pytest.mark.parametrize(("line", "secrets"), SCHEME_PAIR_CASES)
def test_a_pair_after_a_scheme_word_loses_its_value(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"Bearer api_key: {SHORT_6}", f"Bearer {REDACTED}: {REDACTED}"),
        (f'Bearer access_token="{SHORT_6}" x', f"Bearer {REDACTED} x"),
        (f"Bearer session_id = {SHORT_6}", f"Bearer {REDACTED} = {REDACTED}"),
        (f'Bearer "{SHORT_6}"', f'Bearer "{REDACTED}"'),
        (f"Bearer: {SHORT_6}", f"Bearer: {REDACTED}"),
        # Words that describe a credential are stepped over; an ordinary word ends the phrase.
        (f"bearer token {SHORT_6} rejected", f"bearer token {REDACTED} rejected"),
        (f"basic auth header {SHORT_6}", f"basic auth header {REDACTED}"),
        (f"Bearer token missing for {SHORT_6}", f"Bearer token missing for {SHORT_6}"),
        # Padding goes with the credential, and an ordinary word after it stays.
        (f"sent Basic {PADDED_ONE} after 401", f"sent Basic {REDACTED} after 401"),
        (f"sent Basic api_key= {SHORT_6}", f"sent Basic {REDACTED} {REDACTED}"),
        # A challenge names its parameters, which are not credentials.
        (
            'Bearer error="invalid_token", scope="read"',
            'Bearer error="invalid_token", scope="read"',
        ),
        (f"Bearer realm={SHORT_6}", f"Bearer {REDACTED}"),
        # One scheme word may be the value before another.
        (f"password=Bearer {SHORT_6}", f"password={REDACTED} {REDACTED}"),
    ],
)
def test_what_follows_a_scheme_word(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), PADDED_COOKIE_CASES)
def test_a_padded_value_is_not_a_cookie_name(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"session_cookie={PADDED_ONE}", f"session_cookie={REDACTED}"),
        (f"Cookie: sid={PADDED_ONE}; theme=dark", f"Cookie: sid={REDACTED}; theme={REDACTED}"),
        # A cookie that is being deleted has no value: its name cannot be told from one.
        ("Set-Cookie: sid=; Path=/; Max-Age=0", f"Set-Cookie: {REDACTED}; Path=/; Max-Age=0"),
        (f"cookie={SHORT_6}==", f"cookie={REDACTED}"),
    ],
)
def test_cookie_names_are_kept_only_before_a_value(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "values"), ORDINARY_VALUE_CASES)
def test_no_word_list_keeps_the_value_of_a_secret_key(line: str, values: list[str]) -> None:
    out = Redactor().redact(line)
    assert REDACTED in out and not out.rstrip('"}').endswith(values[0])


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # The only values kept after a secret key say that there is none.
        ("password: none", "password: none"),
        ("password=None user=bob", "password=None user=bob"),
        ("Token:<nil>", "Token:<nil>"),
        ('{"api_key": null, "secret": ""}', '{"api_key": null, "secret": ""}'),
        ("password=undefined", "password=undefined"),
        ("password: none, user: bob", "password: none, user: bob"),
        # A word that only resembles one of them is a value.
        ("password: nothing", f"password: {REDACTED}"),
        ("password=empty", f"password={REDACTED}"),
        ("password=false", f"password={REDACTED}"),
        (f"password: none {SHORT_6}", f"password: {REDACTED}"),
        # Diagnostics that this costs, on purpose.
        ("secret: not found in vault path kv/app", f"secret: {REDACTED} path kv/app"),
        ("(using password: YES)", f"(using password: {REDACTED})"),
        ("auth=ok user=alice", f"auth={REDACTED} user=alice"),
    ],
)
def test_what_is_kept_after_a_sensitive_key(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


def test_nothing_in_a_list_is_a_key() -> None:
    assert Redactor().redact(f'"token": ["{SHORT_6}":]') == f'"token": ["{REDACTED}":]'
    assert Redactor().redact(f"token: [{SHORT_6}: 1]") == f"token: [{REDACTED}: {REDACTED}]"


@pytest.mark.parametrize(("line", "secrets"), ORDINARY_FIRST_WORD_CASES)
def test_an_ordinary_first_word_does_not_let_the_rest_through(
    line: str, secrets: list[str]
) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"token: user {SHORT_6}", f"token: user {REDACTED}"),
        (f"token: user {SHORT_6} rejected", f"token: user {REDACTED} rejected"),
        (f"password: is {SHORT_6}", f"password: {REDACTED}"),
        (f"password: is {SHORT_6} for bob", f"password: {REDACTED} for bob"),
        (f"X-Api-Key: the {SHORT_6}", f"X-Api-Key: {REDACTED}"),
        # A header name is not a noun in a sentence, so its words go with the value.
        ("X-Auth-Token: expired", f"X-Auth-Token: {REDACTED}"),
        # The one token this costs a real message.
        ("auth: user alice logged in", f"auth: user {REDACTED} logged in"),
        ("AuthService : login failed for bob", f"AuthService : login failed for {REDACTED}"),
        # In a structure a comma ends the value; in a sentence it does not end the sentence.
        (f"{{token: expired, user: {SHORT_6}}}", f"{{token: {REDACTED}, user: {SHORT_6}}}"),
        (f"token: expired, {SHORT_6}", f"token: expired, {REDACTED}"),
        (f'token: invalid "{SHORT_6}"', f'token: invalid "{REDACTED}"'),
        # A second pair in the sentence is read as a pair, by the class of its own key.
        ("auth: failed password: server", f"auth: failed password: {REDACTED}"),
        ("auth: ok password = server", f"auth: ok password = {REDACTED}"),
        ("auth: ok user = bob", "auth: ok user = bob"),
        (f"password: is token: {SHORT_6}", f"password: {REDACTED} token: {REDACTED}"),
        ("password: none user: bob", "password: none user: bob"),
        (f"auth: error: {SHORT_6}", f"auth: error: {REDACTED}"),
        (f'password: is "{SHORT_6}"', f'password: {REDACTED} "{REDACTED}"'),
    ],
)
def test_a_value_after_a_blank_is_the_ordinary_words_and_one_more(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), DIGIT_PASSWORD_CASES)
def test_a_password_that_starts_with_digits_is_not_a_port(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"amqp://guest:2024/{SHORT_6}@rabbit", f"amqp://{REDACTED}@rabbit"),
        # A name with a dot, or `localhost`, before the digits is a host and its port.
        ("http://localhost:8080/u@x", "http://localhost:8080/u@x"),
        ("http://[::1]:8080/u@x", "http://[::1]:8080/u@x"),
        # Without one, the text up to the last `@` goes: it may be a user and a password.
        ("http://api:8080/users/bob@example.invalid", f"http://{REDACTED}@example.invalid"),
        (f"rsync user:{SHORT_6}@[fe80::1]:/data", f"rsync user:{REDACTED}@[fe80::1]:/data"),
    ],
)
def test_what_counts_as_a_port(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(("line", "secrets"), NEW_SHAPE_CASES)
def test_new_shapes_of_a_pair_are_read(line: str, secrets: list[str]) -> None:
    out = Redactor().redact(line)
    assert all(s not in out for s in secrets) and REDACTED in out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"config['password'] = '{SHORT_6}'", f"config['password'] = '{REDACTED}'"),
        (f"password=b'{SHORT_6}'", f"password=b'{REDACTED}'"),
        (f'password: Some("{SHORT_6}")', f'password: Some("{REDACTED}")'),
        (f'password = """{SHORT_6}"""', f'password = """{REDACTED}"""'),
        (f'password = """a\n{SHORT_6}', f'password = """{REDACTED}'),
        # A prefix is kept only where the string closes and the value ends there.
        (f"password=b'{SHORT_6}'x", f"password={REDACTED}"),
        (f'password="{SHORT_6}"{SHORT_7} x', f'password="{REDACTED}"{REDACTED} x'),
        (
            f'<property name="password" value="{SHORT_6}"/>',
            f'<property name="password" value="{REDACTED}"/>',
        ),
        (f'<input id="csrf" value="{SHORT_6}">', f'<input id="csrf" value="{REDACTED}">'),
        (f"<ns:secret>{SHORT_6}</ns:secret>", f"<ns:secret>{REDACTED}</ns:secret>"),
        ("<password>null</password>", "<password>null</password>"),
        (f"<key>{SHORT_6}</key>", f"<key>{SHORT_6}</key>"),
        (f"<key>{HEX}{SHORT_6}</key>", f"<key>{REDACTED}</key>"),
    ],
)
def test_new_shapes_keep_what_is_around_the_value(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # A container under a sensitive key runs to its close, across lines.
        (
            f'"password": [\n  "{SHORT_6}",\n  "{SHORT_7}"\n], "user": "bob"',
            f'"password": [\n  "{REDACTED}",\n  "{REDACTED}"\n], "user": "bob"',
        ),
        (
            f'"credentials": {{\n  "user": "app",\n  "value": "{SHORT_6}"\n}}\nnext: 1',
            f'"credentials": {{\n  "user": "{REDACTED}",\n  "value": "{REDACTED}"\n}}\nnext: 1',
        ),
        # A YAML block is the same thing with indentation in place of brackets.
        (f"password:\n  - {SHORT_6}\nuser: bob", f"password:\n  - {REDACTED}\nuser: bob"),
        (
            f"  credentials:\n    user: app\n    value: {SHORT_6}\n  port: 5432",
            f"  credentials:\n    user: {REDACTED}\n    value: {REDACTED}\n  port: 5432",
        ),
        (
            f"secrets:\n- {SHORT_6}\n\n- {SHORT_7}\nx: 1",
            f"secrets:\n- {REDACTED}\n\n- {REDACTED}\nx: 1",
        ),
        (
            f'auth:\n  basic:\n    "user": "{SHORT_6}"\n  {SHORT_7}',
            f'auth:\n  basic:\n    "user": {REDACTED}\n  {REDACTED}',
        ),
        # A secret used as a key is not the name of a field, in either form.
        (f'api_keys: {{"{SHORT_6}": "service"}}', f'api_keys: {{"{REDACTED}": "{REDACTED}"}}'),
        (f"api_keys:\n  {SHORT_6}: service", f"api_keys:\n  {REDACTED}: {REDACTED}"),
        (
            f"tokens: {{{SHORT_6}: 1, name: x}}",
            f"tokens: {{{REDACTED}: {REDACTED}, name: {REDACTED}}}",
        ),
        # Not a block: the key ends a sentence, and what follows is a stack trace.
        (
            f'could not read token:\n  File "a.py", line 3\n    {SHORT_6}',
            f'could not read token:\n  File "a.py", line 3\n    {SHORT_6}',
        ),
    ],
)
def test_a_container_under_a_sensitive_key_spans_lines(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


PADDED_VALUE = "QmFzZTY0" + "cGFkZGVkZg=="


@pytest.mark.parametrize(
    "line",
    [
        f"<password><![CDATA[\n  {SHORT_6}",
        f"ERROR could not parse <password><![CDATA[\n  {SHORT_6}",
        f"<password><![CDATA[  \n  {SHORT_6}\n  {SHORT_7}",
    ],
)
def test_a_cdata_opener_with_its_value_on_the_lines_below_is_a_known_gap(line: str) -> None:
    # Parked, and listed in the development guide: with nothing after the opener, the rules for
    # text over lines see no value there.
    assert Redactor().redact(line) == line


def test_a_cdata_opener_with_its_value_below_is_redacted_where_a_close_follows() -> None:
    line = f"<password><![CDATA[\n  {SHORT_6}\n</password>"
    assert Redactor().redact(line) == f"<password>{REDACTED}</password>"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # A logger's prefix comes before the key on the first line of a real event, so a secret
        # key that ends its line takes the indented lines after it wherever it stands.
        (f"ERROR api_key:\n  {SHORT_6}", f"ERROR api_key:\n  {REDACTED}"),
        (f"WARN  secret:\n    {SHORT_6}", f"WARN  secret:\n    {REDACTED}"),
        (
            f"ERROR invalid settings: smtp_password:\n  {SHORT_6}",
            f"ERROR invalid settings: smtp_password:\n  {REDACTED}",
        ),
        (
            f"2026-11-10 10:00:00 ERROR [app] password:\n  - {SHORT_6}\n  - {SHORT_7}",
            f"2026-11-10 10:00:00 ERROR [app] password:\n  - {REDACTED}\n  - {REDACTED}",
        ),
        (
            f"ERROR credentials:\n  user: app\n  value: {SHORT_6}",
            f"ERROR credentials:\n  user: {REDACTED}\n  value: {REDACTED}",
        ),
        (f"ERROR api_keys:\n  {SHORT_6}: service", f"ERROR api_keys:\n  {REDACTED}: {REDACTED}"),
        # A header key with nothing after it on its line heads a block like any secret key.
        (f"Authorization:\n  {SHORT_6}", f"Authorization:\n  {REDACTED}"),
        (f"ERROR Authorization:\n  value: {SHORT_6}", f"ERROR Authorization:\n  value: {REDACTED}"),
        # The block ends at the first line that is not indented further than the key's line.
        (
            f"ERROR db password:\n  {SHORT_6}\nnext line",
            f"ERROR db password:\n  {REDACTED}\nnext line",
        ),
        # A prose key in a sentence still ends it: what follows is a stack trace.
        (
            f'ERROR could not read token:\n  File "a.py", line 3\n    {SHORT_6}',
            f'ERROR could not read token:\n  File "a.py", line 3\n    {SHORT_6}',
        ),
        # A sensitive element left open, whose tag leads onto the lines after it, loses
        # everything after the tag: its text there, and on the tag's own line.
        (
            f"ERROR could not parse <password>\n  {SHORT_6}",
            f"ERROR could not parse <password>{REDACTED}",
        ),
        (f"ERROR <secret>{SHORT_6}\n  {SHORT_7}", f"ERROR <secret>{REDACTED}"),
        (f'<param name="password">\n  {SHORT_6}', f'<param name="password">{REDACTED}'),
        (f"<key>\n  {HEX}{SHORT_6}", f"<key>{REDACTED}"),
        (f"<key>\n  {SHORT_6}", f"<key>\n  {SHORT_6}"),
        ("<password>\n  ", "<password>\n  "),
        # On one line, or with words or loose attributes after the tag, only a value glued to
        # the tag goes; the words after it are text, and a tag with nothing glued to it is text
        # that reads like one.
        (f"<secret>{SHORT_6} and more", f"<secret>{REDACTED} and more"),
        (f"<secret>{SHORT_6} and more\n  next", f"<secret>{REDACTED} and more\n  next"),
        (f"<password>{SHORT_6}", f"<password>{REDACTED}"),
        (
            f"ERROR could not parse <password>{SHORT_6}",
            f"ERROR could not parse <password>{REDACTED}",
        ),
        (f"<token>{SHORT_6} x", f"<token>{REDACTED} x"),
        # What another rule reads after the tag is read by it first: a pair glued to the tag,
        # a scheme and its credential, a key with its value after a blank.
        (
            f'WARN <entry key="password">secret="{SHORT_6}"/>',
            f'WARN <entry key="{REDACTED}">secret="{REDACTED}"/>',
        ),
        (f'<password>{{"password"= "{SHORT_6}"}}', f'<password>{{"password"= "{REDACTED}"}}'),
        (f"<password>AUTH PLAIN {SHORT_6}", f"<password>{REDACTED} {REDACTED} {REDACTED}"),
        (f"<password>AUTH LOGIN {SHORT_6}", f"<password>{REDACTED} {REDACTED} {REDACTED}"),
        (f"<password>api_key: {SHORT_6}", f"<password>api_key: {REDACTED}"),
        (f"<password>{SHORT_6}=7xLm9", f"<password>{REDACTED}"),
        # A value of punctuation or of letters outside ASCII is a value like any other.
        ("<password>!@#$%^&*", f"<password>{REDACTED}&{REDACTED}"),
        ("<password>pässwörd€ more", f"<password>{REDACTED} more"),
        ("<secret>————", f"<secret>{REDACTED}"),
        ("<password>refused ¡¿", f"<password>{REDACTED} {REDACTED}"),
        ("<password>none", "<password>none"),
        # A separator with no marker after it is padding or text, not a key another rule read.
        (f"<SMTP_PASSWORD>{SHORT_6}= =", f"<SMTP_PASSWORD>{REDACTED} ="),
        (f"<passwd>{SHORT_6}: -v -v", f"<passwd>{REDACTED} -v -v"),
        (f"<password>{SHORT_6},2xLm9", f"<password>{REDACTED},{REDACTED}"),
        (f"<password>basic {SHORT_6} x", f"<password>{REDACTED} {REDACTED} x"),
        (f"<password>basic {PADDED_VALUE}", f"<password>{REDACTED} {REDACTED}"),
        (f"<password>refused {SHORT_6}", f"<password>{REDACTED} {REDACTED}"),
        (f"<password>Token --api-key {SHORT_6}", f"<password>{REDACTED} --api-key {REDACTED}"),
        (f"<secret>{PADDED_VALUE},x=1", f"<secret>{REDACTED},{REDACTED}"),
        (f"<secret>'{PADDED_VALUE}' more", f"<secret>{REDACTED} more"),
        ("<password>null</ok>", "<password>null</ok>"),
        ("<password>", "<password>"),
        ("<password>  ", "<password>  "),
        (f"<key>{SHORT_6}", f"<key>{SHORT_6}"),
        (f"<key>{HEX}{SHORT_6}", f"<key>{REDACTED}"),
        (
            "usage: tool --password <password> [options]",
            "usage: tool --password [redacted] [options]",
        ),
        ("<Session id=42 at 0x7f3a>", "<Session id=42 at 0x7f3a>"),
        (
            'closing <Session id=42 at 0x7f3a>\n  File "a.py", line 3',
            'closing <Session id=42 at 0x7f3a>\n  File "a.py", line 3',
        ),
        ("missing required argument <token> for x", "missing required argument <token> for x"),
        ("expected Vec<Token> but found x", "expected Vec<Token> but found x"),
        ('<input type="password"> has no label', '<input type="password"> has no label'),
        # A closed element, or one closed by another element's tag, is read as before.
        (f"<password>{SHORT_6}</password> ok", f"<password>{REDACTED}</password> ok"),
        # A private key block in one event goes from its armour to its end, whatever prefix
        # each of its lines carries, or to the end of the event if its end never came.
        (
            f"ERROR {DASHES}BEGIN RSA PRIVATE KEY{DASHES}\nERROR {KEY_BODY[0]}\n"
            f"ERROR {KEY_BODY[1]}\nERROR {DASHES}END RSA PRIVATE KEY{DASHES}",
            f"ERROR {DASHES}BEGIN RSA PRIVATE KEY{DASHES}{REDACTED}"
            f"{DASHES}END RSA PRIVATE KEY{DASHES}",
        ),
        (
            f"ERROR {DASHES}BEGIN PRIVATE KEY{DASHES}\n  {KEY_BODY[0]}\n  {KEY_BODY[1]}",
            f"ERROR {DASHES}BEGIN PRIVATE KEY{DASHES}{REDACTED}",
        ),
    ],
)
def test_a_value_on_the_lines_after_a_prefixed_key_is_redacted(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("password", SECRET),
        ("X-Api-Key", SECRET),
        ("config['password']", SECRET),
        ("AWS_SECRET_ACCESS_KEY", SECRET),
        ("Authorization", SECRET),
        ("auth_password", SECRET),
        ("token", PROSE),
        ("session_id", PROSE),
        ("X-Auth-Token", PROSE),
        ("authcode", PROSE),
        ("authentication", PROSE),
        ("authentication_string", PROSE),
        ("authdata", PROSE),
        ("oauth", PROSE),
        ("oauth_token", PROSE),
        ("bearer", PROSE),
        ("key", IF_RANDOM),
        ("routing_key", IF_RANDOM),
        ("oauth_provider", NOT_SENSITIVE),
        ("password_changed_at", NOT_SENSITIVE),
        ("auth_url", NOT_SENSITIVE),
        ("token_count", NOT_SENSITIVE),
        ("tokenizer", NOT_SENSITIVE),
        ("author", NOT_SENSITIVE),
        ("authenticated", NOT_SENSITIVE),
        ("WWW-Authenticate", NOT_SENSITIVE),
        ("unauthorized", NOT_SENSITIVE),
        ("pa\u017fsword", NOT_SENSITIVE),
        ("to\u212aen", NOT_SENSITIVE),
        ("", NOT_SENSITIVE),
    ],
)
def test_a_key_name_has_one_class(name: str, kind: int) -> None:
    assert classify(name).kind == kind


def test_the_words_a_key_is_judged_by() -> None:
    assert classify("sessions").counts and classify("Set-Cookie").cookie
    assert classify("Proxy-Authorization").authorization
    # A secret word wins over a prose word, and no list holds a word of both kinds.
    assert classify("session_secret").kind == SECRET
    assert is_null("None") and is_null("<nil>") and is_null("(null)") and not is_null("nullable")
    assert not is_null("\u212aone")
    assert is_field_name("user") and is_field_name("access_token") and is_field_name("oauth2")
    assert not is_field_name("u") and not is_field_name(SHORT_6) and not is_field_name("user name")
    assert not {"null", "none", "nil", "undefined"} & ORDINARY_WORDS
    assert all(word == word.lower() and word.isascii() for word in ORDINARY_WORDS)


def test_a_quoted_string_is_read_to_where_it_really_ends() -> None:
    read, quoted = redaction_text.read_quoted, redaction_text.Quoted
    assert read("abc", 0) is None
    assert read('"a" b', 0) == quoted(0, 3, 1, 2, '"', '"')
    # A string that touches the closing quote is part of the same value.
    assert read('"a""b" c', 0) == quoted(0, 6, 1, 5, '"', '"')
    # Unclosed: to the end of the line. Triple: across lines, to the closing triple or the end.
    assert read('"a b\nc', 0) == quoted(0, 4, 1, 4, '"', "")
    assert read('"""a\nb""" c', 0) == quoted(0, 9, 3, 6, '"""', '"""')
    assert read("'''a\nb", 0) == quoted(0, 6, 3, 6, "'''", "")
    assert read('\\"a\\" b', 0) == quoted(0, 5, 2, 3, '\\"', '\\"')


def test_a_blank_is_any_space_but_a_line_break() -> None:
    # The class is spelt out for ASCII-only patterns, and has to agree with `str.isspace`.
    blank = re.compile(redaction_text.BLANK)
    for code in range(sys.maxunicode + 1):
        character = chr(code)
        assert bool(blank.fullmatch(character)) == (character.isspace() and character != "\n")


@pytest.mark.parametrize("space", [" ", "\t", "\u00a0", "\u2003", "\u3000"])
def test_any_blank_separates_what_a_space_does(space: str) -> None:
    for line in (
        f"Bearer{space}{SHORT_6}",
        f"password{space}={space}{SHORT_6}",
        f"--password{space}{SHORT_6}",
        f"mysql{space}-p{space}{SHORT_6}",
        f"AUTH{space}PLAIN{space}{SHORT_6}",
        f"token{space}{LONG_TOKEN}",
    ):
        assert Redactor().redact(line) == line.replace(SHORT_6, REDACTED).replace(
            LONG_TOKEN, REDACTED
        )


def test_a_failure_in_a_built_in_rule_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def exploding(text: str) -> str:
        raise RecursionError

    monkeypatch.setattr(redact, "_RULES", (exploding,))
    assert Redactor().redact(f"password={PASSWORD}") == REDACTED


def test_text_that_never_settles_is_replaced_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    # No rule behaves like this one, but if rules ever kept changing each other's output, the
    # caller must still get a fixed point and not a text that the next call would alter.
    monkeypatch.setattr(redact, "_RULES", (lambda text: text + "x",))
    assert Redactor().redact("abc") == REDACTED


def test_the_rules_run_until_nothing_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[str] = []

    def once(text: str) -> str:
        runs.append(text)
        return text.replace("secret", REDACTED)

    monkeypatch.setattr(redact, "_RULES", (once,))
    assert Redactor().redact("no change") == "no change" and len(runs) == 1
    assert Redactor().redact("a secret") == f"a {REDACTED}" and len(runs) == 3


def test_a_value_made_of_markers_is_left_alone() -> None:
    for line in (
        f"password={REDACTED}{REDACTED}",
        f"Bearer {REDACTED}{REDACTED}",
        f"{CURL} -u {REDACTED}{REDACTED} x",
        f"--password {REDACTED}{REDACTED}",
        f'"token": "{REDACTED}{REDACTED}"',
        f"Cookie: sid={REDACTED}; x={REDACTED}",
        f"password: [{REDACTED}, {REDACTED}]",
    ):
        assert Redactor().redact(line) == line


# --- punctuation in values, commands without blanks, named values ----------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # A bare value runs to the next blank, whatever punctuation it starts with or holds.
        (f"password=){SHORT_6}", f"password={REDACTED}"),
        (f"password: ;{SHORT_6}", f"password: {REDACTED}"),
        (f"api_key=&{SHORT_6}", f"api_key={REDACTED}"),
        (f"password={SHORT_6},{SHORT_7}", f"password={REDACTED}"),
        (f"password: a){SHORT_6}", f"password: {REDACTED}"),
        (f"token: the){SHORT_6}", f"token: {REDACTED}"),
        (f'password={SHORT_6}"{SHORT_7}`x next', f"password={REDACTED} next"),
        # The readable neighbour goes with it, which is the price.
        (f"password={SHORT_6},user=bob host=db", f"password={REDACTED} host=db"),
        (f"?password={SHORT_6}&user=bob", f"?password={REDACTED}"),
        # A YAML anchor or tag stands before the value, not in place of it.
        (f"password: &db_pw {SHORT_6}", f"password: {REDACTED}"),
        (f"password: !!str {SHORT_6} # set", f"password: {REDACTED} # set"),
        (f"token: &anchor {SHORT_6}", f"token: {REDACTED}"),
        (f'password: &db_pw "{SHORT_6}"', f'password: {REDACTED} "{REDACTED}"'),
        (f"password = = {SHORT_6}", f"password = {REDACTED}"),
        # The same after a scheme word.
        (f"Bearer ,{SHORT_6} next", f"Bearer {REDACTED} next"),
        (f"sent Basic {SHORT_6}){SHORT_7}, then", f"sent Basic {REDACTED} then"),
        # A value that says there is none is still kept where only a close or the next pair of
        # a structure follows it, and nowhere else.
        ('{"password":null,"user":"bob"}', '{"password":null,"user":"bob"}'),
        ("(password=None)", "(password=None)"),
        ("tokens=9,sessions=3", "tokens=9,sessions=3"),
        ("{token: none}", "{token: none}"),
        (f"password=null,{SHORT_6}", f"password={REDACTED}"),
        (f"password=null){SHORT_6}", f"password={REDACTED}"),
        # In a sentence the marks after an ordinary word are not part of it.
        ("(token: expired)", "(token: expired)"),
        ("(using password: YES)", f"(using password: {REDACTED})"),
        (f"{{token: expired, user: {SHORT_6}}}", f"{{token: {REDACTED}, user: {SHORT_6}}}"),
    ],
)
def test_a_bare_value_runs_to_the_next_blank(line: str, expected: str) -> None:
    out = Redactor().redact(line)
    assert out == expected and Redactor().redact(out) == out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            f"mysql -p{SHORT_6}&&{CURL} -u alice:{SHORT_7} http://h",
            f"mysql -p{REDACTED}&&{CURL} -u alice:{REDACTED} http://h",
        ),
        (
            f"mysql -p{SHORT_6};{CURL} -u a:{SHORT_7} x",
            f"mysql -p{REDACTED};{CURL} -u a:{REDACTED} x",
        ),
        (f"echo x|/usr/bin/mysql -p{SHORT_6}", f"echo x|/usr/bin/mysql -p{REDACTED}"),
        (
            f'redis-cli ping||"/usr/bin/mysql" -p{SHORT_6}',
            f'redis-cli ping||"/usr/bin/mysql" -p{REDACTED}',
        ),
        (f"redis-cli ping&mysql -p {SHORT_6}", f"redis-cli ping&mysql -p {REDACTED}"),
        ("mysql -e x; nginx -p /etc/nginx", "mysql -e x; nginx -p /etc/nginx"),
        (f"mysql -e x &&{CURL} -u a:{SHORT_6}", f"mysql -e x &&{CURL} -u a:{REDACTED}"),
        # Where no tool follows it, the character is part of the argument: a URL holds `&`,
        # and a password may hold any of them.
        (
            f"{CURL} https://h/?a=1&b=2 -u a:{SHORT_6}",
            f"{CURL} https://h/?a=1&b=2 -u a:{REDACTED}",
        ),
        (f"mysql -p{SHORT_6};{SHORT_7} db", f"mysql -p{REDACTED} db"),
        (f"mysql -p'{SHORT_6};{CURL}' db", f"mysql -p{REDACTED} db"),
    ],
)
def test_a_shell_operator_ends_a_command_without_blanks(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            f'{{"name": "DB_PASSWORD", "value": "{SHORT_6}"}}',
            f'{{"name": "DB_PASSWORD", "value": "{REDACTED}"}}',
        ),
        (
            f'[{{"Name":"POSTGRES_PASSWORD","Value":"{SHORT_6}"}},{{"Name":"TZ","Value":"UTC"}}]',
            f'[{{"Name":"POSTGRES_PASSWORD","Value":"{REDACTED}"}},{{"Name":"TZ","Value":"UTC"}}]',
        ),
        (
            f"env:\n  - name: DB_PASSWORD\n    value: {SHORT_6}\n  - name: PORT\n    value: 8080",
            f"env:\n  - name: DB_PASSWORD\n    value: {REDACTED}\n  - name: PORT\n    value: 8080",
        ),
        (
            f"- name: PORT\n  value: 8080\n- name: API_TOKEN\n  value: {SHORT_6}",
            f"- name: PORT\n  value: 8080\n- name: API_TOKEN\n  value: {REDACTED}",
        ),
        (
            f'{{"value": "{SHORT_6}", "name": "client_secret"}}',
            f'{{"value": "{REDACTED}", "name": "client_secret"}}',
        ),
        (f"name=DB_PASSWORD value={SHORT_6}", f"name=DB_PASSWORD value={REDACTED}"),
        # A name that is not sensitive, a name in another object, and a value with no name.
        ('{"name": "PORT", "value": "8080"}', '{"name": "PORT", "value": "8080"}'),
        (
            '{"name": "DB_PASSWORD"}, {"value": "8080"}',
            '{"name": "DB_PASSWORD"}, {"value": "8080"}',
        ),
        ("value: 8080", "value: 8080"),
    ],
)
def test_a_value_named_by_the_pair_beside_it(line: str, expected: str) -> None:
    assert Redactor().redact(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # SQL statements, which a database logs when one fails.
        (f"ALTER USER app WITH PASSWORD '{SHORT_6}'", f"ALTER USER app WITH PASSWORD '{REDACTED}'"),
        (
            f"CREATE USER app IDENTIFIED BY '{SHORT_6}';",
            f"CREATE USER app IDENTIFIED BY '{REDACTED}';",
        ),
        (
            f"identified with mysql_native_password by '{SHORT_6}'",
            f"identified with mysql_native_password by '{REDACTED}'",
        ),
        # An owner and `key` written as one word.
        (f"masterkey={SHORT_6}", f"masterkey={REDACTED}"),
        (f"SIGNINGKEY={SHORT_6} hmackeys={SHORT_7}", f"SIGNINGKEY={REDACTED} hmackeys={REDACTED}"),
        ("monkey=banana hotkey=f5", "monkey=banana hotkey=f5"),
        # A close of the other kind does not end a container.
        (f"password: [x}} {SHORT_6}] next", f"password: [{REDACTED}}} {REDACTED}] next"),
        # XML: CDATA, a name given in an attribute, a closing tag in another case, a stray `<`.
        (f"<password><![CDATA[{SHORT_6}]]></password>", f"<password>{REDACTED}</password>"),
        (f'<param name="password">{SHORT_6}</param>', f'<param name="password">{REDACTED}</param>'),
        (f"<Password>{SHORT_6}</password>", f"<Password>{REDACTED}</password>"),
        (f"<password>a<{SHORT_6}</password>", f"<password>{REDACTED}</password>"),
        ('<param name="port">8080</param>', '<param name="port">8080</param>'),
        ("<password><a>x</a></password>", "<password><a>x</a></password>"),
        ('<password/><a href="x">y</a>', '<password/><a href="x">y</a>'),
        (f'<entry key="password">{SHORT_6}</entry>', f'<entry key="{REDACTED}">{REDACTED}</entry>'),
        # Only a `Set-Cookie` header has attributes.
        (f"Cookie: path={SHORT_6}; sid={SHORT_7}", f"Cookie: path={REDACTED}; sid={REDACTED}"),
        (f"Set-Cookie: sid={SHORT_6}; Path=/", f"Set-Cookie: sid={REDACTED}; Path=/"),
    ],
)
def test_smaller_shapes_are_read(line: str, expected: str) -> None:
    out = Redactor().redact(line)
    assert out == expected and Redactor().redact(out) == out


# --- a pair after a pair -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # A value that is kept takes up only itself: the pair glued to it is read as a pair.
        (
            f'{{"name":"bob","password":null,"token":"{SHORT_6}","email":"a@b"}}',
            f'{{"name":"bob","password":null,"token":"{REDACTED}","email":"a@b"}}',
        ),
        (
            f'{{"password":null,"api_key":"{SHORT_6}"}}',
            f'{{"password":null,"api_key":"{REDACTED}"}}',
        ),
        (
            f"GET /cb?id_token=null&access_token={SHORT_6} 302",
            f"GET /cb?id_token=null&access_token={REDACTED} 302",
        ),
        (
            f"GET /cb?token={JWT}&api_key={SHORT_6} 200",
            f"GET /cb?token={REDACTED}&api_key={REDACTED} 200",
        ),
        (f"secret={SHAPED_TOKENS[2]},api_key={SHORT_6}", f"secret={REDACTED},api_key={REDACTED}"),
        (f"password={REDACTED};secret={SHORT_6}", f"password={REDACTED};secret={REDACTED}"),
        (f"tokens=9,secret={SHORT_6}", f"tokens=9,secret={REDACTED}"),
        (f"sessions=3&session={SHORT_6}", f"sessions=3&session={REDACTED}"),
        (f"password: null,api_key={SHORT_6}", f"password: null,api_key={REDACTED}"),
        (f"token: none,password={SHORT_6}", f"token: none,password={REDACTED}"),
        (
            f"auth=None,client_secret={SHORT_6} user=bob",
            f"auth=None,client_secret={REDACTED} user=bob",
        ),
        (f"password=null,user=bob,token={SHORT_6}", f"password=null,user=bob,token={REDACTED}"),
        # A value that is not a secret by its key's name may hold a pair of its own.
        (f"sort_key=name,token={SHORT_6}", f"sort_key=name,token={REDACTED}"),
        (f"key=a|password:{SHORT_6}", f"key={REDACTED}"),
        ("cache key=user:42 hit", "cache key=user:42 hit"),
        (f"Server=db;Key={LONG_TOKEN};Timeout=3", f"Server=db;Key={REDACTED};Timeout=3"),
        ("Server=db;Key=primary;Timeout=3", "Server=db;Key=primary;Timeout=3"),
        # A value that runs to the next blank may end in a key, and that key has a value.
        (
            f"password={SHORT_6},token: {SHORT_7} user=bob",
            f"password={REDACTED} {REDACTED} user=bob",
        ),
        (f"password: {SHORT_6};api_key: {SHORT_7}", f"password: {REDACTED} {REDACTED}"),
        (
            f"password={SHORT_6}|token: the {SHORT_7} then",
            f"password={REDACTED} the {REDACTED} then",
        ),
        (f'password="{SHORT_6}"token: {SHORT_7}', f'password="{REDACTED}"{REDACTED} {REDACTED}'),
        (f"password={SHORT_6}: rejected", f"password={REDACTED} rejected"),
        # The same where another rule reads the value: there the ordinary words go too.
        (f"mysql -p{SHORT_6},token: {SHORT_7} -h db", f"mysql -p{REDACTED} {REDACTED} -h db"),
        (
            f"{CURL} -u bob:{SHORT_6};api_key: the {SHORT_7} x",
            f"{CURL} -u bob:{REDACTED} {REDACTED} {REDACTED} x",
        ),
        (f"--password {SHORT_6},token: {SHORT_7} next", f"--password {REDACTED} {REDACTED} next"),
        (
            f'--password "{SHORT_6}"token: {SHORT_7}',
            f'--password "{REDACTED}"{REDACTED} {REDACTED}',
        ),
        (f"AUTH PLAIN {SMTP_PLAIN},token: {SHORT_7}", f"AUTH PLAIN {REDACTED} {REDACTED}"),
        (f"Bearer {SHORT_6},api_key: {SHORT_7} next", f"Bearer {REDACTED}: {REDACTED} next"),
        (f"sh: mysql -p{SHORT_6}: command not found", f"sh: mysql -p{REDACTED} command not found"),
        # A string that was never closed, so that the next key's quote closes it.
        (
            f'password="{SHORT_6}, "token":"{SHORT_7}"',
            f'password="{REDACTED}"{REDACTED}":"{REDACTED}"',
        ),
        (
            f'Bearer "{SHORT_6}, "api_key": "{SHORT_7}"',
            f'Bearer "{REDACTED}"{REDACTED}": "{REDACTED}"',
        ),
        (
            f"PASSWORD '{SHORT_6}, 'token':'{SHORT_7}'",
            f"PASSWORD '{REDACTED}'{REDACTED}':'{REDACTED}'",
        ),
        # A scheme word with nothing after it is not a value.
        ("authorization=Bearer ", "authorization=Bearer "),
        # A comparison is not a pair, and what follows it may be one.
        (f"x!=token: {SHORT_6}", f"x!=token: {REDACTED}"),
        (f"mode===session_id: {SHORT_6}", f"mode===session_id: {REDACTED}"),
        (f"count>=password: {SHORT_6}", f"count>=password: {REDACTED}"),
        # A cookie attribute is kept only while its value could not hold a pair.
        (
            f"Set-Cookie: sid={SHORT_6}; Path=/ api_key:{SHORT_7}",
            f"Set-Cookie: sid={REDACTED}; {REDACTED}",
        ),
        (
            f"Set-Cookie: sid={SHORT_6}; Path=/; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Secure",
            f"Set-Cookie: sid={REDACTED}; Path=/; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Secure",
        ),
    ],
)
def test_the_pair_after_a_value_is_read_as_a_pair(line: str, expected: str) -> None:
    out = Redactor().redact(line)
    assert out == expected and Redactor().redact(out) == out


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # A subshell, a group or a negation between a shell operator and the next tool.
        (
            f"mysql -p{SHORT_6}&&({CURL} -u a:{SHORT_7} h)",
            f"mysql -p{REDACTED}&&({CURL} -u a:{REDACTED} h)",
        ),
        (
            f"redis-cli -a {SHORT_6};$({CURL} -u a:{SHORT_7} h)",
            f"redis-cli -a {REDACTED};$({CURL} -u a:{REDACTED} h)",
        ),
        (
            f"mysql -p{SHORT_6}&&!{CURL} -u a:{SHORT_7}",
            f"mysql -p{REDACTED}&&!{CURL} -u a:{REDACTED}",
        ),
        # A name that is a path, and one that is a secret only if its value looks like one.
        (
            f'{{"Name":"/prod/db/password","Value":"{SHORT_6}"}}',
            f'{{"Name":"/prod/db/password","Value":"{REDACTED}"}}',
        ),
        (f"- name: TLS_KEY\n  value: {LONG_TOKEN}", f"- name: TLS_KEY\n  value: {REDACTED}"),
        (
            f'{{"value": "{LONG_TOKEN}", "name": "TLS_KEY"}}',
            f'{{"value": "{REDACTED}", "name": "TLS_KEY"}}',
        ),
        ("- name: SORT_KEY\n  value: created_at", "- name: SORT_KEY\n  value: created_at"),
        (
            '{"name": "/var/log/app.log", "value": "rotated"}',
            '{"name": "/var/log/app.log", "value": "rotated"}',
        ),
        # MySQL's statement for another account's password.
        (f"SET PASSWORD FOR 'app'@'%' = '{SHORT_6}'", f"SET PASSWORD FOR 'app'@'%' = '{REDACTED}'"),
        (f"set password for app='{SHORT_6}'", f"set password for app='{REDACTED}'"),
        ("password for the user 'bob' is wrong", "password for the user 'bob' is wrong"),
    ],
)
def test_more_smaller_shapes_are_read(line: str, expected: str) -> None:
    out = Redactor().redact(line)
    assert out == expected and Redactor().redact(out) == out


@pytest.mark.parametrize("lead", ["password=", "Bearer ", "--password ", "PASSWORD "])
def test_a_long_chain_of_values_that_end_in_keys_is_read_through(lead: str) -> None:
    # Each value names the next. Read by recursion, a chain this long failed, and the whole
    # text was replaced.
    out = Redactor().redact(lead + '"a"token":' * 5000 + f'"{SHORT_6}"')
    assert out.startswith(lead) and SHORT_6 not in out and out.count(REDACTED) > 5000


def test_a_token_cut_by_the_line_limit_is_redacted() -> None:
    cut = clean_text("login token ghp_" + "a" * 36, 30)
    assert cut.endswith(TRUNCATED) and "ghp_" in cut
    assert Redactor().redact(cut) == "login token [redacted]" + TRUNCATED


def test_only_the_token_against_the_cut_is_redacted() -> None:
    redactor = Redactor()
    assert redactor.redact("a b cdef" + TRUNCATED + "\nnext line") == (
        "a b [redacted]" + TRUNCATED + "\nnext line"
    )
    assert redactor.redact("nothing cut here") == "nothing cut here"
    once = redactor.redact('password="x' + TRUNCATED)
    assert redactor.redact(once) == once and "x" + TRUNCATED not in once


def test_the_marker_inside_a_line_is_only_text() -> None:
    redactor = Redactor()
    text = "a b cdef" + TRUNCATED + " more text"
    assert redactor.redact(text) == text
    assert redactor.redact("cdef" + TRUNCATED + "\n" + "gh" + TRUNCATED) == (
        "[redacted]" + TRUNCATED + "\n[redacted]" + TRUNCATED
    )


def test_cut_lines_reach_the_fixed_point_in_one_call() -> None:
    rng = random.Random(7)  # noqa: S311 -- reproducible test data, not security
    redactor = Redactor()
    atoms = [
        TRUNCATED,
        REDACTED,
        " ",
        "\n",
        "\t",
        '"',
        "'",
        "=",
        ":",
        "password",
        "token",
        "abc",
        "ghp_" + "a" * 36,
        "https://u:p@h",
        "[",
        "]",
        "\u2026",
        "x",
    ]
    changed = []
    for _ in range(50_000):
        text = "".join(rng.choice(atoms) for _ in range(rng.randint(1, 12)))
        once = redactor.redact(text)
        if redactor.redact(once) != once:
            changed.append(text)
    assert changed == []


def test_the_glued_value_waits_for_the_other_rules_to_settle() -> None:
    # Some values are read only on a second run of the rules, once a marker stands in them. The
    # value glued to an open tag must not take the key's word before that second run reads it.
    for line, secret in (
        (f"ERROR <password>the key: {PASSWORD}|{{access_token={SHORT_6}", PASSWORD),
        (f"ERROR <password>token key = {PASSWORD}|=api_key={SHORT_6}", PASSWORD),
    ):
        redacted = Redactor().redact(line)
        assert secret not in redacted and SHORT_6 not in redacted
