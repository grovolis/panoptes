"""The rule for PANOPTES_PORT, shared by the settings and the health check.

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


def port_from_environment() -> int:
    raw = os.environ.get(VARIABLE)
    if raw is None:
        return DEFAULT_PORT
    if not raw.strip():
        raise blank_setting(VARIABLE, raw)
    try:
        return parse_port(raw)
    except ValueError:
        raise invalid_setting(VARIABLE, RULE, raw.strip()) from None
