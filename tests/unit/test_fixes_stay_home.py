"""What the owner says fixed an issue is for the owner alone (`docs/privacy.md`), so only the
modules that keep it and the web app's own routes may name the store or the table it is in."""

import ast
from pathlib import Path

import panoptes

ROOT = Path(panoptes.__file__).parent
ALLOWED = {
    # Keeps and reads them.
    "store/fixes.py",
    "db/schema.py",
    # Shows them to the owner.
    "api/issues.py",
    # Says that there is one, before they ignore the issue.
    "api/evidence.py",
    # Asks only whether the resolve was the owner's.
    "store/holding.py",
    # Writes when the problem came back.
    "pipeline/runner.py",
    # Keeps an issue that has one.
    "store/housekeeping.py",
}


def _names_fixes(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            if node.module == "panoptes.store.fixes":
                return True
            if any(alias.name == "fixes" for alias in node.names):
                return True
        if isinstance(node, ast.Attribute) and node.attr == "fixes":
            return True
        if isinstance(node, ast.Import) and any("store.fixes" in a.name for a in node.names):
            return True
    return False


def test_only_the_owner_s_page_and_what_keeps_them_reads_fixes() -> None:
    found = {
        str(path.relative_to(ROOT))
        for path in ROOT.rglob("*.py")
        if "migrations" not in path.parts and _names_fixes(path)
    }
    assert found <= ALLOWED
    assert {"api/issues.py", "pipeline/runner.py", "store/housekeeping.py"} <= found
