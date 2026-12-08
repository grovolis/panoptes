"""The hub's answers that the iOS app's tests decode, asked of the made-up hub.

The app reads the MCP server's results as `pan` does, but in Swift, so it cannot share
`mcp/models.py`. Its tests decode these answers instead, as the hub gives them over the wire, and
`tests/integration/test_ios_fixtures.py` fails when they no longer match what the hub would answer:
rewrite them with `uv run python scripts/ios_fixtures.py` and run the app's tests.
`--check` compares without writing.
"""

import argparse
import asyncio
import json
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx2

from mcp_costs import token_for
from panoptes.auth.grants import Scope
from scene_hub import ROOT, hub

FIXTURES = ROOT / "clients" / "ios" / "PanoptesKit" / "Tests" / "PanoptesKitTests" / "Fixtures"
VERSION = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": VERSION,
    "io.modelcontextprotocol/clientInfo": {"name": "panoptes-ios", "version": "0.1.0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
# Each answer by the file it is kept in: what the app asks, as it asks it.
ASKED: dict[str, tuple[str, dict[str, Any]]] = {
    "discover": ("server/discover", {}),
    "overview": ("tools/call", {"name": "overview", "arguments": {}}),
    "list_issues": ("tools/call", {"name": "list_issues", "arguments": {}}),
    "get_issue": ("tools/call", {"name": "get", "arguments": {"kind": "issue", "id": 1}}),
    # Asked with a token that has only `read`, so that the hub refuses it.
    "refused_scope": ("tools/call", {"name": "read_logs", "arguments": {"stream": 1}}),
}


async def answers() -> dict[str, str]:
    with tempfile.TemporaryDirectory() as data:
        app, _ = await hub(Path(data), scene=True, web=False)
        try:
            async with app.state.mcp.lifespan():
                token = await token_for(app, [Scope.READ])
                transport = httpx2.ASGITransport(app=app)
                async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
                    found: dict[str, str] = {}
                    for number, (name, (method, params)) in enumerate(ASKED.items(), start=1):
                        body = {
                            "jsonrpc": "2.0",
                            "id": number,
                            "method": method,
                            "params": params | {"_meta": META},
                        }
                        headers = {
                            "Authorization": f"Bearer {token}",
                            "Accept": "application/json, text/event-stream",
                            "MCP-Protocol-Version": VERSION,
                            "MCP-Method": method,
                        }
                        if method == "tools/call":
                            headers["MCP-Name"] = params["name"]
                        response = await http.post("/mcp", json=body, headers=headers)
                        response.raise_for_status()
                        found[name] = json.dumps(response.json(), indent=2, sort_keys=True) + "\n"
                    return found
        finally:
            await app.state.engine.dispose()


def stale(found: dict[str, str]) -> list[str]:
    return [
        name
        for name, text in found.items()
        if not (FIXTURES / f"{name}.json").is_file()
        or (FIXTURES / f"{name}.json").read_text() != text
    ]


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare without writing")
    check = parser.parse_args(argv).check
    found = asyncio.run(answers())
    if check:
        out_of_date = stale(found)
        if out_of_date:
            raise SystemExit(
                "The iOS app's fixtures differ from the hub's answers: "
                f"{', '.join(out_of_date)}. Run uv run python scripts/ios_fixtures.py."
            )
        return
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for name, text in found.items():
        (FIXTURES / f"{name}.json").write_text(text)


if __name__ == "__main__":
    main()
