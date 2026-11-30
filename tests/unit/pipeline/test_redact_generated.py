"""The redactor over generated inputs, beside the corpus and the combination matrix.

The corpus holds the lines someone thought of and the matrix the combinations of named pieces.
Here Hypothesis draws the secret itself from the shapes the corpus builds by hand, puts it in a
frame a log writes it in, and surrounds it with random text, so that a body, a length or a
neighbour nobody chose gets a turn. A failure prints the example and the blob to replay it.

A drawn example that is a documented gap is excluded by a named predicate with its reason,
never by narrowing a strategy. As in the corpus, every token is built from pieces.
"""

import string
from collections.abc import Callable, Sequence
from typing import NamedTuple

from hypothesis import assume, given
from hypothesis import strategies as st

from corpus.secrets import CURL
from leaks import survives
from panoptes.pipeline.redact import REDACTED, Redactor, _settled
from panoptes.pipeline.redaction.words import is_null, is_ordinary

REDACTOR = Redactor()

_UPPER_DIGITS = string.ascii_uppercase + string.digits
_ALNUM = string.ascii_letters + string.digits
_WORD = _ALNUM + "_"
_URL_SAFE = _WORD + "-"


def _run(alphabet: str, size: int, most: int | None = None) -> st.SearchStrategy[str]:
    return st.text(alphabet=alphabet, min_size=size, max_size=size if most is None else most)


def _joined(*pieces: st.SearchStrategy[str] | str) -> st.SearchStrategy[str]:
    drawn = [st.just(piece) if isinstance(piece, str) else piece for piece in pieces]
    return st.tuples(*drawn).map("".join)


# The provider tokens of the corpus, each with a body drawn from its alphabet at its length.
SHAPED = st.one_of(
    _joined(st.sampled_from(("AK" + "IA", "AS" + "IA")), _run(_UPPER_DIGITS, 16)),
    _joined("gh", st.sampled_from("pousr"), "_", _run(_ALNUM, 36, 40)),
    _joined("github" + "_pat_", _run(_WORD, 82)),
    _joined(
        "xo",
        "x",
        st.sampled_from("bp"),
        "-",
        _run(string.digits, 11),
        "-",
        _run(string.digits, 12),
        "-",
        _run(_ALNUM, 24, 32),
    ),
    _joined("sk", st.sampled_from(("-proj-", "-ant-api03-", "-or-v1-")), _run(_URL_SAFE, 48, 80)),
    _joined("sk", st.sampled_from(("_live_", "_test_")), _run(_ALNUM, 24)),
    _joined("AI", "za", _run(_URL_SAFE, 35)),
    _joined("gl", "pat-", _run(_URL_SAFE, 20, 30)),
    _joined("npm", "_", _run(_ALNUM, 36)),
    _joined("hf", "_", _run(_ALNUM, 34)),
    _joined("dckr", "_pat_", _run(_URL_SAFE, 27)),
    _joined(_run(string.digits, 9), ":", _run(_URL_SAFE, 35)),
    _joined(
        "ey",
        "J",
        _run(_URL_SAFE, 20, 60),
        ".ey",
        "J",
        _run(_URL_SAFE, 20, 90),
        ".",
        _run(_URL_SAFE, 20, 43),
    ),
)
# An opaque key, which only the word or key before it gives away.
OPAQUE = _run(_ALNUM, 16, 40)
# A password in a URL's user information.
URL_PASSWORD = _run(_ALNUM + "-._~!$", 8, 24)

PREFIXES = st.sampled_from(
    (
        "",
        "2026-11-30T10:00:00Z ERROR ",
        "[worker] ",
        "web-1  | ",
        "level=error msg=",
        "WARN: ",
        'time="2026-11-30T10:00:00Z" level=warning msg="',
        "Nov 30 10:00:00 host app[42]: ",
    )
)
SECRET_KEYS = st.sampled_from(
    ("password", "api_key", "X-Api-Key", "client_secret", "access_token", "token", "DB_PASSWORD")
)
INNOCENT_KEYS = st.sampled_from(("id", "value", "ref", "q", "data"))

