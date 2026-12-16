from pathlib import Path

import pytest

from release_version import BadRelease, Release, check, main

IMAGE = "ghcr.io/grovolis/panoptes"


def write(
    tmp_path: Path,
    version: str,
    changelog: str,
    pan: str | None = None,
    pinned: str = "0.1",
    exact: str = "0.1.0",
) -> Path:
    (tmp_path / "compose.yaml").write_text(
        f"services:\n  panoptes:\n    image: {IMAGE}:{pinned}\n  #   image: {IMAGE}:{exact}\n",
        encoding="utf-8",
    )
    for document in ("README.md", "SECURITY.md", "docs/agents.md"):
        (tmp_path / document).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / document).write_text(f"    image: {IMAGE}:{exact}\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "panoptes"\nversion = "{version}"\n', encoding="utf-8"
    )
    (tmp_path / "clients" / "cli").mkdir(parents=True, exist_ok=True)
    (tmp_path / "clients" / "cli" / "pyproject.toml").write_text(
        f'[project]\nname = "panoptes-cli"\nversion = "{pan or version}"\n', encoding="utf-8"
    )
    (tmp_path / "CHANGELOG.md").write_text(f"# Changelog\n\n{changelog}", encoding="utf-8")
    return tmp_path


def test_a_final_release(tmp_path: Path) -> None:
    root = write(tmp_path, "0.1.0", "## [0.1.0] - 2026-12-20\n")
    assert check("v0.1.0", root) == Release("0.1.0", "0.1", False)


def test_a_release_candidate_needs_no_changelog_section(tmp_path: Path) -> None:
    root = write(tmp_path, "0.1.0rc1", "## [Unreleased]\n")
    assert check("v0.1.0-rc.1", root) == Release("0.1.0-rc.1", "0.1", True)


@pytest.mark.parametrize(
    "tag", ["v0.1", "0.1.0", "v0.1.0-beta.1", "v0.1.0-rc", "v01.1.0", "v0.1.0-rc.0"]
)
def test_a_malformed_tag_is_refused(tmp_path: Path, tag: str) -> None:
    with pytest.raises(BadRelease, match=r"vX\.Y\.Z or vX\.Y\.Z-rc\.N"):
        check(tag, write(tmp_path, "0.1.0", "## [0.1.0]\n"))


def test_a_version_that_differs_is_refused(tmp_path: Path) -> None:
    with pytest.raises(BadRelease, match=r"pyproject\.toml says 0\.1\.0\.dev0, the tag 0\.1\.0"):
        check("v0.1.0", write(tmp_path, "0.1.0.dev0", "## [0.1.0]\n"))


def test_a_candidate_needs_the_python_spelling(tmp_path: Path) -> None:
    with pytest.raises(BadRelease, match=r"0\.1\.0rc1"):
        check("v0.1.0-rc.1", write(tmp_path, "0.1.0-rc.1", ""))


def test_pan_is_released_at_the_same_version(tmp_path: Path) -> None:
    with pytest.raises(
        BadRelease,
        match=r"clients/cli/pyproject\.toml says 0\.0\.9, the tag 0\.1\.0; set it to 0\.1\.0",
    ):
        check("v0.1.0", write(tmp_path, "0.1.0", "## [0.1.0]\n", pan="0.0.9"))


def test_a_candidate_of_pan_needs_the_python_spelling_too(tmp_path: Path) -> None:
    with pytest.raises(BadRelease, match=r"clients/cli/pyproject\.toml says 0\.1\.0, the tag"):
        check("v0.1.0-rc.1", write(tmp_path, "0.1.0rc1", "", pan="0.1.0"))


def test_a_final_release_needs_its_changelog_section(tmp_path: Path) -> None:
    with pytest.raises(BadRelease, match=r"CHANGELOG\.md has no \[0\.1\.0\] section"):
        check("v0.1.0", write(tmp_path, "0.1.0", "## [Unreleased]\n\n- 0.1.0 is coming\n"))


def test_a_final_release_needs_compose_on_its_minor(tmp_path: Path) -> None:
    with pytest.raises(BadRelease, match=r"compose\.yaml does not run ghcr\.io/\S+:0\.2"):
        check("v0.2.0", write(tmp_path, "0.2.0", "## [0.2.0]\n", exact="0.2.0"))


def test_a_final_release_refuses_an_image_of_another_version(tmp_path: Path) -> None:
    with pytest.raises(
        BadRelease, match=r"compose\.yaml names ghcr\.io/grovolis/panoptes:0\.1\.0, not 0\.2\.0"
    ):
        check("v0.2.0", write(tmp_path, "0.2.0", "## [0.2.0]\n", pinned="0.2"))


def test_a_candidate_leaves_the_image_references_alone(tmp_path: Path) -> None:
    root = write(tmp_path, "0.2.0rc1", "")
    assert check("v0.2.0-rc.1", root) == Release("0.2.0-rc.1", "0.2", True)


def test_the_command_prints_the_outputs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = write(tmp_path, "0.1.0", "## [0.1.0]\n")
    assert main(["v0.1.0", "--root", str(root)]) == 0
    assert capsys.readouterr().out == "version=0.1.0\nminor=0.1\nprerelease=false\n"


def test_the_command_fails_with_the_sentence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["v0.1", "--root", str(write(tmp_path, "0.1.0", ""))]) == 1
    assert "vX.Y.Z or vX.Y.Z-rc.N" in capsys.readouterr().err
