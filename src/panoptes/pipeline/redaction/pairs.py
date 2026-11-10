"""A key, a separator and a value: `key=value`, `key: value`, `"key": "value"`, `key => value`.

One scan finds each separator, reads the key before it and classifies it, and reads the value
after a sensitive one by its form: quoted, an object or a list, an `Authorization` or a cookie
header, a YAML block, or bare. What is kept is decided by the key's class and where the pair
sits, never by how the value looks:

- a value that says there is none (`null`, `None`, empty quotes), a marker, and a small number
  after a plural key (`tokens=9`) are always kept;
- a bare value runs to the next white space, whatever punctuation it holds, and it goes;
- with a blank after the separator, the value is the leading run of ordinary words and the
  word after them. After a prose key in a sentence the words are kept and that word goes
  (`token: user x`). Anywhere else the words go too, so that `password: is x` loses `x` and
  not only `is`.

A pair is in a sentence when it is not part of a structure: not inside brackets or braces, not
directly after `{` or `,`, its key not quoted or subscripted, and not a header name.
"""

import re
from dataclasses import dataclass

from panoptes.pipeline.redaction.containers import (
    BLOCK_INDICATOR,
    key_starts_line,
    line_indent,
    redact_block,
    redact_cookies,
)
from panoptes.pipeline.redaction.text import (
    BARE_VALUE,
    BLANK,
    QUOTES,
    REDACTED,
    TO_LINE_END,
    WORD,
    Edit,
    apply,
    end_of,
    is_blank,
    is_marked,
    lower_ascii,
    plain,
    read_quoted,
    skip_blanks,
)
from panoptes.pipeline.redaction.values import Redaction, after_quoted, delimited_value
from panoptes.pipeline.redaction.words import (
    COUNT,
    IF_RANDOM,
    NOT_SENSITIVE,
    PROSE,
    SECRET,
    Key,
    classify,
    is_null,
    is_ordinary,
    looks_random,
)

_SEPARATOR = re.compile(r"[=:]")
_KEY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-[]")
# How far a value that may hold blanks runs: to the quote the pair sits in, to the next `;` of
# a connection string, or to the end of the line.
_UNTIL = {
    '"': re.compile(r'(?:[^"\\\n]|\\.)*+'),
    "'": re.compile(r"(?:[^'\\\n]|\\.)*+"),
    ";": re.compile(r"[^;\n]*+"),
}
# A scheme word before the credential of an `Authorization` header, which is kept: which scheme
# was used can explain a failure.
_HEADER_SCHEME = re.compile(
    r"(?:bearer|basic|digest|token|negotiate|ntlm|bot|apikey|key|oauth|aws4-hmac-sha256|hoba"
    rf"|mutual|sharedkey|ssws){BLANK}+",
    re.IGNORECASE | re.ASCII,
)
_HEADER_NAME = re.compile(r"[A-Za-z0-9]++(?:-[A-Za-z0-9]++)++", re.ASCII)
# What may stand after a kept value without making it another value: closing marks, or the
# separator and key of the next pair in a structure or a query string.
_CLOSING_MARKS = ")]},;&\"'`"
_NEXT_PAIR = re.compile(
    r"[)\]}\"'`]*+[,;&][\"'\\]*+[\w.\-\[\]]++[\"'\\]*+(?:=(?!=)|:(?!:))", re.ASCII
)
# What a `name` or `key` pair names: `"name": "DB_PASSWORD"`, `name: DB_PASSWORD`.
_NAMED = re.compile(rf"{BLANK}*+\\?[\"']?([\w.-]{{1,128}})", re.ASCII)
# The same pair standing directly after a `value` pair, whose value is skipped. Every part is
# bounded, so a text full of `value:` costs a constant for each.
_NAMED_AFTER = re.compile(
    rf"{BLANK}*+(?:\"[^\"\n]{{0,256}}\"|'[^'\n]{{0,256}}'|[^\s,{{}}]{{0,256}})\s{{0,64}},?\s{{0,64}}"
    rf"[\"']?(?:name|key)[\"']?{BLANK}*+[:=]{BLANK}*+[\"']?([\w.-]{{1,128}})",
    re.IGNORECASE | re.ASCII,
)
_NAME_REACH = 256
_NAMED_SECRET = Key(SECRET)
# What may stand between a key and its value: a YAML anchor or tag, or a word with no letter
# or digit in it.
_NOT_A_VALUE = re.compile(r"[&!][\w!.-]*+|[^\w\[\]{}\"'`]++", re.ASCII)
# A separator that stands apart from the word before it: `password = x`, `user : x`.
_SPACED_SEPARATOR = re.compile(rf"{BLANK}++(?:=>|:=|=(?!=)|:(?![:/]))")


