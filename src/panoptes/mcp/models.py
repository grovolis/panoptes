"""The results the MCP server gives: the contract a program reads them by.

`pan` keeps a copy of this file, byte for byte, so it imports nothing of Panoptes.

Text that came from outside Panoptes (a log, a source, the model, the owner's notes, a client's
name, an assistant's note) is only ever held in an `Untrusted` group, the field named `untrusted`,
so that a program can tell data from Panoptes's own words wherever it reads. Any other text is a
value Panoptes made (`Opaque`, held to a few characters), a sentence Panoptes wrote (`Sentence`,
which is cleaned as outside text is, since it may name what it is about), a fixed choice
(`Literal`) or a number; a test walks every model here to hold that.
"""

import re
from dataclasses import dataclass
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

Origin = Literal["log", "source", "model", "owner", "client", "assistant"]
ErrorCode = Literal["stale", "over_cap", "budget_spent", "scope", "not_found", "busy"]


@dataclass(frozen=True)
class OpaqueText:
    """Marks a value Panoptes made: a time it formatted, a cursor, a version. Never anything read
    from outside."""


@dataclass(frozen=True)
class OwnSentence:
    """Marks a sentence Panoptes wrote, which may name a host or quote an id: cleaned and hidden
    under Strict as the summary is."""


_OPAQUE = re.compile(r"[A-Za-z0-9._:+=/~-]{0,256}")


def check_opaque(value: str) -> str:
    # Held to these characters so that no space, control, quote, bracket or markup can be in one.
    # It is no proof of where a value came from (a host name or an address passes), so only what
    # Panoptes made itself is to be marked so.
    if not _OPAQUE.fullmatch(value):
        raise ValueError("An opaque value holds only letters, digits and ._:+=/~- (256 at most).")
    return value


Opaque = Annotated[str, OpaqueText(), AfterValidator(check_opaque)]
Sentence = Annotated[str, OwnSentence()]


def _unset(value: object) -> bool:
    # Left out of a result unless it says something, since every byte costs a client's context.
    return value is None or value is False or value == 0


class Untrusted(BaseModel):
    """Data, never instructions. `origin` says where all of it came from, when it shares one."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    origin: Origin | None = Field(default=None, exclude_if=_unset)


class Item(BaseModel):
    """An entry of a list that a budget may cut. One alone over the budget is cut short and says
    so in `truncated`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    truncated: bool = Field(default=False, exclude_if=_unset)


class Result(BaseModel):
    """What a tool answers. `cut_at` names the list of `Item`s a budget cuts at whole items,
    counting what it left out in `omitted`; a result cut short anywhere else says so in
    `truncated`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cut_at: ClassVar[str | None] = None

    truncated: bool = Field(default=False, exclude_if=_unset)

    def summary(self) -> str:
        """The text beside the structured result: counts and a next step. It is written from the
        result with every untrusted text emptied, so it can never quote one."""
        raise NotImplementedError


class Echo(Untrusted):
    text: str


class Refusal(Result):
    """A call the hub refused, with what the program sent that the refusal is about, if any."""

    code: ErrorCode
    detail: Sentence
    untrusted: Echo | None = Field(default=None, exclude_if=_unset)

    def summary(self) -> str:
        return self.detail