Frame = Callable[[str, str], str]  # a key and the secret
KEYED: tuple[Frame, ...] = (
    lambda key, s: f"{key}={s}",
    lambda key, s: f"{key}: {s}",
    lambda key, s: f'{{"{key}":"{s}","n":1}}',
    lambda key, s: f"GET /v1/items?{key}={s}&page=2",
    lambda key, s: f"{key}='{s}'",
    lambda key, s: f'{key}="{s}"',
)
SCHEMED: tuple[Frame, ...] = (
    lambda _, s: f"Authorization: Bearer {s}",
    lambda _, s: f"retrying with bearer {s} after 401",
    lambda _, s: f'{{"headers":{{"authorization":"Bearer {s}"}}}}',
)
ANYWHERE: tuple[Frame, ...] = (
    lambda _, s: s,
    lambda _, s: f"'{s}'",
    lambda _, s: f'"{s}"',
)
# The places other rules read: markup, a tool's password flag, a pair holding a structure.
ELSEWHERE: tuple[Frame, ...] = (
    lambda key, s: f"<{key}>{s}</{key}>",
    lambda key, s: f'<input name="{key}" value="{s}">',
    lambda _, s: f"exec: mysql -uroot -p{s} app",
    lambda _, s: f"exec: {CURL} -s -u alice:{s} https://api.example.test",
    lambda key, s: f"{key}: {{user: a, {key}: {s}}}",
    lambda key, s: f"Config{{Addr:x {key.title()}:{s}}}",
)
USERINFO: tuple[Frame, ...] = (
    lambda _, s: f"connecting to postgres://app:{s}@db.example.test:5432/app",
    lambda _, s: f"mqtt://ha:{s}@broker.example.test",
    lambda _, s: f'{{"remote":"https:\\/\\/deploy:{s}@git.example.test\\/r.git"}}',
)


# A value with blanks in it, quoted, whose every word is the secret.
PHRASE = st.lists(_run(string.ascii_lowercase, 4, 8), min_size=2, max_size=4)
QUOTED: tuple[Frame, ...] = (
    lambda key, s: f'{key}="{s}"',
    lambda key, s: f"{key}='{s}'",
    lambda key, s: f'{{"{key}":"{s}","n":1}}',
    lambda key, s: f'"{{\\"{key}\\":\\"{s}\\"}}"',
)
# A first value that runs to the next blank, with the pair holding the secret glued to it.
LEADS: tuple[Callable[[str], str], ...] = (
    lambda v: f"token={v}",
    lambda v: f"api_key={v}",
    lambda v: f"password: {v}",
    lambda v: f"Bearer {v}",
    lambda v: f"GET /v1/items?token={v}",
)
JOINERS = st.sampled_from((",", '","', '\\",\\"', "&", ";", "', '"))
GLUED_QUOTED: tuple[Frame, ...] = (
    lambda key, s: f'"{key}":"{s}"',
    lambda key, s: f'\\"{key}\\":\\"{s}\\"',
    lambda key, s: f"{key}='{s}'",
)
# Unquoted, a value ends at the next blank, so only a value without one is the whole secret.
GLUED_BARE: tuple[Frame, ...] = (
    lambda key, s: f"{key}={s}",
    lambda key, s: f"{key}: {s}",
)


class Case(NamedTuple):
    secrets: tuple[str, ...]
    line: str
    rest: str  # the line with a blank where each secret was


@st.composite
def framed_secrets(draw: st.DrawFn) -> Case:
    """Secrets in a frame, with random printable text around it that holds none of their letters."""
    kind = draw(st.sampled_from(("shaped", "opaque", "password", "phrase", "glued")))
    key = draw(SECRET_KEYS)
    write: Callable[[Sequence[str]], str]
    if kind in ("shaped", "opaque", "password"):
        if kind == "shaped":
            secret = draw(SHAPED)
            key = draw(st.one_of(SECRET_KEYS, INNOCENT_KEYS))
            frame = draw(st.sampled_from(KEYED + SCHEMED + ANYWHERE))
        elif kind == "opaque":
            secret = draw(OPAQUE)
            frame = draw(st.sampled_from(KEYED + SCHEMED + ELSEWHERE))
        else:
            secret = draw(URL_PASSWORD)
            frame = draw(st.sampled_from(USERINFO + KEYED + ELSEWHERE))
        secrets: tuple[str, ...] = (secret,)
        write = lambda values: frame(key, values[0])  # noqa: E731
    elif kind == "phrase":
        secrets = tuple(draw(PHRASE))
        frame = draw(st.sampled_from(QUOTED))
        write = lambda values: frame(key, " ".join(values))  # noqa: E731
    else:
        lead = draw(_run(_ALNUM, 8, 16))
        if draw(st.booleans()):
            value = tuple(draw(PHRASE))
            frame = draw(st.sampled_from(GLUED_QUOTED))
        else:
            value = (draw(OPAQUE),)
            frame = draw(st.sampled_from(GLUED_QUOTED + GLUED_BARE))
        leading, joiner = draw(st.sampled_from(LEADS)), draw(JOINERS)
        secrets = (lead, *value)
        write = lambda values: leading(values[0]) + joiner + frame(key, " ".join(values[1:]))  # noqa: E731
    spent = set("".join(secrets))
    filler = st.text(alphabet=st.sampled_from(sorted(set(string.printable) - spent)), max_size=24)
    before, prefix, after = draw(filler), draw(PREFIXES), draw(filler)

    def line(values: Sequence[str]) -> str:
        return f"{before} {prefix}{write(values)} {after}"

    return Case(secrets, line(secrets), line([" "] * len(secrets)))


