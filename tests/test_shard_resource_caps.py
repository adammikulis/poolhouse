"""A received test run is ended when it spends more than it may of processes, memory or scratch disk, and what the watch says is true.

The runs are real processes in a real process group, owned through `shard_run.execute`; the caps are made small so that a runaway is small.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from poolhouse.fleet import shard_limits, shard_run

SLEEPS = "import subprocess, sys, time; held = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']) for _ in range(16)]; time.sleep(60)"
MEMORY = "import time; held = bytearray(b'\\x01') * (160 << 20); time.sleep(60)"
DISK = ("import pathlib, time\n"
        "folder = pathlib.Path(sys.argv[1])\n"
        "for n in range(400):\n"
        "    (folder / f'fill{n}').write_bytes(b'x' * (1 << 20))\n"
        "    time.sleep(0.01)\n"
        "time.sleep(60)\n")


def run(tmp_path: Path, program: str, caps: shard_limits.Caps, *args: str, seconds: int = 60) -> tuple[int, str, float]:
    tree = tmp_path / "tree"
    tree.mkdir(exist_ok=True)
    log = tmp_path / "output.log"
    began = time.monotonic()
    code = shard_run.execute([sys.executable, "-c", program, *args], tree, {"PATH": "/usr/bin:/bin"}, log,
                             shard_run.Limit(seconds, threading.Event(), caps, tmp_path))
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
