from pathlib import Path

import pytest

from panoptes.config import load_settings
from panoptes.errors import StartupError


def test_defaults() -> None:
    s = load_settings({})
    assert (s.data_dir, s.host, s.port, s.log_level, s.web_dir) == (
        Path("/data"),
        "0.0.0.0",  # noqa: S104  (the deliberate default, see Settings.host)
        7266,
        "info",
        None,
    )
    assert s.database_path == Path("/data/panoptes.db")


def test_reads_prefixed_environment() -> None:
    # Only parsed, never opened, so the shared temporary directory is not a risk here.
    s = load_settings({"PANOPTES_PORT": "9000", "PANOPTES_DATA_DIR": "/tmp/p"})  # noqa: S108
    assert s.port == 9000 and s.data_dir == Path("/tmp/p")  # noqa: S108


@pytest.mark.parametrize("value", ["abc", "0", "70000", ""])
def test_invalid_port_is_one_plain_sentence(value: str) -> None:
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_PORT": value})
    assert "PANOPTES_PORT" in str(e.value) and repr(value) in str(e.value)
    assert "\n" not in str(e.value) and "Traceback" not in str(e.value)


def test_invalid_log_level_names_the_choices() -> None:
    with pytest.raises(StartupError) as e:
        load_settings({"PANOPTES_LOG_LEVEL": "loud"})
    assert str(e.value) == (
        "PANOPTES_LOG_LEVEL must be one of debug, info, warning or error (got 'loud')."
    )


def test_none_reads_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANOPTES_PORT", "9001")
    assert load_settings().port == 9001


def test_mapping_ignores_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANOPTES_PORT", "9001")
    assert load_settings({}).port == 7266
