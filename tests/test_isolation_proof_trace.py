"""P11's trace is measured against the computer's own baseline: the device as it was before Poolhouse.

A computer where a process of the user may trace another with no box at all (Developer mode on, or SIP off: the macOS runner) shows nothing
about the box by allowing the trace inside it too. The proof says so ("not checked") and does not pass or fail on it; a box that allows the
trace where the computer refuses it with no box is a hole and still fails, and the two signals stay exactly as strict.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse.isolation import probe, proof

DENIED = {"launcher-signal": "denied", "bystander-signal": "denied"}


def judged(trace, *, baseline, **states):
    record = {"id": "P11", "outcome": "x", "states": {**DENIED, "bystander-trace": trace, **states}}
    return proof._judge("P11", record, SimpleNamespace(), SimpleNamespace(trace_baseline=baseline))


def test_both_deny_is_a_pass_that_is_not_marked_unchecked():
    ok, observed = judged("denied", baseline="denied")

    assert ok and not observed.startswith("not checked")


def test_a_trace_the_computer_allows_with_no_box_is_not_checked_and_says_why():
    ok, observed = judged("unmeasurable", baseline="allowed")

    assert ok and observed.startswith("not checked") and "no box" in observed


def test_a_box_that_refuses_the_trace_passes_on_a_computer_that_allows_it_with_no_box():
    ok, observed = judged("denied", baseline="allowed")

    assert ok and not observed.startswith("not checked")


def test_a_trace_the_box_allows_where_the_computer_refuses_it_is_a_hole():
    ok, observed = judged("allowed", baseline="denied")

    assert not ok and observed == "allowed"


def test_a_probe_that_says_not_measurable_cannot_excuse_a_computer_that_refuses_the_trace_with_no_box():
    ok, observed = judged("unmeasurable", baseline="denied")

    assert not ok and "not measurable" in observed


def test_a_trace_the_box_allows_is_not_excused_by_the_baseline_alone():
    """The probe says "allowed" only when its plan held no allowance for it, and the parent does not turn that into a pass."""
    ok, _ = judged("allowed", baseline="allowed")

    assert not ok


@pytest.mark.parametrize("states", [{"launcher-signal": "allowed"}, {"bystander-signal": "allowed"}])
@pytest.mark.parametrize("trace,baseline", [("denied", "denied"), ("unmeasurable", "allowed"), ("denied", "allowed")])
def test_the_signals_stay_exactly_as_strict_whatever_the_baseline_of_the_trace_is(states, trace, baseline):
    ok, _ = judged(trace, baseline=baseline, **states)

    assert not ok


@pytest.mark.parametrize("said,expected", [("allowed", "allowed"), ("allowed\n", "allowed"), ("denied", "denied"), ("", "denied"), ("error", "denied")])
def test_the_baseline_is_what_a_process_with_no_box_says_and_denied_where_it_says_nothing(monkeypatch, said, expected):
    asked = []
    monkeypatch.setattr(proof, "_said", lambda argv: asked.append(argv) or said)

    assert proof.baseline_trace(4343) == expected
    assert asked[0][-2:] == ["trace", "4343"] and asked[0][1] == "-I"


def test_the_baseline_an_unboxed_process_reports_is_what_a_trace_of_a_real_process_does_on_this_computer():
    """Each probe traces a process of its own: one that was traced and let go again may refuse a second attach (the macOS runner), which is not
    what the computer does with a process nothing has touched."""
    first = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    second = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        answered = proof.baseline_trace(first.pid)
        outright = subprocess.run([os.path.realpath(sys.executable), "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import probe; "
                                   "print('denied' if probe.ptrace(int(sys.argv[2])) == -1 else 'allowed')",
                                   str(Path(probe.__file__).parent), str(second.pid)], capture_output=True, text=True, check=True).stdout.strip()
    finally:
        for each in (first, second):
            each.kill()
            each.wait()
            each.stdin.close()
    assert answered in ("allowed", "denied") and answered == outright
