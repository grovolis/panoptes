"""Checks a release tag for .github/workflows/release.yml.

Run as `python scripts/release_version.py TAG [--root DIR]`. For a tag `vX.Y.Z` or `vX.Y.Z-rc.N`
whose version `pyproject.toml` and pan's `clients/cli/pyproject.toml` both carry (as `X.Y.Z`, or
`X.Y.ZrcN` for a release candidate), and
for which `CHANGELOG.md` has a `## [X.Y.Z]` section unless it is a release candidate, it prints
the outputs the workflow reads, one per line:

    version=X.Y.Z           the image's version tag (X.Y.Z-rc.N for a release candidate)
    minor=X.Y               the moving tag a final release also gets
    prerelease=true|false

and otherwise exits 1 with one sentence saying what to put right.
"""

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

TAG = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-rc\.([1-9]\d*))?$")
TAG_FORM = "The tag must be vX.Y.Z or vX.Y.Z-rc.N, such as v0.1.0 or v0.1.0-rc.1."


class BadRelease(Exception):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    minor: str
    prerelease: bool


def check(tag: str, root: Path) -> Release:
    found = TAG.match(tag)
    if found is None:
        raise BadRelease(TAG_FORM)
    major, minor, patch, candidate = found.groups()
    release = f"{major}.{minor}.{patch}"
    image = release if candidate is None else f"{release}-rc.{candidate}"
    # The package's own spelling of the same version, which the hub reports as its version.
    expected = release if candidate is None else f"{release}rc{candidate}"
    # pan is released with the hub and refuses a hub of another minor version, so both carry it.
    for project in ("pyproject.toml", "clients/cli/pyproject.toml"):
        with (root / project).open("rb") as file:
            declared = str(tomllib.load(file)["project"]["version"])
        if declared != expected:
            raise BadRelease(f"{project} says {declared}, the tag {image}; set it to {expected}.")
    if candidate is None:
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        if not any(line.startswith(f"## [{release}]") for line in changelog.splitlines()):
            raise BadRelease(f"CHANGELOG.md has no [{release}] section; add it before tagging.")
    return Release(image, f"{major}.{minor}", candidate is not None)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Check a release tag.")
    parser.add_argument("tag")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        release = check(args.tag, args.root)
    except BadRelease as refused:
        print(refused, file=sys.stderr)
        return 1
    print(f"version={release.version}")
    print(f"minor={release.minor}")
    print(f"prerelease={'true' if release.prerelease else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