@dataclass(frozen=True, slots=True)
class _Pair:
    """A sensitive key that a separator was found after, and where its value starts."""

    text: str
    key: Key
    name: str
    key_start: int
    floor: int  # where the scan that found this key began
    quoted_key: bool
    separator: str
    separator_end: int
    start: int

    @property
    def opener(self) -> str:
        """The character just before an unquoted key, which may be a quote the pair sits in."""
        return self.text[self.key_start - 1] if self.key_start and not self.quoted_key else ""


class _Scan:
    """What one scan of a text carries along: the names it has classified and the depth.

    A log line repeats its keys, and a hostile one repeats a single key a hundred thousand
    times, so each name is classified once per scan. The depth is how many brackets and braces
    are open at a position, counted forward once, and roughly (a bracket inside a quoted string
    counts), which is enough to tell a structure dump from a sentence.
    """

    __slots__ = ("_at", "_depth", "_keys", "_named", "text")

    def __init__(self, text: str) -> None:
        self.text, self._depth, self._at = text, 0, 0
        self._keys: dict[str, Key] = {}
        self._named = (NOT_SENSITIVE, 0)  # the class of the last `name: …`, and where it ended

    def note_name(self, separator_end: int) -> None:
        """Remember what a `name` or `key` pair names, for the `value` pair beside it."""
        named = _NAMED.match(self.text, separator_end)
        if named is not None:
            self._named = (self.classify(named.group(1)).kind, named.end())

    def value_is_named_secret(self, key_start: int, separator_end: int) -> bool:
        """Whether a `value` pair sits beside a `name` pair that names a secret.

        Environment variables are often logged as objects (`{"name": "DB_PASSWORD", "value":
        "x"}`, or the same in YAML), where the key that says what the value is stands in a
        sibling. The name counts if it comes just before, in the same object, or just after.
        """
        kind, named_end = self._named
        text = self.text
        if kind in (SECRET, PROSE) and 0 <= key_start - named_end <= _NAME_REACH:
            between = text[named_end:key_start]
            if "{" not in between and "}" not in between:
                return True
        ahead = text[separator_end : separator_end + _NAME_REACH].lower()
        if "name" not in ahead and "key" not in ahead:
            return False
        after = _NAMED_AFTER.match(text, separator_end)
        return after is not None and self.classify(after.group(1)).kind in (SECRET, PROSE)

    def classify(self, name: str) -> Key:
        key = self._keys.get(name)
        if key is None:
            key = self._keys[name] = classify(name)
        return key

    def depth_at(self, position: int) -> int:
        text, start = self.text, self._at
        opened = text.count("{", start, position) + text.count("[", start, position)
        closed = text.count("}", start, position) + text.count("]", start, position)
        self._depth = max(self._depth + opened - closed, 0)
        self._at = max(position, start)
        return self._depth


