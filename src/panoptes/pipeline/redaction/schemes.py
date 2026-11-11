"""A credential announced by the word before it: `Bearer`, `Basic`, SMTP `AUTH`, `token <long>`.

After a scheme word the next token is the credential, whole, up to the next blank, quote or
closing bracket, whatever characters it holds. Words that only describe a credential (`Bearer
token …`, `basic authentication …`) are stepped over; an ordinary word ends the phrase with
nothing redacted. A separator is never taken for a credential: in `bearer = x` the word is the
key of a pair, and the value after the separator goes.
"""

import re

from panoptes.pipeline.redaction.text import (
    BLANK,
    BLANKS,
    MARKER,
    REDACTED,
    WORD,
    Edit,
    apply,
    end_of,
    is_marked,
    lower_ascii,
    plain,
    quote_at,
    skip_blanks,
    sub_declining,
)
from panoptes.pipeline.redaction.values import (
    Redaction,
    and_what_it_names,
    delimited_value,
    flag_keeps,
    is_flag,
    one_value,
    quoted_value,
)
from panoptes.pipeline.redaction.words import (
    CHALLENGE_PARAMETERS,
    IF_RANDOM,
    NOT_SENSITIVE,
    SASL_MECHANISMS,
    SCHEME_DESCRIPTORS,
    SECRET,
    classify,
    is_ordinary,
    looks_random,
)

# The word, where a blank, a colon or an equals sign follows it: `Bearer x`, `Bearer: x`.
_SCHEME = re.compile(rf"(?<![\w-])(?:bearer|basic)(?=[{BLANKS}:=])", re.IGNORECASE | re.ASCII)
# A credential runs to the next white space, whatever punctuation it holds, as a bare value
# does after a key: the pair rule reads the same text the same way, so the two agree on a
# second pass about what the first one redacted.
_CREDENTIAL = WORD
# After a scheme word a comparison counts as a separator too: `Basic == x` still names `x`.
_SEPARATOR = re.compile(rf"{BLANK}*+(?:=>|:=|={{1,3}}+|:(?![:/])){BLANK}*+")
# A separator at the very end of a credential: `api_key:`, `password:=`, `access_token=`.
_ATTACHED_SEPARATOR = re.compile(r":=$|[:=]$")
_LAST_WORD = re.compile(r"[^A-Za-z]")
# A name and a separator at the start of a quoted string.
_SEPARATOR_INSIDE = re.compile(r"[A-Za-z_][\w.-]{0,63}[:=]", re.ASCII)
# A separator inside a credential with a container directly after it: `name={"a": "b"}`.
_BEFORE_OPENER = re.compile(rf"[=:](?=[{{\[])(?!{MARKER})")
# An ordinary word that the pair rule has read as a key, with its value already redacted.
_REDACTED_PAIR = re.compile(rf"[A-Za-z]++[:=](?:{MARKER})++", re.ASCII)
# The value of an `Authorization` key belongs to the pair rule, which keeps the scheme word and
# knows where the header ends (the line, or the quote it stands in).
_AFTER_AUTHORIZATION = re.compile(
    rf"authori[sz]ation(?:\\?[\"'])?{BLANK}*+[:=]{BLANK}*+(?:\\?[\"'])?\Z", re.IGNORECASE | re.ASCII
)
_CHALLENGE = re.compile(r"([A-Za-z_]++)=[\"']", re.ASCII)


def _names_a_credential(token: str) -> bool:
    """Whether a token ends in a word that announces a credential: `password=Bearer`."""
    return lower_ascii(_LAST_WORD.split(token)[-1]) in SCHEME_DESCRIPTORS


def _flag_before_its_value(text: str, token: str, end: int) -> bool:
    """Whether a token is a sensitive flag with a value after it that the flag rule redacts.

    Not when that value is itself a sensitive name: its own value comes after it, and the rule
    that reads the name reads that value with it.
    """
    if not is_flag(token):
        return False
    after = skip_blanks(text, end)
    if after == end or after >= len(text) or text[after] == "\n":
        return False
    following = text[after : end_of(_CREDENTIAL, text, after)]
    return (
        _SEPARATOR.match(text, end) is None
        and not flag_keeps(token, following)
        and not _has_a_value_of_its_own(text, following, after + len(following))
    )