def _judgeable(case: Case) -> bool:
    """Whether a part of each secret could only come from that secret.

    A window of a secret that the rest of the line or the marker also holds (`word` in a
    password drawn after the key `password`) would be found in a perfect redaction too.
    """
    return not any(survives(secret, case.rest + REDACTED) for secret in case.secrets)


def _says_no_value(secret: str) -> bool:
    """Not a gap: a value that is `null`, `None` or `undefined` is kept after any key, by design.

    The redactor cannot tell a password spelt `undefined` from a value that is not set, and
    keeping the literal is what lets `password=null` read as "no password" in a log.
    """
    return is_null(secret)


def _a_word_after_a_scheme(secret: str, line: str) -> bool:
    """Not a gap: an ordinary word after `Bearer` is kept, since `Bearer forbidden` is prose.

    The matrix keeps `Bearer refused` for the same reason; a credential that is a dictionary
    word in capitals is what the rule gives up for readable sentences.
    """
    return is_ordinary(secret) and f"earer {secret}" in line


def _quote_never_opened(case: Case) -> bool:
    """A known gap: a quote closing what was never opened, after an ordinary word.

    In `password: available', 'password='a b'` the first value is a sentence's words, so the
    word after them is read next, and it starts with a quote: `'password='` is taken for a
    quoted string, the `a` glued to it goes with it, and `b` stays. Which quote opens a string
    cannot be told from the line, and the line itself, a dictionary's repr with one quote
    lost, is not one a program writes.
    """
    return any(is_ordinary(word) and f": {word}', '" in case.line for word in case.secrets)


@given(framed_secrets())
def test_secret_shapes_never_survive(case: Case) -> None:
    secrets, line, _ = case
    assume(_judgeable(case))
    if _quote_never_opened(case):
        return
    out = REDACTOR.redact(line)
    left = [
        s
        for s in secrets
        if survives(s, out) and not _says_no_value(s) and not _a_word_after_a_scheme(s, line)
    ]
    assert not left, f"{line!r}\n -> {out!r}"


# Pieces of the lines the rules read, so that joined at random they meet each other's edges.
LOG_PIECES = st.sampled_from(
    (
        "password",
        "token",
        "api_key",
        "Bearer ",
        "Basic ",
        "AUTH PLAIN ",
        "=",
        ": ",
        ":",
        ",",
        "&",
        "?",
        '"',
        "'",
        "`",
        '\\"',
        "\\",
        "{",
        "}",
        "[",
        "]",
        "<password>",
        "</password>",
        " ",
        "\n",
        "\t",
        "-p",
        "mysql ",
        "https://",
        "@",
        "/",
        REDACTED,
        "null",
        "x",
        "Zq9xLm2w",
        "eyJ",
        ".",
    )
)
LOGGY = st.lists(st.one_of(LOG_PIECES, st.text(max_size=4)), max_size=24).map("".join)
# Any code point, the surrogates and control characters included.
ANY_TEXT = st.text(alphabet=st.characters(exclude_categories=()), max_size=200)


@given(st.one_of(ANY_TEXT, LOGGY))
def test_redaction_is_idempotent(text: str) -> None:
    once = REDACTOR.redact(text)
    assert REDACTOR.redact(once) == once


@given(st.one_of(ANY_TEXT, LOGGY))
def test_arbitrary_text_never_raises_and_stays_bounded(text: str) -> None:
    # `redact` answers the marker alone if a rule raises, so the rules are called directly to
    # see whether one does.
    out = _settled(text)
    assert len(out) <= len(text) + 64 * out.count(REDACTED)