def _read_key(text: str, at: int, floor: int) -> tuple[int, int, bool]:
    """Where the key before the separator at `at` starts and ends, and whether it is quoted.

    Read leftwards over blanks, the bracket and quote of a subscript (`config['password']`) or
    a closing quote, and key characters, never below `floor`, so that each character is read
    once in a whole scan.
    """
    end = at
    while end > floor and is_blank(text[end - 1]):
        end -= 1
    if end - 1 > floor and text[end - 1] == "]" and text[end - 2] in QUOTES:
        end -= 1
    quoted = end > floor and text[end - 1] in QUOTES
    if quoted:
        end -= 1
        if end > floor and text[end - 1] == "\\":
            end -= 1
    start = end
    while start > floor and text[start - 1] in _KEY_CHARS:
        start -= 1
    return start, end, quoted


def _read_pair(scan: _Scan, at: int, floor: int) -> tuple[_Pair | None, int]:
    """Read the pair whose separator is at `at`; return it, if sensitive, and the new floor."""
    text = scan.text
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

    key_start, key_end, quoted_key = _read_key(text, at, floor)
    name = text[key_start:key_end]
    key = scan.classify(name)
    role = lower_ascii(name)
    if role in ("name", "key"):
        scan.note_name(separator_end)
    elif role == "value" and scan.value_is_named_secret(key_start, separator_end):
        key = _NAMED_SECRET
    if key.kind == NOT_SENSITIVE:
        return None, separator_end
    start = skip_blanks(text, separator_end)
    pair = _Pair(text, key, name, key_start, floor, quoted_key, separator, separator_end, start)
    return pair, separator_end


def _in_structure(pair: _Pair, scan: _Scan) -> bool:
    """Whether a pair is part of a structure: there, a comma separates it from the next pair."""
    text = pair.text
    if pair.quoted_key or scan.depth_at(pair.key_start):
        return True
    start = pair.key_start
    while start > pair.floor and is_blank(text[start - 1]):
        start -= 1
    return start > 0 and text[start - 1] in "{,"


def _value_end(text: str, start: int, opener: str) -> int:
    """Where a value that may hold blanks ends: at the quote or `;` before it, or the line end."""
    end = end_of(_UNTIL.get(opener, TO_LINE_END), text, start)
    while end > start and is_blank(text[end - 1]):
        end -= 1
    return end


def _sets_cookies(pair: _Pair) -> bool:
    """Whether a cookie key is a `Set-Cookie` header, the only kind that has attributes."""
    return "set" in lower_ascii(pair.name)


def _quoted_value(pair: _Pair, start: int) -> Redaction:
    """A quoted value: a cookie header keeps its names, an `Authorization` header its scheme."""
    text = pair.text
    quoted = read_quoted(text, start)
    if quoted is None:  # pragma: no cover -- only called where a quote opens
        return start, []
    end, trailing = after_quoted(text, quoted.end)
    content_start, content = quoted.content_start, text[quoted.content_start : quoted.content_end]
    if not content or is_marked(content) or is_null(content):
        return end, trailing
    if pair.key.cookie:
        cookies = redact_cookies(content, _sets_cookies(pair))
        return end, [Edit(content_start, quoted.content_end, cookies), *trailing]
    if pair.key.authorization:
        scheme = _HEADER_SCHEME.match(text, content_start, quoted.content_end)
        if scheme is not None:
            content_start = scheme.end()
            if is_marked(text[content_start : quoted.content_end]):
                return end, trailing
    return end, [Edit(content_start, quoted.content_end, REDACTED), *trailing]


def _one_value(pair: _Pair, start: int) -> Redaction | None:
    """The edits for a value that its own syntax delimits, or nothing if it is bare."""
    return delimited_value(pair.text, start, lambda _, at: _quoted_value(pair, at))


def _header_value(pair: _Pair) -> Redaction:
    """An `Authorization` header: the value runs to the end of the line and may hold blanks."""
    text, start = pair.text, pair.start
    end = _value_end(text, start, pair.opener)
    if is_null(text[start:end]):
        return end, []
    scheme = _HEADER_SCHEME.match(text, start, end)
    if scheme is not None:
        start = scheme.end()
    if start == end or is_marked(text[start:end]):
        return end, []
    return end, [Edit(start, end, REDACTED)]


