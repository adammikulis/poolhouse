"""A received test run is ended when it spends more than it may of processes, memory or scratch disk, and what the watch says is true.

The runs are real processes in a real process group, owned through `shard_run.execute`; the caps are made small so that a runaway is small.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from poolhouse.fleet import shard_exec, shard_limits, shard_run

SLEEPS = "import subprocess, sys, time; held = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']) for _ in range(16)]; time.sleep(60)"
MEMORY = "import time; held = bytearray(b'\\x01') * (160 << 20); time.sleep(60)"
DISK = ("import pathlib, time\n"
        "folder = pathlib.Path(sys.argv[1])\n"
        "for n in range(400):\n"
        "    (folder / f'fill{n}').write_bytes(b'x' * (1 << 20))\n"
        "    time.sleep(0.01)\n"
        "time.sleep(60)\n")


def run(tmp_path: Path, program: str, caps: shard_limits.Caps, *args: str, **more: Any) -> tuple[int, str, float]:
    """Run ``program`` as a run; ``more``: `seconds`, `cancel` (an event), `scratch` (a folder) and `group_file`."""
    tree = tmp_path / "tree"
    tree.mkdir(exist_ok=True)
    log = tmp_path / "output.log"
    began = time.monotonic()
    limit = shard_run.Limit(more.get("seconds", 60), more.get("cancel") or threading.Event(), caps, more.get("scratch") or tmp_path, None,
                            more.get("group_file"), tuple(more.get("also", ())))
    code = shard_run.execute([sys.executable, "-c", program, *args], tree, {"PATH": "/usr/bin:/bin"}, log, limit)
    return code, log.read_text(errors="replace"), time.monotonic() - began


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows executor is held by a Job object whose caps the node sets (shard/proc.rs)")
def test_a_run_that_starts_more_processes_than_it_may_is_ended_and_says_so(tmp_path):
    code, output, took = run(tmp_path, SLEEPS, shard_limits.Caps(processes=6))
    assert code == shard_limits.LIMITED, output
    assert "processes at once, more than the 6 it may" in output, output
    assert took < 30, took


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows executor is held by a Job object whose caps the node sets (shard/proc.rs)")
def test_a_run_that_holds_more_memory_than_it_may_is_ended_and_says_so(tmp_path):
    code, output, took = run(tmp_path, MEMORY, shard_limits.Caps(memory=64 << 20))
    assert code == shard_limits.LIMITED, output
    assert "MiB of memory, over the 64 MiB it may" in output, output
    assert took < 30, took


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows executor is held by a Job object whose caps the node sets (shard/proc.rs)")
def test_a_run_that_fills_its_scratch_disk_is_ended_and_says_so(tmp_path):
    scratch = tmp_path / "fill"
    scratch.mkdir()
    code, output, took = run(tmp_path, "import sys\n" + DISK, shard_limits.Caps(disk=8 << 20), str(scratch))
    assert code == shard_limits.LIMITED, output
    assert "scratch folder holds" in output and "over the 8 MiB it may" in output, output
    assert took < 30, took


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows executor is held by a Job object whose caps the node sets (shard/proc.rs)")
def test_a_run_inside_its_caps_is_not_touched(tmp_path):
    code, output, _ = run(tmp_path, "print('fine')", shard_limits.Caps(processes=64, memory=1 << 30, disk=1 << 30))
    assert code == 0 and "fine" in output


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows executor is held by a Job object whose caps the node sets (shard/proc.rs)")
def test_the_caps_of_this_device_are_what_the_device_has(tmp_path):
    caps = shard_limits.caps_for(tmp_path)
    assert caps.processes == shard_limits.MOST_PROCESSES == 1024
    assert caps.memory > 0 and caps.memory <= shard_limits.physical_memory() // 2
    assert caps.disk > 0


def test_the_reading_counts_the_processes_and_the_memory_of_one_tree():
    here = shard_limits.group_usage(os.getpid())
    assert here is not None and here[0] >= 1 and here[1] > 0, here
    assert shard_limits.group_usage(2**22 + 1) == (0, 0), "a process nobody runs has no tree"


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows executor is held by a Job object whose caps the node sets (shard/proc.rs)")
def test_the_run_says_where_its_own_session_is_for_the_node_that_must_end_it_by_force(tmp_path):
    group = tmp_path / "run.group"
    group.write_text("starting")
    seen: list[tuple[int, bool]] = []

    def look() -> None:
        until = time.monotonic() + 20
        while time.monotonic() < until:
            text = group.read_text()
            if text.isdigit():
                pid = int(text)
                seen.append((pid, os.getsid(pid) == pid and os.getpgid(pid) == pid))  # while the run goes: a live leader of a session of its own
                return
            time.sleep(0.02)

    looking = threading.Thread(target=look)
    looking.start()
    code, output, _ = run(tmp_path, "import time; time.sleep(1.5)", shard_limits.Caps(), group_file=group)
    looking.join()
    assert code == 0, output
    assert len(seen) == 1 and seen[0][1], f"the group was not said while the run went, or is not a session of its own: {seen}"


@pytest.mark.skipif(sys.platform == "win32", reason="the walk is the same on Windows; the files are made here the POSIX way")
def test_a_run_that_leaves_very_many_files_does_not_delay_its_cancel_or_its_time_limit(tmp_path, monkeypatch):
    """A real folder of files, walked by the real walk on a disk that answers slowly (each folder takes a fifth of a second to list, as one on a
    stalled network disk or with millions of entries does): the cancel of the run is not made to wait for the walk."""
    scratch = tmp_path / "many"
    for number in range(15):
        folder = scratch / f"d{number}"
        folder.mkdir(parents=True)
        for file in range(200):
            (folder / f"f{file}").touch()
    listing = os.scandir

    def slow(path):
        time.sleep(0.2)
        return listing(path)

    monkeypatch.setattr(shard_limits.os, "scandir", slow)
    began = time.monotonic()
    shard_limits.tree_bytes(scratch)
    walk = time.monotonic() - began
    assert walk >= 3.0, f"the folder takes {walk:.2f}s to walk"
    cancel = threading.Event()
    cancel.set()
    code, _, took = run(tmp_path, "import time; time.sleep(60)", shard_limits.Caps(disk=1 << 40), cancel=cancel, scratch=scratch)
    assert code == 130
    assert took < walk / 2, f"the cancel waited {took:.2f}s for a folder that takes {walk:.2f}s to walk"


def test_a_folder_with_more_files_than_a_run_may_leave_is_over_the_cap_whatever_they_weigh(tmp_path):
    scratch = tmp_path / "files"
    scratch.mkdir()
    for number in range(40):
        (scratch / f"f{number}").touch()
    assert shard_limits.measure(scratch, most_files=10)[1] > 10, "the count stops past the cap, over it already"
    assert shard_limits.measure(scratch, most_files=1000) == (0, 40) or shard_limits.measure(scratch, most_files=1000)[1] == 40


def test_the_end_of_the_control_pipe_cancels_the_run_because_the_node_that_held_it_is_gone():
    read, write = os.pipe()
    cancel = threading.Event()
    with os.fdopen(read, "rb", buffering=0) as stream:
        looking = threading.Thread(target=shard_exec.watch_control, args=(stream, cancel))
        looking.start()
        assert not cancel.wait(0.3), "nothing has happened to the pipe yet"
        os.close(write)
        looking.join(10)
        assert cancel.is_set(), "the other end of the pipe closed and the run was left going"


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows executor is held by a Job object whose caps the node sets (shard/proc.rs)")
def test_the_file_that_says_where_the_runs_group_is_goes_when_the_run_is_reaped(tmp_path):
    group = tmp_path / "run.group"
    group.write_text("starting")
    code, output, _ = run(tmp_path, "pass", shard_limits.Caps(), group_file=group)
    assert code == 0, output
    assert not group.exists(), "the file still names a number the executor has let go"


def test_what_a_run_writes_in_a_second_folder_of_its_own_counts_against_the_same_caps(tmp_path):
    other = tmp_path / "temp"
    other.mkdir()
    program = ("import pathlib, sys, time\n"
               "for number in range(150):\n"
               "    (pathlib.Path(sys.argv[1]) / f'f{number}').write_bytes(b'x' * (1 << 20))\n"
               "    time.sleep(0.02)\n")
    code, output, _ = run(tmp_path, program, shard_limits.Caps(disk=8 << 20), str(other), scratch=tmp_path / "scratch", also=(other,))
    assert code == shard_limits.LIMITED, f"the second folder was not counted: {code} {output}"
    assert "scratch folder holds" in output, output


def test_a_slow_walk_reports_what_it_has_found_so_far_and_not_what_the_walk_before_it_found(tmp_path, monkeypatch):
    scratch = tmp_path / "walked"
    for number in range(10):
        folder = scratch / f"d{number}"
        folder.mkdir(parents=True)
        (folder / "f").write_bytes(b"x" * (1 << 20))
    listing = os.scandir

    def slow(path):
        time.sleep(0.3)
        return listing(path)

    monkeypatch.setattr(shard_limits.os, "scandir", slow)
    watch = shard_limits.Watch(shard_limits.Caps(disk=1 << 40), 1, scratch, time.monotonic)
    watch.breach()
    time.sleep(1.2)
    try:
        assert watch.walk is not None and watch.walk.is_alive(), "the walk is still going"
        assert watch.used > 0, "the walk found files already and reported none"
    finally:
        watch.close()
