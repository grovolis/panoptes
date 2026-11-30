"""Strip secrets from log text before anything is stored, shown or sent.

This is the stage that keeps a credential in a log line out of the database, the interface,
notifications and the model provider, so it errs towards redacting: a lost word costs a little
detail, a missed secret is a leak. Its input is untrusted, so it never raises, and if anything
fails while redacting, the whole text is replaced: nothing unredacted leaves this module.

The rules live in `panoptes.pipeline.redaction`, one kind of secret to a module, and run here
in a fixed order. Each replaces what it finds with the marker, and every later rule reads a
marker as part of a secret value and never as something to redact again. The rules run again
until a run changes nothing, so one call always returns a fixed point. The model, in the order
it is applied:

1. Secrets recognisable on their own go wherever they are: private key blocks, provider
   tokens, webhook paths, and the credentials of a URL.
2. On a command line, the password flags of a few named tools go, each within its own
   command, which a shell operator ends with or without blanks around it.
3. In XML and HTML, the text of an element with a sensitive name goes, to the end of the text
   if the element is never closed and its tag leads onto the lines after it, and the `value` of
   a tag whose `name`, `key` or `id` is sensitive. On one line, an element never closed loses
   only what is glued to its tag, and that rule runs after all the others (7).
4. After `Bearer`, `Basic` or SMTP `AUTH`, the next word is the credential, unless it is an
   ordinary word; after `PASSWORD` or `IDENTIFIED BY` in SQL, the quoted string is.
5. After a flag or a word with a sensitive name, the value or the long token that follows goes.
6. In a pair, the class of the key decides. A secret key (`password`, `api_key`) always loses
   its value. A prose key (`token`, `session`, `auth`) keeps the ordinary words that follow it
   in a sentence, and loses its value everywhere else. A `value` named by the `name` beside
   it (`{"name": "DB_PASSWORD", "value": …}`) is the value of that name. A value that is an
   object, a list or a YAML block loses every scalar in it. A secret key that ends its line
   heads a YAML block wherever it stands on the line, since the first line of a real event
   starts with the logger's own prefix, and so does a token name (`refresh_token`, a cookie
   header), though a bare prose word (`could not read token:`) ends a sentence instead.
7. Last, the value glued to a sensitive tag left open on its line. It runs only once every
   other rule has settled, and adds markers to what they left, so nothing they read or redact
   is lost; then the others run again over what it added.

Around these rules, two more. A secret the hub holds itself (a provider key, a token, a channel's
address, its password), given as `literals`, goes first wherever it appears, whatever its shape,
and the parts of an address's path and query that look like tokens, `token_literals`, as whole
tokens; the runner and the logs view pass them, and a pure use passes none. And once the rules have settled, a word holding `%3D`,
`%3A` or `%26` is read decoded once, and replaced by that redacted form when it loses something
there, since a URL-encoded body or query hides its pairs and credentials from the rules above.

A value or a credential that is not quoted runs to the next white space, whatever punctuation
it holds or starts with: `password=x,user=y` loses both, because a password may hold a comma.

The only values ever kept after a sensitive key are the ones that say there is no value
(`null`, `None`, empty quotes), a small count after a plural key (`tokens=9`), and the marker,
and those only where nothing but a closing mark or the next pair of a structure follows.
A kept value takes up only itself: the pair glued to it (`"password":null,"token":"x"`) is
read as a pair. And no rule reads past a pair without reading it: where a value that ran to
the next blank ends in a key and its separator (`password=x,token: y`), in a key with a blank
before its separator (`x,token = y`), or in a word that announces a value of its own (a scheme
word, `x,Bearer y`, or a sensitive flag), the value after it goes too. What is read there
never swallows a word that begins a reading of its own (a tool's next password flag, a scheme
word, a sensitive flag, `AUTH`, a key before its separator): the rule for that word reads it
and its value, so the value is not left behind.
No value is kept because of how it looks: shape is only ever a reason to redact (a provider
token, a long token after a sensitive word, a random-looking value after a bare `key`). And no
rule declines a secret because of the character that follows it.

Every pattern is linear in the length of the text: a repetition over a run of characters
starts only where a lookbehind that keeps out every character of the run says a token starts,
or is driven by a scan that moves past what it has read, and it is possessive or bounded.
Anything that folds case is ASCII-only. A change that adds a rule needs a pathological-input
case in the tests (the rule's own start repeated, joined by each character that its run can
hold) and a row in the generated matrix.

A line cut at the length limit ends in the truncation marker, and a secret cut there no longer
has the shape a rule knows it by. So the token right before a marker that ends a line is redacted
whatever it looks like, unless it already ends in one; the marker anywhere else is only text.

Extra patterns come from the user and are trusted for what they match, not for how they match.
They run after the built-in rules, on the text between markers, so they cannot rewrite one, and
an empty match changes nothing. Python's regular expressions have no time limit, so a pattern
that backtracks catastrophically (`(a+)+$`) can stall a run; nothing here can detect that, and
whoever writes one has to avoid nested repetition.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from urllib.parse import unquote

from panoptes.pipeline.normalise import TRUNCATED
from panoptes.pipeline.redaction.commands import redact_flags, redact_tool_flags
from panoptes.pipeline.redaction.markup import redact_glued_values, redact_markup
from panoptes.pipeline.redaction.pairs import redact_pairs
from panoptes.pipeline.redaction.schemes import (
    redact_schemes,
    redact_smtp_auth,
    redact_sql_passwords,
    redact_word_then_token,
)
from panoptes.pipeline.redaction.shapes import (
    redact_bare_userinfo,
    redact_private_keys,
    redact_tokens,
    redact_url_userinfo,
    redact_webhooks,
)
from panoptes.pipeline.redaction.text import REDACTED

__all__ = ["REDACTED", "Redactor"]

# The order matters where rules meet. Shapes go first, so that every later rule sees a marker
# where a token was. Scheme words go before pairs, so that `Authorization: Bearer x` keeps its
# scheme, and pairs go after them, since a key's value may hold anything the rules before it
# redact. The value glued to an open tag on one line goes last of all, in `_LAST`, so that it
# only adds to what every other rule has read and redacted.
_RULES = (
    redact_private_keys,
    redact_tokens,
    redact_webhooks,
    redact_url_userinfo,
    redact_bare_userinfo,
    redact_tool_flags,
    redact_markup,
    redact_smtp_auth,
    redact_sql_passwords,
    redact_schemes,
    redact_flags,
    redact_word_then_token,
    redact_pairs,
)

# Run only once the rules above have settled: some values are read on their second run, once a
# marker stands in them, and a glued value taken earlier would swallow the key that reads them.
_LAST = (redact_glued_values,)


# How many times the rules may run over one text. A run that changes nothing ends the work.
_MAX_PASSES = 8


def _settle(text: str, rules: tuple[Callable[[str], str], ...]) -> str | None:
    """Run `rules` until a run changes nothing, or return None if the text never settles."""
    for _ in range(_MAX_PASSES):
        once = text
        for rule in rules:
            once = rule(once)
        if once == text:
            return text
        text = once
    return None


def _built_in(text: str) -> str:
    """Run the rules until a run changes nothing, so that what is returned is a fixed point.

    One run is nearly always enough: the rules are written so that each reads what the others
    leave as they left it. The second run is what proves it for this text, and it catches the
    rare input where a rule late in the order uncovers something for an earlier one (a marker
    that closes a tag which had been cut short, say). The rules in `_LAST` run only on text the
    others have settled, and then the others run again over what they added. Every run replaces
    text with markers and never the reverse, so the runs converge; text still changing after the
    last one is replaced whole rather than returned in a state that another call would alter.
    """
    for _ in range(_MAX_PASSES):
        settled = _settle(text, _RULES)
        if settled is None:
            return REDACTED
        last = settled
        for rule in _LAST:
            last = rule(last)
        if last == settled:
            return settled
        text = last
    return REDACTED


def _cut_tokens(text: str) -> str:
    """Redact the token before each marker that ends a line, which is where cleaning puts one."""
    if TRUNCATED not in text:
        return text
    parts = text.split(TRUNCATED)
    for i, head in enumerate(parts[:-1]):
        # A marker with more of the line after it is text that happens to read like one.
        if parts[i + 1][:1] not in ("", "\n"):
            continue
        start = len(head)
        while start > 0 and not head[start - 1].isspace():
            start -= 1
        token = head[start:]
        if token and not token.endswith(REDACTED):
            parts[i] = head[:start] + REDACTED
    return TRUNCATED.join(parts)


def _settled(text: str) -> str:
    """The built-in rules and the cut tokens, until neither changes anything.

    Redacting a cut token can change what a rule sees on the line, so the rules run again
    afterwards; text still changing after the last run is replaced whole, as in `_built_in`.
    """
    text = _built_in(text)
    for _ in range(_MAX_PASSES):
        cut = _cut_tokens(text)
        if cut == text:
            return text
        text = _built_in(cut)
    return REDACTED


# A word holding one of these escapes is read again decoded once: `password%3Dx`,
# `Authorization%3A%20Bearer%20x` and `a%3D1%26token%3Dx` are pairs and credentials as logged in a
# URL-encoded body or query.
_ENCODED = ("%3d", "%3a", "%26")
_WORDS = re.compile(r"(\s+)")


def _decoded(text: str) -> str:
    """Each word with an escape that hides a pair or a credential, decoded and redacted.

    Only a word whose decoded form loses something is replaced, and by that redacted form, so
    nothing else changes. One level of encoding is read; a word encoded twice is left as it is.
    """
    lowered = text.lower()
    if not any(escape in lowered for escape in _ENCODED):
        return text
    parts = _WORDS.split(text)
    for i in range(0, len(parts), 2):
        word = parts[i]
        if not any(escape in word.lower() for escape in _ENCODED):
            continue
        decoded = unquote(word, errors="replace")
        redacted = _settled(decoded)
        if redacted != decoded:
            parts[i] = redacted
    return "".join(parts)


# A secret the hub holds is redacted wherever it appears, whatever its shape. Shorter ones would
# take ordinary words with them.
MIN_LITERAL = 12


def _literal_pattern(literals: Iterable[str], *, whole_tokens: bool) -> re.Pattern[str] | None:
    kept = sorted({value for value in literals if len(value) >= MIN_LITERAL}, key=len, reverse=True)
    if not kept:
        return None
    alternatives = "|".join(re.escape(value) for value in kept)
    if whole_tokens:
        return re.compile(rf"(?<![A-Za-z0-9])(?:{alternatives})(?![A-Za-z0-9])")
    return re.compile(alternatives)


def _whole(found: re.Match[str]) -> str:
    return REDACTED if found.group(0) else ""


class Redactor:
    def __init__(
        self,
        extra_patterns: Sequence[str] = (),
        literals: Iterable[str] = (),
        token_literals: Iterable[str] = (),
    ) -> None:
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
        # The secrets the hub itself holds, which a log can print in any form, glued to anything,
        # and the token-like parts of its addresses, which go only as whole tokens.
        self._literals = _literal_pattern(literals, whole_tokens=False)
        self._token_literals = _literal_pattern(token_literals, whole_tokens=True)

    def redact(self, text: str) -> str:
        try:
            for held in (self._literals, self._token_literals):
                if held is not None:
                    text = held.sub(REDACTED, text)
            text = _settled(text)
            decoded = _decoded(text)
            if decoded != text:
                text = _settled(decoded)
            for pattern in self._extra:
                text = REDACTED.join(pattern.sub(_whole, part) for part in text.split(REDACTED))
        except Exception:
            # Fail closed: a bug or a hostile pattern must not let the text out unredacted.
            return REDACTED
        return text
