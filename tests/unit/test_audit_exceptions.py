import datetime
import json
from pathlib import Path

import pytest

import audit_exceptions

TODAY = datetime.date(2026, 12, 1)


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "audit-exceptions.toml"
    path.write_text(text, encoding="utf-8")
    return path


ENTRY = """
[[exception]]
id = "{id}"
ecosystem = "{ecosystem}"
reason = "Only reachable through a code path Panoptes does not call."
review_by = {review_by}
"""


def test_empty_file(tmp_path: Path) -> None:
    result = audit_exceptions.live_exceptions(write(tmp_path, "# nothing yet\n"), TODAY)
    assert result.live == []
    assert result.expired == []


def test_live_exception_listed(tmp_path: Path) -> None:
    text = ENTRY.format(id="PYSEC-2026-1", ecosystem="pypi", review_by="2027-03-01")
    result = audit_exceptions.live_exceptions(write(tmp_path, text), TODAY)
    assert [(e.id, e.ecosystem) for e in result.live] == [("PYSEC-2026-1", "pypi")]
    assert result.live[0].review_by == datetime.date(2027, 3, 1)
    assert result.expired == []


def test_expired_exception_reported(tmp_path: Path) -> None:
    text = ENTRY.format(id="GHSA-aaaa-bbbb-cccc", ecosystem="npm", review_by="2026-11-30")
    result = audit_exceptions.live_exceptions(write(tmp_path, text), TODAY)
    assert result.live == []
    assert [e.id for e in result.expired] == ["GHSA-aaaa-bbbb-cccc"]


def test_review_day_itself_is_still_live(tmp_path: Path) -> None:
    text = ENTRY.format(id="PYSEC-2026-1", ecosystem="pypi", review_by="2026-12-01")
    result = audit_exceptions.live_exceptions(write(tmp_path, text), TODAY)
    assert [e.id for e in result.live] == ["PYSEC-2026-1"]


@pytest.mark.parametrize(
    "entry",
    [
        '[[exception]]\nid = "X"\necosystem = "pypi"\nreview_by = 2027-03-01\n',
        '[[exception]]\nid = "X"\necosystem = "pypi"\nreason = " "\nreview_by = 2027-03-01\n',
        '[[exception]]\nid = "X"\necosystem = "cargo"\nreason = "r"\nreview_by = 2027-03-01\n',
        '[[exception]]\nid = "X"\necosystem = "pypi"\nreason = "r"\nreview_by = "2027-03-01"\n',
        '[[exception]]\nid = "X"\necosystem = "pypi"\nreason = "r"\n',
    ],
)
def test_incomplete_entry_is_refused(tmp_path: Path, entry: str) -> None:
    with pytest.raises(audit_exceptions.BadExceptions):
        audit_exceptions.live_exceptions(write(tmp_path, entry), TODAY)


def advisory(ghsa: str, severity: str) -> dict[str, object]:
    return {
        "source": 1,
        "name": "left-pad",
        "title": "Something",
        "url": f"https://github.com/advisories/{ghsa}",
        "severity": severity,
    }


REPORT = {
    "vulnerabilities": {
        "left-pad": {
            "severity": "high",
            "via": [advisory("GHSA-aaaa-bbbb-cccc", "high")],
        },
        "wrapper": {"severity": "high", "via": ["left-pad"]},
        "tiny": {
            "severity": "low",
            "via": [advisory("GHSA-dddd-eeee-ffff", "low")],
        },
        "mid": {
            "severity": "moderate",
            "via": [advisory("GHSA-gggg-hhhh-iiii", "moderate")],
        },
    }
}


def test_npm_findings_name_high_advisories_only() -> None:
    found = audit_exceptions.npm_findings(REPORT, set())
    assert found == ["GHSA-aaaa-bbbb-cccc"]


def test_npm_finding_is_dropped_by_a_live_exception() -> None:
    assert audit_exceptions.npm_findings(REPORT, {"GHSA-aaaa-bbbb-cccc"}) == []


def test_npm_findings_of_an_empty_report() -> None:
    assert audit_exceptions.npm_findings({"vulnerabilities": {}}, set()) == []


def test_npm_findings_without_an_advisory_url_fall_back_to_the_title() -> None:
    report = {
        "vulnerabilities": {
            "x": {"severity": "critical", "via": [{"title": "Odd one", "severity": "critical"}]}
        }
    }
    assert audit_exceptions.npm_findings(report, set()) == ["Odd one"]


def test_main_check_fails_for_an_expired_exception(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = ENTRY.format(id="PYSEC-2026-1", ecosystem="pypi", review_by="2026-01-01")
    path = write(tmp_path, text)
    assert audit_exceptions.main(["check", str(path)], today=TODAY) == 1
    assert "PYSEC-2026-1" in capsys.readouterr().err


def test_main_ids_prints_live_ids_of_one_ecosystem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = ENTRY.format(id="PYSEC-2026-1", ecosystem="pypi", review_by="2027-03-01")
    text += ENTRY.format(id="GHSA-aaaa-bbbb-cccc", ecosystem="npm", review_by="2027-03-01")
    path = write(tmp_path, text)
    assert audit_exceptions.main(["ids", str(path), "pypi"], today=TODAY) == 0
    assert capsys.readouterr().out.split() == ["PYSEC-2026-1"]


def test_main_npm_reads_the_report_and_fails_on_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path, "")
    report = tmp_path / "report.json"
    report.write_text(json.dumps(REPORT), encoding="utf-8")
    assert audit_exceptions.main(["npm", str(path), str(report)], today=TODAY) == 1
    assert "GHSA-aaaa-bbbb-cccc" in capsys.readouterr().err


def test_main_npm_passes_when_every_finding_is_excepted(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        ENTRY.format(id="GHSA-aaaa-bbbb-cccc", ecosystem="npm", review_by="2027-03-01"),
    )
    report = tmp_path / "report.json"
    report.write_text(json.dumps(REPORT), encoding="utf-8")
    assert audit_exceptions.main(["npm", str(path), str(report)], today=TODAY) == 0
