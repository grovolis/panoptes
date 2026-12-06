"""pan reads the hub's results by the hub's own models, so its copy of them is the hub's, byte for
byte, and it is released under the hub's version."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HUB = ROOT / "src" / "panoptes" / "mcp" / "models.py"
PAN = ROOT / "clients" / "cli" / "src" / "pan" / "models.py"


def test_pan_holds_the_hubs_result_models_unchanged() -> None:
    # On a failure, copy the hub's file over pan's: the hub's is the contract.
    assert PAN.read_bytes() == HUB.read_bytes()


def test_pan_is_versioned_with_the_hub() -> None:
    hub = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    pan = tomllib.loads((ROOT / "clients" / "cli" / "pyproject.toml").read_text())
    assert pan["project"]["version"] == hub
    assert pan["project"]["license"] == "AGPL-3.0-only"