def _cookie_value(pair: _Pair) -> Redaction:
    """A key ending in a cookie word: to the end of the line, each cookie keeping its name."""
    text, start = pair.text, pair.start
    end = _value_end(text, start, pair.opener)
    value = text[start:end]
    if not value or is_null(value):
        return end, []
    return end, [Edit(start, end, redact_cookies(value, _sets_cookies(pair)))]


def _block_value(pair: _Pair, line_end: int, scalar: bool) -> Redaction:
    """A YAML block under the key: a block scalar (`password: |`), a mapping or a list."""
    text = pair.text
    if not scalar and not key_starts_line(text, pair.key_start):
        return line_end, []
    indent = line_indent(text, pair.key_start)
    block_end, block = redact_block(text, line_end + 1, indent, scalar)
    if block_end <= line_end + 1:
        return line_end, []
    return block_end, [Edit(line_end + 1, block_end, block)]


def _starts_a_pair(scan: _Scan, start: int, end: int, words: int, in_sentence: bool) -> bool:
    """Whether a word among the first words of a value is the key of a pair of its own.

    `auth: failed password: x` holds a second pair, which has to be read as one: its key may
    be of another class. Only an ordinary word can be such a key, so that a value is never
    taken for one: a word that names a secret with a colon attached (`password:`), and, after
    the value's first word, any word with a separator after a blank (`user = x`). Outside the
    sentence after a prose key, where `failed:` and `error:` are how sentences go on, a colon
    attached to any ordinary word starts a pair as well.
    """
    text = scan.text
    if text[end - 1] != ":":
        return words > 0 and _SPACED_SEPARATOR.match(text, end) is not None
    name = text[start : end - 1]
    if not is_ordinary(name):
        return False
    return scan.classify(name).kind != NOT_SENSITIVE or (words > 0 and not in_sentence)


def _says_nothing(pair: _Pair, start: int, end: int, null: bool = True) -> bool:
    """Whether the bare value `text[start:end]` is one of the few that are kept.

    That is a marker, a count after a plural key or a word for no value, alone or with only
    closing marks or the next pair of a structure after it (`null}`, `none,"user":"x"}`).
    Anything else glued to it makes it a value like any other.
    """
    text = pair.text
    head_end = end_of(BARE_VALUE, text, start)
    head = text[start:head_end]
    kept = (
        is_marked(head)
        or (null and is_null(head))
        or (pair.key.counts and COUNT.fullmatch(head) is not None)
    )
    rest = text[head_end:end]
    return kept and (not rest.strip(_CLOSING_MARKS) or _NEXT_PAIR.match(rest) is not None)


def _sentence_value(
    pair: _Pair, scan: _Scan, start: int, keep_words: bool, structure: bool
) -> Redaction:
    """A value with a blank before it: the leading ordinary words, then one more word.

    After a prose key in a sentence the words are kept and that word goes. Anywhere else the
    words go with it, unless the whole value is one word that says there is no value. A word
    runs to the next blank, whatever punctuation it holds. In a structure a comma ends the
    value; in a sentence it does not end the sentence.
    """
    text = pair.text
    position = words_end = start
    words, only_null = 0, False
    while position < len(text) and text[position] != "\n":
        delimited = _one_value(pair, position)
        if delimited is not None:
            lead = [Edit(start, words_end, REDACTED)] if words and not keep_words else []
            return delimited[0], lead + delimited[1]
        end = end_of(WORD, text, position)
        token = text[position:end]
        nothing = words == 0 and _says_nothing(pair, position, end)
        if is_marked(token) or (nothing and is_marked(text[position : position + len(REDACTED)])):
            break
        if _starts_a_pair(scan, position, end, words, keep_words):
            break
        following = skip_blanks(text, end)
        if words == 0 and _NOT_A_VALUE.fullmatch(token) and not text.startswith("\n", following):
            # An anchor, a tag or a stray mark before the value (`password: &db x`, `password
            # = = x`): the value is what follows it.
            after = _one_value(pair, following)
            if after is not None:
                return after[0], [Edit(start, end, REDACTED), *after[1]]
            return end_of(WORD, text, following), [
                Edit(start, end_of(WORD, text, following), REDACTED)
            ]
        word = plain(token)
        if not nothing and not is_ordinary(word):
            return end, [Edit(position if keep_words else start, end, REDACTED)]
        # The marks after an ordinary word are not part of it, and stay if the words go.
        words, words_end = words + 1, end if nothing else position + len(word)
        if words == 1:
            only_null = nothing or is_null(word)
        position = following
        # What is glued to the word says whether the value ends here: `null,` in a structure.
        tail = token[end_of(BARE_VALUE, text, position) - position :] if nothing else ""
        comma = any(mark in (tail or token[len(word) :]) for mark in ",;&")
        if position == end or (comma and (structure or (words == 1 and only_null))):
            break
    # The scan resumes at the word that ended the run, which may be the key of the next pair.
    position = max(position, words_end)
    if keep_words or not words or (words == 1 and only_null):
        return position, []
    return position, [Edit(start, words_end, REDACTED)]


