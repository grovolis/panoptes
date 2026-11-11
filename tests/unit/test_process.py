import os
import subprocess
import sys

import pytest

from panoptes import process


def ended_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def test_this_process_has_not_gone() -> None:
    assert not process.has_gone(process.identity())


def test_a_process_that_ended_has_gone() -> None:
    assert process.has_gone({"pid": ended_pid(), "started": None})


def test_a_pid_now_used_by_a_process_started_at_another_time_has_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # As for the hub in a restarted container, which is pid 1 again.
    monkeypatch.setattr(process, "start_time", lambda pid: 2000)
    assert process.has_gone({"pid": os.getpid(), "started": 1000})
    assert not process.has_gone({"pid": os.getpid(), "started": 2000})


@pytest.mark.parametrize("pid", [None, "1", True, 0, -5])
def test_an_owner_that_names_no_process_is_not_taken_for_gone(pid: object) -> None:
    assert not process.has_gone({"pid": pid, "started": None})


def test_start_time_reads_proc_where_there_is_one(tmp_path: object) -> None:
    started = process.start_time(os.getpid())
    if os.path.exists(f"/proc/{os.getpid()}/stat"):
        assert isinstance(started, int) and started > 0
    else:
        assert started is None


def test_the_identity_names_the_boot_and_the_pid_namespace_where_proc_says() -> None:
    mine = process.identity()
    if os.path.exists("/proc/sys/kernel/random/boot_id"):
        assert isinstance(mine["boot"], str) and mine["boot"]
        assert isinstance(mine["pid_ns"], int)
    else:
        assert mine["boot"] is None and mine["pid_ns"] is None


def test_a_lease_is_from_this_place_only_if_host_boot_and_namespace_all_match() -> None:
    mine = {"host": "h", "boot": "b", "pid_ns": 1, "pid": 5}
    assert process.same_place({"host": "h", "boot": "b", "pid_ns": 1, "pid": 9}, mine)
    assert not process.same_place({"host": "h", "boot": "b", "pid_ns": 2}, mine)
    assert not process.same_place({"host": "h", "pid_ns": 1}, mine)
    assert not process.same_place({"host": "g", "boot": "b", "pid_ns": 1}, mine)