def _has_a_value_of_its_own(text: str, token: str, end: int) -> bool:
    """Whether a sensitive name is followed by its own value, which the rule for it reads: after
    a separator (`api_key=> x`, `authorization : x`) or as the next word (`api_key x`)."""
    if classify(token).kind == NOT_SENSITIVE:
        return False
    if token.endswith(("=", ":", "=>")) or _SEPARATOR.match(text, end) is not None:
        return True
    after = skip_blanks(text, end)
    following = text[after : end_of(_CREDENTIAL, text, after)]
    return after > end and bool(following) and not is_ordinary(plain(following))


def _credential(text: str, start: int, end: int) -> tuple[int, list[Edit], bool]:
    """Redact the credential `text[start:end]`, and the value after it if a separator follows.

    The credential may itself be the name of a pair (`Bearer api_key: x`). It still goes, since
    nothing tells a name from a secret here, and so does the value. Also returns whether what
    was redacted ends in a scheme word, in which case the token after it is a credential too.
    """
    if is_marked(text[start:end]):
        # Already redacted, here or by a rule before this one: what follows it was read then,
        # and reading it again would make a second pass differ from the first.
        return end, [], False
    value_at = -1
    opener = _BEFORE_OPENER.search(text, start, end)
    attached = _ATTACHED_SEPARATOR.search(text, start, end)
    if opener is not None:
        # `name={…` or `name=[…`: the container is read whole, to its close, across lines.
        end, value_at = opener.start(), opener.end()
    elif attached is not None and attached.group() != "=":
        # The separator stays, so that what is left reads the same on a second pass.
        end = attached.start()
        value_at = skip_blanks(text, attached.end())
    elif attached is not None:
        # A lone `=` at the end is base64 padding or the separator of `name= value`, and
        # nothing tells which: the padding goes with the credential, and the word after it
        # goes too unless it is an ordinary one.
        after = skip_blanks(text, end)
        word = text[after : end_of(WORD, text, after)]
        if after > end and word and not is_ordinary(plain(word)):
            value_at = after
    else:
        separator = _SEPARATOR.match(text, end)
        if separator is not None:
            value_at = separator.end()
    edits = [] if is_marked(text[start:end]) or end == start else [Edit(start, end, REDACTED)]
    if value_at < 0:
        return end, edits, _names_a_credential(text[start:end])
    resume, value = one_value(text, value_at, announce=False)
    named = text[value_at:resume]
    return resume, edits + value, _names_a_credential(named) or is_flag(named)


def _after_scheme(text: str, position: int) -> Redaction:
    """What to redact after a scheme word that ends at `position`, and where to resume."""
    edits: list[Edit] = []
    # The sensitive flag just read as a credential, whose value is the next token: it goes as
    # the flag rule would take it, ordinary word or not.
    flag = ""
    position = skip_blanks(text, position)
    if text.startswith(":", position) and not text.startswith(("::", ":/", ":="), position):
        position = skip_blanks(text, position + 1)
    while position < len(text) and text[position] != "\n":
        quote = quote_at(text, position)
        if quote and _SEPARATOR_INSIDE.match(text, position + len(quote)):
            # A quote before a pair (`Bearer "api_key: x"`): what it holds is read as a pair.
            position += len(quote)
            continue
        delimited = delimited_value(text, position)
        if delimited is not None:
            resume, value = and_what_it_names(text, position, delimited, announce=False)
            return resume, edits + value
        separator = _SEPARATOR.match(text, position)
        if separator is not None:
            # `bearer = x`: the scheme word is the key of a pair. The separator is never part
            # of a credential, and the value after it goes as it would after any such key.
            resume, value = one_value(text, separator.end(), announce=False)
            edits += value
            named = text[separator.end() : resume]
            flag = named if is_flag(named) else ""
            if not flag and not _names_a_credential(named):
                return resume, edits
            position = skip_blanks(text, resume)
            continue
        if text[position] in "=:":
            break
        end = end_of(_CREDENTIAL, text, position)
        token = text[position:end]
        word = plain(token)
        challenge = _CHALLENGE.match(token)
        if challenge is not None and lower_ascii(challenge.group(1)) in CHALLENGE_PARAMETERS:
            return end, edits
        if flag:
            if flag_keeps(flag, token):
                return end, edits
            if _has_a_value_of_its_own(text, token, end):
                return position, edits
        elif lower_ascii(word) in SCHEME_DESCRIPTORS:
            position = skip_blanks(text, end)
            continue
        elif is_ordinary(word) or _REDACTED_PAIR.fullmatch(token):
            return end, edits
        resume, found, more = _credential(text, position, end)
        flag = token if resume == end and is_flag(token) else ""
        more = more or bool(flag)
        edits += found
        if not more:
            return resume, edits
        position = skip_blanks(text, resume)
    return position, edits


