"""Which needs are shown together as one row: three or more open issues of one source as a whole
that come from the same health check and share a status. Only checks whose words are known here
fold, so that a check added later is never put under a sentence that does not describe it.
Nothing with a stream folds: three unhealthy containers are three things to look at."""

from panoptes.pipeline.lifecycle import Status

FOLD_AT = 3
# How many ranked needs are looked at for groups; a hub with more folds within the first ones.
MAX_FOLD_SCAN = 500
FOLD_WORDS: dict[str, str] = {
    "repair": "{n} repairs are open in Home Assistant",
    "integration": "{n} integrations are not working in Home Assistant",
    "device_offline": "{n} devices are offline in Home Assistant",
    "devices_offline": "Many devices of {n} integrations are offline in Home Assistant",
    "automation_error": "{n} automations failed in Home Assistant",
    "script_error": "{n} scripts failed in Home Assistant",
}

_PREFIX = "obs:"
_RESOLVED = str(Status.RESOLVED)


def fold_key(
    *, source_id: int, stream_id: int | None, kind: str, key: str, status: str
) -> str | None:
    """`<source_id>:<check>:<status>` for an issue that can fold, else None."""
    if stream_id is not None or kind != "observation" or status == _RESOLVED:
        return None
    if not key.startswith(_PREFIX):
        return None
    check, colon, _ = key[len(_PREFIX) :].partition(":")
    # A check of the source as a whole with no second part, such as unreachable, is one thing.
    if not colon or check not in FOLD_WORDS:
        return None
    return f"{source_id}:{check}:{status}"


def fold_label(key: str, n: int) -> str:
    """Panoptes's words for a fold of `n` issues, from its key."""
    check = key.split(":")[1]
    return FOLD_WORDS[check].format(n=n)