def _bare_value(pair: _Pair, scan: _Scan) -> Redaction:
    text, start, key = pair.text, pair.start, pair.key
    if key.authorization:
        scheme = _HEADER_SCHEME.match(text, start)
        if scheme is not None:
            start = scheme.end()
    # In a connection string a value runs to the next `;` and may have blanks.
    in_connection_string = pair.key_start > 0 and text[pair.key_start - 1] == ";"
    end = _value_end(text, start, ";") if in_connection_string else end_of(WORD, text, start)
    value = text[start:end]

    line_end = skip_blanks(text, end)
    if text.startswith("\n", line_end) and (not value or BLOCK_INDICATOR.fullmatch(value)):
        return _block_value(pair, line_end, scalar=bool(value))
    if not value or is_marked(value):
        return end, []
    if key.kind == IF_RANDOM:
        # Not a secret by its name: only a value that looks like one goes, read as far as the
        # punctuation that ends a value in a list or a query string.
        end = end if in_connection_string else end_of(BARE_VALUE, text, start)
        value = text[start:end]
        if value and (REDACTED in value or looks_random(value)) and not is_marked(value):
            return end, [Edit(start, end, REDACTED)]
        return end, []
    if in_connection_string:
        return end, [] if is_null(value) else [Edit(start, end, REDACTED)]
    if is_blank(text[pair.separator_end : pair.separator_end + 1]):
        # Words may follow: the ordinary ones are kept only after a prose key in a sentence.
        if _says_nothing(pair, start, end, null=False):
            return end, []
        structure = _in_structure(pair, scan)
        prose = key.kind == PROSE and not structure and _HEADER_NAME.fullmatch(pair.name) is None
        return _sentence_value(pair, scan, start, prose, structure)
    if _says_nothing(pair, start, end):
        return end, []
    return end, [Edit(start, end, REDACTED)]


def _value_edits(pair: _Pair, scan: _Scan) -> Redaction:
    text, start = pair.text, pair.start
    if start >= len(text):
        return start, []
    delimited = _one_value(pair, start)
    if delimited is not None:
        return delimited
    if pair.separator == ":" and not pair.quoted_key and pair.key.header:
        return _header_value(pair)
    if pair.key.cookie:
        return _cookie_value(pair)
    return _bare_value(pair, scan)


def redact_pairs(text: str) -> str:
    """Find each separator, read the key before it, and redact the value after a sensitive one."""
    edits: list[Edit] = []
    floor = 0  # a key cannot start before this
    scan = _Scan(text)
    while (found := _SEPARATOR.search(text, floor)) is not None:
        pair, floor = _read_pair(scan, found.start(), floor)
        if pair is None:
            continue
        end, found_edits = _value_edits(pair, scan)
        edits += found_edits
        floor = max(end, floor)
    return apply(text, edits)