def redact_schemes(text: str) -> str:
    edits: list[Edit] = []
    position = 0
    while (found := _SCHEME.search(text, position)) is not None:
        position = found.end()
        if _AFTER_AUTHORIZATION.search(text, max(found.start() - 48, 0), found.start()):
            continue
        resume, found_edits = _after_scheme(text, found.end())
        edits += found_edits
        # Resuming where the phrase ended is what keeps a long run of scheme words linear: a
        # word that was stepped over would only read the same phrase again.
        position = max(resume, found.end())
    return apply(text, edits)


# SMTP authentication with the credentials on the command line. The server's prompts
# (`334 VXNlcm5hbWU6`) carry no secret; a client's reply on a line of its own cannot be told
# from any other base64.
_SMTP_AUTH = re.compile(
    rf"(?<![\w-])AUTH{BLANK}++(?:PLAIN|LOGIN|XOAUTH2|OAUTHBEARER){BLANK}++",
    re.IGNORECASE | re.ASCII,
)


def _ends_in_auth(text: str, start: int, end: int) -> bool:
    """Whether a word ends where another SMTP `AUTH` begins (`;AUTH PLAIN`), read next here."""
    return end - start >= 4 and _SMTP_AUTH.match(text, end - 4) is not None


def redact_smtp_auth(text: str) -> str:
    edits: list[Edit] = []
    position = 0
    while (found := _SMTP_AUTH.search(text, position)) is not None:
        start = position = found.end()
        end = end_of(_CREDENTIAL, text, start)
        token = text[start:end]
        # A list of mechanisms (`250-AUTH PLAIN LOGIN CRAM-MD5`) or a sentence (`auth login
        # failed`) is not a credential.
        word = lower_ascii(plain(token))
        if not token or is_marked(token) or is_ordinary(word):
            continue
        if word.split("-")[0] in SASL_MECHANISMS:
            continue
        # `AUTH PLAIN --password x`: the flag is the flag rule's, which redacts its value. Only a
        # secret flag before a value it never keeps is handed over; anything else is read here.
        if classify(token).kind == SECRET and _flag_before_its_value(text, token, end):
            continue
        position, found_edits = and_what_it_names(
            text, start, (end, [Edit(start, end, REDACTED)]), _ends_in_auth
        )
        edits += found_edits
    return apply(text, edits)


# A password given in a SQL statement, which a database logs when the statement fails:
# `ALTER USER app WITH PASSWORD 'x'`, `CREATE USER app IDENTIFIED BY 'x'`, `SET PASSWORD FOR
# app = 'x'`.
_SQL_PASSWORD = re.compile(
    rf"(?<![\w-])(?:password{BLANK}++for{BLANK}++[^{BLANKS}\n=]{{1,128}}+{BLANK}*+={BLANK}*+"
    rf"|(?:password|identified{BLANK}++(?:with{BLANK}++\w++{BLANK}++)?by){BLANK}++)(?=[\"'])",
    re.IGNORECASE | re.ASCII,
)


def redact_sql_passwords(text: str) -> str:
    edits: list[Edit] = []
    position = 0
    while (found := _SQL_PASSWORD.search(text, position)) is not None:
        position, value = and_what_it_names(text, found.end(), quoted_value(text, found.end()))
        edits += value
    return apply(text, edits)


# A sensitive word, then a blank, then a long token with no separator: `Token <token>`,
# `refresh_token <token> revoked`, `API key <key> is invalid`. The lookbehind keeps out every
# character the word can hold, so that a long dotted run (`a.b.c.…`) is read from its start
# only, not again from after each dot. The token is taken however it ends.
_WORD_THEN_TOKEN = re.compile(
    rf"(?<![\w.-])([A-Za-z][\w.-]*+)({BLANK}++)([A-Za-z0-9._~+/-]{{20,}}+=*+)", re.ASCII
)


def _word_then_token(found: re.Match[str]) -> str | None:
    kind = classify(found.group(1)).kind
    if kind == NOT_SENSITIVE or (kind == IF_RANDOM and not looks_random(found.group(3))):
        return None
    return found.group(1) + found.group(2) + REDACTED


def redact_word_then_token(text: str) -> str:
    return sub_declining(_WORD_THEN_TOKEN, text, _word_then_token)
