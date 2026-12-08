"""Every client pays for the tool list on every turn, so the whole of it, for a grant with every
scope an assistant may hold, is held under 6 KiB of compact JSON. The `owner` scope's tools are
listed only to the owner's own app, which reads the list without a model, so a list that holds
them has a cap of its own."""

import json
from itertools import combinations

from mcp.types import ListToolsResult

from panoptes.auth.grants import Scope
from panoptes.mcp import registry
from panoptes.mcp.server import tool_listing

TOOL_LIST_BYTES = 6 * 1024
OWNER_TOOL_LIST_BYTES = 16 * 1024


def listed_bytes(scopes: frozenset[Scope]) -> int:
    result = ListToolsResult(tools=tool_listing(registry.tools(), scopes), cache_scope="private")
    body = result.model_dump(mode="json", by_alias=True, exclude_none=True)
    return len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode())


def test_a_grant_with_every_scope_is_shown_every_tool() -> None:
    shown = tool_listing(registry.tools(), frozenset(Scope))
    assert [tool.name for tool in shown] == [spec.name for spec in registry.tools()]


def test_the_tool_list_stays_under_six_kib_for_every_scope_an_assistant_may_hold() -> None:
    for size in range(len(Scope) + 1):
        for scopes in combinations(Scope, size):
            cap = OWNER_TOOL_LIST_BYTES if Scope.OWNER in scopes else TOOL_LIST_BYTES
            assert listed_bytes(frozenset(scopes)) <= cap
