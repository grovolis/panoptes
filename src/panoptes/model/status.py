"""Whether triage uses the model, and why not when it does not, in the words every page shows.

The state comes from the same gate a pass reads, so that the dashboard, the spending page and the
diagnostics page cannot disagree with what the next pass does.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast, get_args

from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox
from panoptes.model.base import ErrorKind, error_sentence
from panoptes.model.spend import Gate, GateReason, triage_gate
from panoptes.store.model import LastError, read_last_error

ModelState = Literal["on", "off", "dry_run", "failing"]

GATE_SENTENCES: Mapping[GateReason, str] = {
    "no_provider": "No model provider is set up, so Panoptes runs without the model.",
    "no_key": "The model provider's key is not set, so Panoptes runs without the model.",
    "unreadable_key": (
        "The model provider's key cannot be opened with this hub's secret key. Enter the key again."
    ),
    "needs_price": (
        "A cap in dollars is set but the model has no known price. Enter its price or set a "
        "token cap."
    ),
    "capped": (
        "This month's cap is reached, so Panoptes runs without the model until the month ends "
        "or the cap is raised."
    ),
    "dry_run": "Dry run is on: requests are written to the hub's log instead of being sent.",
}
NO_MODEL = "The model provider is chosen but no model is set, so Panoptes runs without the model."
_BUSY = "The record of spending was busy."
_CAPPED = "The next request would have passed this month's cap, so it was not sent."
_UNKNOWN = "The model provider failed."
_WENT_ON = " The last run went on without the model."
_KINDS: frozenset[str] = frozenset(get_args(ErrorKind))


@dataclass(frozen=True)
class ProviderTrouble:
    kind: str
    sentence: str
    at_ms: int


@dataclass(frozen=True)
class ModelStatus:
    state: ModelState
    reason: GateReason | None
    sentence: str | None
    preset: str | None
    model: str | None
    priced: bool
    last_error: ProviderTrouble | None


def trouble_sentence(kind: str) -> str:
    """A fixed sentence for whatever kind the row holds, since the row is read back from the
    database and is never shown as it is."""
    if kind in _KINDS:
        return error_sentence(cast(ErrorKind, kind))
    if kind == "busy":
        return _BUSY
    if kind == "capped":
        return _CAPPED
    return _UNKNOWN


async def model_status(conn: AsyncConnection, box: SecretBox, now_ms: int) -> ModelStatus:
    return status_of(await triage_gate(conn, box, now_ms), await read_last_error(conn))


def status_of(gate: Gate, found: LastError | None) -> ModelStatus:
    """The status for a gate already read, for a caller that reports the gate's settings beside
    it and must not read them twice."""
    trouble = (
        None
        if found is None
        else ProviderTrouble(found.kind, trouble_sentence(found.kind), found.at_ms)
    )
    state: ModelState
    if gate.reason == "dry_run":
        state, sentence = "dry_run", GATE_SENTENCES["dry_run"]
    elif gate.reason == "no_provider" and gate.preset is not None:
        state, sentence = "off", NO_MODEL
    elif gate.reason is not None:
        state, sentence = "off", GATE_SENTENCES[gate.reason]
    elif trouble is not None:
        state, sentence = "failing", trouble.sentence + _WENT_ON
    else:
        state, sentence = "on", None
    return ModelStatus(
        state=state,
        reason=gate.reason,
        sentence=sentence,
        preset=None if gate.preset is None else gate.preset.id,
        model=gate.model,
        priced=gate.price is not None,
        last_error=trouble,
    )
