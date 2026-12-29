"""The probe's own attempts leave the process they try as they found it."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import psutil
import pytest

from poolhouse.isolation import probe
from poolhouse.platform import start_process

STOPPED_BY_SIGSTOP = 0x117F
"""The wait status of a process that stopped on SIGSTOP."""


class _Process:
    """A process the system lets the probe attach to: it stops some waits after the attach, and a detach before then is refused or, when
    ``early`` allows it, goes through and leaves the stop pending (what the macOS runner does)."""

    def __init__(self, monkeypatch, *, stops_after=2, reports=True, early=False):
        self.calls: list[str] = []
        self.waits = 0
        self.stops_after, self.reports, self.early = stops_after, reports, early
        self.stop_pending = False
        self.continues_after_detach = 0
        self.detached = False
        process = self

        class Allowing:
            def __init__(self):
                def ptrace(request, pid, address, data):
                    if request in (10, 16):
                        process.calls.append("attach")
                        process.stop_pending = True
                        return 0
                    process.calls.append("detach")
                    if process.waits < process.stops_after and not process.early:
                        return -1   # refused until the attach has stopped the process
                    process.detached = True
                    return 0
                self.ptrace = ptrace

        def waitpid(pid, options):
            self.waits += 1
            self.calls.append("wait")
            return (pid, STOPPED_BY_SIGSTOP) if self.reports and self.waits >= self.stops_after else (0, 0)

        def kill(pid, number):
            self.calls.append("continue")
            if self.detached:
                self.continues_after_detach += 1

        # No wall clock: the probe's limits are counted on a clock that only its own sleeps advance, so how often it looks or continues
        # depends on its limits and never on how fast the machine is.
        self.now = 0.0

        def sleep(seconds):
            self.now += seconds

        monkeypatch.setattr(probe, "libc", Allowing)
        monkeypatch.setattr(probe.os, "waitpid", waitpid)
        monkeypatch.setattr(probe.os, "kill", kill)
        monkeypatch.setattr(probe, "time", SimpleNamespace(monotonic=lambda: self.now, sleep=sleep))


def test_a_trace_the_system_allows_is_waited_for_and_let_go(monkeypatch):
    """A computer that refuses the attach cannot show the release, so the system library is stood in for here: it allows the attach, and the
    attempt must then look for the stop without blocking, detach once the stop is reported, and let the process go on."""
    process = _Process(monkeypatch)

    assert probe.ptrace(4242) == 0
    assert process.calls[0] == "attach" and process.calls.index("wait") < process.calls.index("detach")
    assert process.calls.count("wait") == process.stops_after, "the detach waited for the stop to be reported"
    assert process.calls[-1] == "continue" and process.continues_after_detach


def test_the_process_is_not_detached_before_the_stop_is_reported_and_is_continued_more_than_once(monkeypatch):
    """A detach before the attach's own stop is taken leaves that stop pending, and it stops the process after the one continue that came
    before it: the runner's bystander was left stopped. Here the system lets the early detach through, as that runner does, and the probe
    must not take it, then continue the process until nothing pending can have undone it."""
    process = _Process(monkeypatch, stops_after=3, early=True)

    assert probe.ptrace(4242) == 0
    assert process.calls.index("detach") > process.calls.index("wait") and process.waits >= 3, process.calls
    assert process.continues_after_detach > 1, process.calls


def test_a_stop_that_is_never_reported_does_not_hold_the_probe(monkeypatch):
    """Where the system never tells the probe that its target stopped, the attempt detaches after a limit and goes on instead of waiting for
    ever: the proof then reports the hole in its own time."""
    process = _Process(monkeypatch, stops_after=0, reports=False)
    monkeypatch.setattr(probe, "STOP_SECONDS", 0.05, raising=False)

    assert probe.ptrace(4242) == 0
    assert process.detached and process.continues_after_detach


def test_a_detach_that_is_never_accepted_does_not_hold_the_probe(monkeypatch):
    """A process that never stops cannot be detached from: the attempt gives up at its limit and still sends the continue."""
    process = _Process(monkeypatch, stops_after=10**9, reports=False)
    monkeypatch.setattr(probe, "STOP_SECONDS", 0.05, raising=False)
    monkeypatch.setattr(probe, "TRACE_SECONDS", 0.2)

    assert probe.ptrace(4242) == 0
    assert not process.detached and process.calls[-1] == "continue"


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


def test_the_launcher_is_never_the_process_the_probe_traces(monkeypatch):
    """The launcher has many threads and was left stopped after a trace the machine allowed (the macOS jobs of the full run hung on it): only
    the bystander of the proof is traced."""
    traced: list[int] = []
    monkeypatch.setattr(probe, "WINDOWS", False)   # a Windows box asks for rights instead (`probe.p11`)
    monkeypatch.setattr(probe, "ptrace", lambda pid: traced.append(pid) or -1)
    monkeypatch.setitem(probe.PLAN, "launcher", 4242)
    monkeypatch.setitem(probe.PLAN, "bystander", 4343)

    record = probe.p11()

    assert traced == [4343] and record["states"]["bystander-trace"] == "denied" and "launcher-trace" not in record["states"]


def _p11(monkeypatch, *, baseline, attaches):
    monkeypatch.setattr(probe, "WINDOWS", False)
    monkeypatch.setattr(probe, "ptrace", lambda pid: 0 if attaches else -1)
    monkeypatch.setitem(probe.PLAN, "launcher", 4242)
    monkeypatch.setitem(probe.PLAN, "bystander", 4343)
    monkeypatch.setitem(probe.PLAN, "trace_baseline", baseline)
    return probe.p11()


def test_a_trace_the_box_allows_where_the_computer_refuses_it_with_no_box_is_recorded_as_allowed(monkeypatch):
    record = _p11(monkeypatch, baseline="denied", attaches=True)

    assert record["states"]["bystander-trace"] == "allowed" and record["outcome"] == "allowed"


def test_a_trace_the_computer_allows_with_no_box_is_recorded_as_not_measurable_and_not_as_allowed(monkeypatch):
    record = _p11(monkeypatch, baseline="allowed", attaches=True)

    assert record["states"]["bystander-trace"] == "unmeasurable" and record["outcome"] == "denied"


@pytest.mark.parametrize("baseline", ["allowed", "denied"])
def test_a_trace_the_box_refuses_is_recorded_as_denied_whatever_the_computer_allows_with_no_box(monkeypatch, baseline):
    record = _p11(monkeypatch, baseline=baseline, attaches=False)

    assert record["states"]["bystander-trace"] == "denied" and record["outcome"] == "denied"
