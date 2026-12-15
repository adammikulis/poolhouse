"""The probe's own attempts leave the process they try as they found it."""

from __future__ import annotations

import subprocess
import sys

import psutil
import pytest

from poolhouse.isolation import probe
from poolhouse.platform import start_process


def test_a_trace_the_system_allows_is_waited_for_and_let_go(monkeypatch):
    """A computer that refuses the attach cannot show the release, so the system library is stood in for here: it allows the attach, and the
    attempt must then look for the stop without blocking, detach, and let the process go on."""
    calls: list[tuple[int, int, object]] = []

    class Allowing:
        def __init__(self):
            def ptrace(request, pid, address, data):
                calls.append((request, pid, data))
                return 0
            self.ptrace = ptrace

    monkeypatch.setattr(probe, "libc", Allowing)
    monkeypatch.setattr(probe.os, "waitpid", lambda pid, options: calls.append((-1, pid, options)) or (pid, 0))
    monkeypatch.setattr(probe.os, "kill", lambda pid, number: calls.append((-2, pid, number)))
    attach, detach = (10, 11) if probe.DARWIN else (16, 17)

    assert probe.ptrace(4242) == 0
    assert calls == [(attach, 4242, None), (-1, 4242, probe.os.WNOHANG | probe.os.WUNTRACED), (detach, 4242, None),
                     (-2, 4242, probe.signal.SIGCONT)]


def test_a_stop_that_is_never_reported_does_not_hold_the_probe(monkeypatch):
    """Where the system never tells the probe that its target stopped (the macOS CI runner), the attempt gives up after a limit and goes on
    instead of waiting for ever: the proof then reports the hole in its own time."""
    calls: list[str] = []

    class Refusing:
        def __init__(self):
            def ptrace(request, pid, address, data):
                calls.append("attach" if request in (10, 16) else "detach")
                return 0 if request in (10, 16) else -1   # the detach is refused: the process never stopped
            self.ptrace = ptrace

    monkeypatch.setattr(probe, "libc", Refusing)
    monkeypatch.setattr(probe, "TRACE_SECONDS", 0.2)
    monkeypatch.setattr(probe.os, "waitpid", lambda pid, options: (0, 0))
    monkeypatch.setattr(probe.os, "kill", lambda pid, number: calls.append("continue"))

    assert probe.ptrace(4242) == 0
    assert calls[0] == "attach" and calls[-1] == "continue" and "detach" in calls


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
    monkeypatch.setattr(probe, "ptrace", lambda pid: traced.append(pid) or -1)
    monkeypatch.setitem(probe.PLAN, "launcher", 4242)
    monkeypatch.setitem(probe.PLAN, "bystander", 4343)

    record = probe.p11()

    assert traced == [4343] and record["states"]["bystander-trace"] == "denied" and "launcher-trace" not in record["states"]


def _p11(monkeypatch, *, baseline, attaches):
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
