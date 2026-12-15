"""The second stage of telling lines apart: a template that differs from one its stream already
knows only where the line names something (an entity, a path, a value in parentheses) joins that
one, and the places it differs in become `<*>`. Masks cannot do this without hiding names that
matter everywhere else; a stream's own history can, since a place that varies there is a value.

The rule is narrow on purpose, since joining two problems hides one of them: the templates must
have the same number of tokens, at least `MIN_TOKENS`; at most one token in `_PER_DIFFERENCE`
may differ, or ever be wild in a template; each token that differs must look like an identifier
on both sides, never a plain word; and a logger in brackets or a level word never varies. Pure,
so that every case can be tested; the pipeline keeps each stream's templates in its pattern
index.
"""

import re
from collections import defaultdict
from collections.abc import Mapping

WILD = "<*>"
MIN_TOKENS = 4
_PER_DIFFERENCE = 5
# How many of a stream's templates of one length a new shape is compared with. Log text is
# untrusted, and a stream that writes a new line of one length every time would otherwise make
# each line cost as much as all the lines before it; past this, a shape is its own pattern, as a
# pattern past the index's cap is.
MAX_COMPARED = 200
_LEVELS = frozenset(
    (
        *("trace", "debug", "info", "notice", "warn", "warning", "error", "err"),
        *("critical", "crit", "fatal", "alert", "emerg", "panic"),
    )
)
# What makes a token a value rather than a word: a character names and paths are made of, or a
# digit, or a value in parentheses.
_IDENTIFIER = re.compile(r"[._/:=@#\d-]|^\(.*\)[,.;:]?$", re.ASCII)


def _variable(token: str) -> bool:
    if token == WILD:
        return True
    if token.startswith("[") and token.endswith(("]", "]:")):
        return False
    if token.strip(":[]()").lower() in _LEVELS:
        return False
    return _IDENTIFIER.search(token) is not None


def _differing(new: list[str], known: list[str]) -> list[int] | None:
    if len(new) != len(known) or len(new) < MIN_TOKENS:
        return None
    # Counted with the places already wild, so that a template cannot widen pass after pass
    # until it would take any line of its length.
    room = max(1, len(new) // _PER_DIFFERENCE) - known.count(WILD)
    places: list[int] = []
    for place, (a, b) in enumerate(zip(new, known, strict=True)):
        if a == b:
            continue
        if b == WILD:
            if not _variable(a):
                return None
            continue
        if not (_variable(a) and _variable(b)):
            return None
        places.append(place)
        if len(places) > room:
            return None
    return places


def _joined(new: list[str], known: list[str]) -> list[str] | None:
    places = _differing(new, known)
    if places is None:
        return None
    together = list(known)
    for place in places:
        together[place] = WILD
    return together


def joined(new: str, known: str) -> str | None:
    """The template `new` and `known` make together, or None if they are different lines."""
    together = _joined(new.split(" "), known.split(" "))
    return None if together is None else " ".join(together)


class Templates:
    """A stream's templates by fingerprint, for one pass. `place` gives a line's shape the
    fingerprint and template it is counted under; `changed` is what to store again."""

    def __init__(self, known: Mapping[str, str | None]) -> None:
        self._stored = {fp for fp, t in known.items() if t}
        self._template: dict[str, str] = {fp: t for fp, t in known.items() if t}
        self._tokens: dict[str, list[str]] = {}
        self._known = set(known)
        self._by_length: dict[int, list[str]] = defaultdict(list)
        for fp, text in self._template.items():
            self._add(fp, text)
        self._placed: dict[str, str] = {}
        self.changed: dict[str, str] = {}

    def _add(self, fp: str, text: str) -> None:
        tokens = text.split(" ")
        same = self._by_length[len(tokens)]
        if len(same) < MAX_COMPARED:
            same.append(fp)
            self._tokens[fp] = tokens

    def template(self, fp: str) -> str:
        return self._template[fp]

    def stored(self, fp: str) -> bool:
        """Whether the template came from the stream's index rather than this pass."""
        return fp in self._stored

    def place(self, fp: str, shape: str) -> tuple[str, str]:
        if fp in self._known:
            return fp, self._template.setdefault(fp, shape)
        if (other := self._placed.get(fp)) is not None:
            return other, self._template[other]
        tokens = shape.split(" ")
        for other in self._by_length[len(tokens)]:
            together = _joined(tokens, self._tokens[other])
            if together is None:
                continue
            if together != self._tokens[other]:
                self._tokens[other] = together
                self._template[other] = self.changed[other] = " ".join(together)
            self._placed[fp] = other
            return other, self._template[other]
        # Its own template from now on, which later lines of this pass may join.
        self._known.add(fp)
        self._template[fp] = shape
        self._add(fp, shape)
        return fp, shape
