import pytest

from panoptes.store.folds import FOLD_AT, FOLD_WORDS, MAX_FOLD_SCAN, fold_key, fold_label

KEYS = {
    "repair": "obs:repair:sensor:unit_changed",
    "integration": "obs:integration:0123abcd",
    "device_offline": "obs:device_offline:fedc3210",
    "devices_offline": "obs:devices_offline:all",
    "automation_error": "obs:automation_error:automation.porch_light",
    "script_error": "obs:script_error:script.morning",
}


def key_of(
    key: str,
    *,
    source_id: int = 3,
    stream_id: int | None = None,
    kind: str = "observation",
    status: str = "new",
) -> str | None:
    return fold_key(source_id=source_id, stream_id=stream_id, kind=kind, key=key, status=status)


def test_the_bounds() -> None:
    assert (FOLD_AT, MAX_FOLD_SCAN) == (3, 500)
    assert set(FOLD_WORDS) == set(KEYS)


@pytest.mark.parametrize("check", sorted(KEYS))
def test_each_check_folds_by_source_check_and_status(check: str) -> None:
    assert key_of(KEYS[check]) == f"3:{check}:new"


def test_what_never_folds() -> None:
    repair = KEYS["repair"]
    assert key_of(repair, stream_id=7) is None
    assert key_of("log:repair:x", kind="log") is None
    assert key_of(repair, kind="log") is None
    assert key_of(repair, status="resolved") is None
    for key in ("obs:unreachable", "obs:silent", "obs:restart_loop:x", "obs:", "log:repair:x"):
        assert key_of(key) is None, key


def test_sources_and_statuses_are_apart() -> None:
    repair = KEYS["repair"]
    keys = {
        key_of(repair, source_id=3, status="new"),
        key_of(repair, source_id=4, status="new"),
        key_of(repair, source_id=3, status="worse"),
    }
    assert len(keys) == 3


@pytest.mark.parametrize(
    ("check", "label"),
    [
        ("repair", "12 repairs are open in Home Assistant"),
        ("integration", "12 integrations are not working in Home Assistant"),
        ("device_offline", "12 devices are offline in Home Assistant"),
        ("devices_offline", "Many devices of 12 integrations are offline in Home Assistant"),
        ("automation_error", "12 automations failed in Home Assistant"),
        ("script_error", "12 scripts failed in Home Assistant"),
    ],
)
def test_each_check_has_its_words(check: str, label: str) -> None:
    key = key_of(KEYS[check])
    assert key is not None
    assert fold_label(key, 12) == label
