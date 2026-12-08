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
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from mcp_costs import token_for
from panoptes.auth.grants import Scope
from panoptes.notify.push import _b64, seal
from panoptes.oauth.clients import IOS_CLIENT
from panoptes.store.grants import create_oauth_grant
from scene_hub import NOW_MS, ROOT, hub

FIXTURES = ROOT / "clients" / "ios" / "PanoptesKit" / "Tests" / "PanoptesKitTests" / "Fixtures"
VERSION = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": VERSION,
    "io.modelcontextprotocol/clientInfo": {"name": "panoptes-ios", "version": "0.1.0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _tool(name: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    return "tools/call", {"name": name, "arguments": arguments}


def _resource(uri: str) -> tuple[str, dict[str, Any]]:
    return "resources/read", {"uri": uri}


# Each answer by the file it is kept in: what the app asks, as it asks it, with the app's own
# grant, which holds every scope, `owner` among them. The reads come first and the acts last, in
# this order, so that each act finds the scene as the one before it left it.
ASKED: dict[str, tuple[str, dict[str, Any]]] = {
    "discover": ("server/discover", {}),
    "overview": _tool("overview"),
    "list_issues": _tool("list_issues"),
    "get_issue": _tool("get", kind="issue", id=1),
    "get_story": _tool("get", kind="story", id=2),
    "get_digest": _tool("get", kind="digest", id="latest"),
    "read_logs": _tool("read_logs", stream=1, limit=5),
    "facts": _resource("panoptes://facts"),
    "rules": _resource("panoptes://rules"),
    "suggestions": _tool("tuning", part="suggestions"),
    "quiet_hours": _tool("tuning", part="quiet_hours"),
    "places": _tool("tuning", part="places"),
    "routines": _tool("routines", host=1),
    "issue_acted": _tool("act_on_issue", id=1, action="mute", minutes=60),
    "refused_invalid": _tool("act_on_issue", id=1, action="mute"),
    "tuned": _tool("suggestion", action="dismiss", id=16, revision=0),
    # Asked with a token that has only `read`, so that the hub refuses it.
    "refused_scope": _tool("read_logs", stream=1),
}
READ_ONLY = {"refused_scope"}


async def answers() -> dict[str, str]:
    with tempfile.TemporaryDirectory() as data:
        app, _ = await hub(Path(data), scene=True, web=False)
        try:
            async with app.state.mcp.lifespan():
                reader = await token_for(app, [Scope.READ])
                async with app.state.engine.begin() as conn:
                    owner = (
                        await create_oauth_grant(
                            conn,
                            client_id=IOS_CLIENT,
                            name="Panoptes for iOS",
                            scopes=frozenset(Scope),
                            privacy="standard",
                            audience="lan",
                            now_ms=NOW_MS,
                        )
                    ).access_token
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
                            "Authorization": f"Bearer {reader if name in READ_ONLY else owner}",
                            "Accept": "application/json, text/event-stream",
                            "MCP-Protocol-Version": VERSION,
                            "MCP-Method": method,
                        }
                        if method == "tools/call":
                            headers["MCP-Name"] = params["name"]
                        elif method == "resources/read":
                            headers["MCP-Name"] = params["uri"]
                        response = await http.post("/mcp", json=body, headers=headers)
                        response.raise_for_status()
                        found[name] = json.dumps(response.json(), indent=2, sort_keys=True) + "\n"
                    return found
        finally:
            await app.state.engine.dispose()


# Fixed, so that the vector is the same from run to run; made up for it alone.
_PHONE_SCALAR = 0x5EED_0F_A_7E57_0001
_EPHEMERAL_SCALAR = 0x5EED_0F_A_7E57_0002
_NONCE = bytes(range(12))


def push_vector() -> str:
    """A notification sealed as the hub seals one, with fixed keys and nonce, which the app's
    tests open with the phone's private key: the two sides agree byte for byte."""
    phone = ec.derive_private_key(_PHONE_SCALAR, ec.SECP256R1())
    raw = phone.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    words: dict[str, object] = {
        "v": 1,
        "title": "Disk nearly full on db-1",
        "body": "Tonight's backup is filling the disk.",
        "issue": 1,
        "at": NOW_MS,
    }
    blob = seal(
        raw,
        words,
        ephemeral=ec.derive_private_key(_EPHEMERAL_SCALAR, ec.SECP256R1()),
        nonce=_NONCE,
    )
    vector = {
        "phone_private": _b64(phone.private_numbers().private_value.to_bytes(32, "big")),
        "phone_public": _b64(raw),
        "blob": blob,
        "words": words,
    }
    return json.dumps(vector, indent=2, sort_keys=True) + "\n"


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
    found = asyncio.run(answers()) | {"push_vector": push_vector()}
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
