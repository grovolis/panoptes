"""Reads audit-exceptions.toml for scripts/audit.sh.

Run as `python scripts/audit_exceptions.py <command> ...`:

    check FILE              exit 1 and name every exception past its review date
    ids FILE ECOSYSTEM      print the live exceptions' ids for one ecosystem, one per line
    npm FILE REPORT         exit 1 and name every high or critical advisory in an
                            `npm audit --json` report that no live exception covers
"""

import datetime
import json
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ECOSYSTEMS = ("pypi", "npm")
FAILING_SEVERITIES = ("high", "critical")


class BadExceptions(Exception):
    pass


@dataclass(frozen=True)
class AuditException:
    id: str
    ecosystem: str
    reason: str
    review_by: datetime.date


@dataclass(frozen=True)
class Reviewed:
    live: list[AuditException]
    expired: list[AuditException]


def _entry(number: int, raw: Any) -> AuditException:
    where = f"exception {number}"
    if not isinstance(raw, dict):
        raise BadExceptions(f"{where} is not a table")
    ident = raw.get("id")
    ecosystem = raw.get("ecosystem")
    reason = raw.get("reason")
    review_by = raw.get("review_by")
    if not isinstance(ident, str) or not ident.strip():
        raise BadExceptions(f"{where} needs an id")
    if ecosystem not in ECOSYSTEMS:
        raise BadExceptions(f"{where} needs an ecosystem of pypi or npm")
    if not isinstance(reason, str) or not reason.strip():
        raise BadExceptions(f"{where} needs a reason")
    # A quoted string is refused: it would sort as text and could never be told from a typo.
    if not isinstance(review_by, datetime.date) or isinstance(review_by, datetime.datetime):
        raise BadExceptions(f"{where} needs review_by as a TOML date, such as 2027-03-01")
    return AuditException(ident.strip(), ecosystem, reason.strip(), review_by)


def live_exceptions(path: Path, today: datetime.date) -> Reviewed:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise BadExceptions(f"{path} is not valid TOML: {error}") from None
    raw = data.get("exception", [])
    if not isinstance(raw, list):
        raise BadExceptions("exception must be an array of tables")
    entries = [_entry(number, item) for number, item in enumerate(raw, start=1)]
    return Reviewed(
        live=[e for e in entries if e.review_by >= today],
        expired=[e for e in entries if e.review_by < today],
    )


def _advisory_id(advisory: dict[str, Any]) -> str:
    url = advisory.get("url")
    if isinstance(url, str) and url:
        return url.rstrip("/").rsplit("/", 1)[-1]
    return str(advisory.get("title") or advisory.get("source") or "unknown advisory")


def npm_findings(report: dict[str, Any], excepted: set[str]) -> list[str]:
    """The advisories at high or critical severity that no live exception names.

    A package that is only vulnerable through another (a `via` of plain names) is not listed on
    its own: the advisory it inherits is found under the package that carries it.
    """
    found: list[str] = []
    for package in report.get("vulnerabilities", {}).values():
        for via in package.get("via", []):
            if not isinstance(via, dict) or via.get("severity") not in FAILING_SEVERITIES:
                continue
            ident = _advisory_id(via)
            if ident not in excepted and ident not in found:
                found.append(ident)
    return found


def main(argv: list[str], today: datetime.date | None = None) -> int:
    today = today or datetime.datetime.now(datetime.UTC).date()
    try:
        match argv:
            case ["check", file]:
                expired = live_exceptions(Path(file), today).expired
                for e in expired:
                    print(
                        f"audit exception {e.id} ({e.ecosystem}) passed its review date, "
                        f"{e.review_by}. Fix the advisory or review the exception again.",
                        file=sys.stderr,
                    )
                return 1 if expired else 0
            case ["ids", file, ecosystem]:
                for e in live_exceptions(Path(file), today).live:
                    if e.ecosystem == ecosystem:
                        print(e.id)
                return 0
            case ["npm", file, report_file]:
                live = live_exceptions(Path(file), today).live
                excepted = {e.id for e in live if e.ecosystem == "npm"}
                report = json.loads(Path(report_file).read_text(encoding="utf-8"))
                if "vulnerabilities" not in report:
                    print("npm audit gave no report; is the registry reachable?", file=sys.stderr)
                    return 1
                found = npm_findings(report, excepted)
                for ident in found:
                    print(
                        f"npm advisory {ident} is high or critical and not excepted",
                        file=sys.stderr,
                    )
                return 1 if found else 0
    except (BadExceptions, OSError, json.JSONDecodeError) as error:
        print(f"audit: {error}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
