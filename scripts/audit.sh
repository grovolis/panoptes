#!/usr/bin/env bash
# Checks the locked dependencies, Python, web and website, against the published advisories. Needs the
# network, so it is not part of `make check`. The exceptions it honours, and the date each one
# must be reviewed by, are in audit-exceptions.toml. Works on macOS's bash 3.2 and on Linux.
set -euo pipefail

cd "$(dirname "$0")/.."

exceptions=audit-exceptions.toml
reader="uv run python scripts/audit_exceptions.py"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

status=0

echo "== Exceptions"
$reader check "$exceptions" || status=1

echo "== Python (pip-audit)"
# Without the workspace's own packages, the hub and pan, which are not published to audit.
uv export --frozen --no-hashes --format requirements-txt --no-emit-workspace >"$work/requirements.txt"
ignores=()
while IFS= read -r id; do
    [ -n "$id" ] && ignores+=(--ignore-vuln "$id")
done < <($reader ids "$exceptions" pypi)
# ${arr[@]+...} because bash 3.2 treats an empty array as unset under `set -u`.
uvx pip-audit --strict --disable-pip --no-deps -r "$work/requirements.txt" \
    ${ignores[@]+"${ignores[@]}"} || status=1

echo "== Web (npm audit)"
# npm exits non-zero when it finds anything, so the report is read whatever its status.
npm --prefix web audit --audit-level=high --json >"$work/npm.json" || true
$reader npm "$exceptions" "$work/npm.json" || {
    status=1
    npm --prefix web audit --audit-level=high || true
}

echo "== Website (npm audit)"
npm --prefix site audit --audit-level=high --json >"$work/site.json" || true
$reader npm "$exceptions" "$work/site.json" || {
    status=1
    npm --prefix site audit --audit-level=high || true
}

if [ "$status" -ne 0 ]; then
    echo "audit failed" >&2
fi
exit "$status"
