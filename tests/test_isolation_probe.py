"""The probe's own attempts leave the process they try as they found it."""

from __future__ import annotations

import subprocess
import sys

import psutil

from poolhouse.isolation import probe
from poolhouse.platform import start_process


def test_a_trace_the_system_allows_is_waited_for_and_let_go(monkeypatch):
    """A computer that refuses the attach cannot show the release, so the system library is stood in for here: it allows the attach, and the
    attempt must then wait for the stop and detach with no signal."""
    calls: list[tuple[int, int, object]] = []

    class Allowing:
        def __init__(self):
            def ptrace(request, pid, address, data):
                calls.append((request, pid, data))
                return 0
            self.ptrace = ptrace

    monkeypatch.setattr(probe, "libc", Allowing)
    monkeypatch.setattr(probe.os, "waitpid", lambda pid, options: calls.append((-1, pid, options)) or (pid, 0))
    attach, detach = (10, 11) if probe.DARWIN else (16, 17)

    assert probe.ptrace(4242) == 0
    assert calls == [(attach, 4242, None), (-1, 4242, 0), (detach, 4242, None)]


def test_a_trace_that_got_through_lets_the_process_go_again():
    """An unconfined probe that can attach to its launcher must not leave it stopped: a stopped launcher never reads the answer, so the proof
    that should report the hole hangs instead. Where the system refuses the attach there is nothing to let go."""
    target = start_process([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    try:
        probe.ptrace(target.pid)
        assert psutil.Process(target.pid).status() not in (psutil.STATUS_STOPPED, psutil.STATUS_TRACING_STOP)
        target.stdin.close()
        assert target.wait(timeout=30) == 0
    finally:
        target.kill()
        target.wait()
