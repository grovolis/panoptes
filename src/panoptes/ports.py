"""The rule for PANOPTES_PORT and PANOPTES_AGENT_PORT, shared by the settings, the agent and the
health checks.

The health check runs under a short time-out and must not import the settings library, so the
rule lives in a module that both can use without that cost. It imports nothing third-party.
"""

import os

from panoptes.errors import blank_setting, invalid_setting

VARIABLE = "PANOPTES_PORT"
DEFAULT_PORT = 7266
RULE = "a whole number from 1 to 65535"


def parse_port(value: object) -> int:
    text = str(value).strip()
    # isdecimal alone would accept digits from other scripts, which int() then converts.
    if not (text.isascii() and text.isdecimal() and 1 <= int(text) <= 65535):
        raise ValueError(RULE)
    return int(text)


def port_from_environment(variable: str = VARIABLE, default: int = DEFAULT_PORT) -> int:
    raw = os.environ.get(variable)
    if raw is None:
        return default
    if not raw.strip():
        raise blank_setting(variable, raw)
    try:
        return parse_port(raw)
    except ValueError:
        raise invalid_setting(variable, RULE, raw.strip()) from None
