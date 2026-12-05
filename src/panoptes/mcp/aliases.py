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
from collections.abc import Collection

from panoptes.crypto import SecretBox
from panoptes.triage.privacy import find_private

__all__ = ["LABEL", "Aliases"]

LABEL = "mcp-aliases"


class Aliases:
    def __init__(self, box: SecretBox, grant_id: int, created_ms: int) -> None:
        self._key = box.derive(LABEL)
        # With when the grant was made, since an id can be given again after a restore and its
        # aliases must not be another grant's.
        self._grant = f"{grant_id}:{created_ms}"

    def alias(self, kind: str, value: str) -> str:
        digest = hmac.new(
            self._key, f"{self._grant}:{kind}:{value}".encode(), hashlib.sha256
        ).hexdigest()
        return f"{kind}-{digest[:8]}"

    def hide(self, text: str, names: Collection[str]) -> str:
        """`text` with each address, hostname and known name in it as this grant's alias. A name
        inside an address or hostname goes with the whole of it, as Strict for the model does."""
        ordered = sorted({name.lower() for name in names if name}, key=len, reverse=True)
        # A group for each name, so that what matched is known by its group and not by its case,
        # which IGNORECASE folds further than `lower` does. Matched as a run of characters, so
        # that a name run into other words still goes, as Strict for the model hides it.
        pattern = (
            re.compile("|".join(f"({re.escape(name)})" for name in ordered), re.IGNORECASE)
            if ordered
            else None
        )

        def masked(part: str) -> str:
            if pattern is None or not part:
                return part
            return pattern.sub(
                lambda match: self.alias("host", ordered[(match.lastindex or 1) - 1]), part
            )

        parts: list[str] = []
        position = 0
        for kind, value, start, end in find_private(text):
            parts.append(masked(text[position:start]))
            parts.append(self.alias(kind, value))
            position = end
        parts.append(masked(text[position:]))
        return "".join(parts)
