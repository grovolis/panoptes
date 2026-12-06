"""What a grant under Strict sees in place of an address, a hostname or a source's name.

Strict for the model numbers each value in the hub's placeholder table; a grant gets an alias
instead, a keyed hash of the grant and the value, so that reading writes nothing, never fills the
table, and two grants cannot match their aliases to tell they are looking at the same value. What
is hidden is what Strict hides for the model: what `find_private` finds, and the source names it
hides whole wherever they run into other words.
"""

import hashlib
import hmac
import re
from collections import defaultdict
from collections.abc import Collection, Iterable

from panoptes.crypto import SecretBox
from panoptes.triage.privacy import find_private

__all__ = ["LABEL", "Aliases", "Names"]

LABEL = "mcp-aliases"
# Names are found by the runs of this many characters they start with, so that a text is checked
# only against the names that could be in it, however many the hub holds.
_GRAM = 3
_WORD = "[A-Za-z0-9]"
# The only characters outside ASCII that match an ASCII letter when matching without case: the
# dotted and dotless i, the long s and the Kelvin sign. Text is checked as they fold.
_INTO_ASCII = str.maketrans({"\u0130": "i", "\u0131": "i", "\u017f": "s", "\u212a": "k"})
# What an alias looks like, word by word: where text holds one, it is checked against those given.
_ALIAS = re.compile(r"(?<![A-Za-z0-9])(?:host|ip|email|mac)-[0-9a-f]{8}(?![A-Za-z0-9])")


class Names:
    """The names Strict hides inside text, prepared once for a presentation: a host's name hidden
    wherever it runs into other words, as Strict for the model hides it, and a stream's name only
    as a word of its own, since a stream is often called `web` or `db`."""

    def __init__(self, anywhere: Iterable[str], words: Iterable[str] = ()) -> None:
        self._anywhere = frozenset(name.lower() for name in anywhere if name)
        self._words = frozenset(name.lower() for name in words if name) - self._anywhere
        self._short: list[str] = []
        self._wide: list[str] = []
        self._by_gram: dict[str, list[str]] = defaultdict(list)
        for name in self._anywhere | self._words:
            if not name.isascii():
                self._wide.append(name)
            elif len(name) < _GRAM:
                self._short.append(name)
            else:
                self._by_gram[name[:_GRAM]].append(name)

    def __bool__(self) -> bool:
        return bool(self._anywhere or self._words)

    def __len__(self) -> int:
        return len(self._anywhere) + len(self._words)

    def candidates(self, text: str) -> list[str]:
        """The names that may be in `text`, the longest first: those that occur in it, read as
        matching without case reads it (the Kelvin sign is a k), besides any name not in ASCII,
        which is always tried."""
        lowered = text.translate(_INTO_ASCII).lower()
        grams = {lowered[i : i + _GRAM] for i in range(len(lowered) - _GRAM + 1)}
        possible = [name for gram in grams for name in self._by_gram.get(gram, ())]
        found = {
            *(name for name in (*possible, *self._short) if name in lowered),
            *self._wide,
        }
        return sorted(found, key=lambda name: (-len(name), name))

    def pattern(self, text: str) -> tuple[re.Pattern[str], list[str]] | None:
        """A pattern of the names that may be in `text`, with the names by its groups."""
        ordered = self.candidates(text)
        if not ordered:
            return None
        # A group for each name, so that what matched is known by its group and not by its case,
        # which IGNORECASE folds further than `lower` does.
        parts = [
            f"((?<!{_WORD}){re.escape(name)}(?!{_WORD}))"
            if name in self._words
            else f"({re.escape(name)})"
            for name in ordered
        ]
        return re.compile("|".join(parts), re.IGNORECASE), ordered


class Aliases:
    def __init__(self, box: SecretBox, grant_id: int, created_ms: int) -> None:
        self._key = box.derive(LABEL)
        # With when the grant was made, since an id can be given again after a restore and its
        # aliases must not be another grant's.
        self._grant = f"{grant_id}:{created_ms}"
        # Every alias given, so that hiding text again leaves exactly those whole, and nothing
        # merely shaped like one.
        self._given: set[str] = set()

    def alias(self, kind: str, value: str) -> str:
        digest = hmac.new(
            self._key, f"{self._grant}:{kind}:{value}".encode(), hashlib.sha256
        ).hexdigest()
        given = f"{kind}-{digest[:8]}"
        self._given.add(given)
        return given

    def name(self, value: str) -> str:
        """A host's or stream's name, as it is hidden inside text too, so one name has one alias."""
        return self.alias("host", value.lower())

    def hide(self, text: str, names: Collection[str] | Names) -> str:
        """`text` with each address, hostname and known name in it as this grant's alias. A name
        inside an address or hostname goes with the whole of it, as Strict for the model does."""
        prepared = names if isinstance(names, Names) else Names(names)

        def named(part: str) -> str:
            if not part:
                return part
            found = prepared.pattern(part)
            if found is None:
                return part
            pattern, ordered = found
            return pattern.sub(lambda match: self.name(ordered[(match.lastindex or 1) - 1]), part)

        def masked(part: str) -> str:
            # An alias this instance gave is left whole, so that text hidden twice reads as once:
            # a stream called `host` would otherwise take `host-1a2b3c4d` apart. Anything else
            # shaped like one, a log's or one made to look so, is hidden as any text is.
            pieces: list[str] = []
            position = 0
            for match in _ALIAS.finditer(part):
                if match.group() not in self._given:
                    continue
                pieces.append(named(part[position : match.start()]))
                pieces.append(match.group())
                position = match.end()
            pieces.append(named(part[position:]))
            return "".join(pieces)

        parts: list[str] = []
        position = 0
        for kind, value, start, end in find_private(text):
            parts.append(masked(text[position:start]))
            parts.append(self.alias(kind, value))
            position = end
        parts.append(masked(text[position:]))
        return "".join(parts)
