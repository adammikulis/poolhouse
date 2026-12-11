"""The run-path test of the carried review, run where a work pass may run at all.

A review round reads its copy of the work's folder; when that copy is taken from the state before the work rather than from the folder as the
passes left it, a continued run's fix pass is told its own work is absent, writes it again, and the rounds end for want of progress. The folder
and a round's reading are tested over real files and the real `Folder`, here, and on the run's own path, in
`tests/test_agent_task_carried_review.py` — where the run-path test skips, for the harness refuses a session to a process under the runner of an
unattended agent (`isolation.ancestry.unattended`, which reads the process table and nothing else) — the fault this annotates is that its self-check ends
that way whatever its passes wrote. The work pass this test starts is a child of the pytest process, so the same test runs wherever pytest
itself stands under no runner."""

from itertools import pairwise

import psutil
import pytest
from agent_task_kit import (  # noqa: F401  (what `carried` resolves by name, in this module, as the carried test has them)
    detached,
    lead_node,
)
from node_kit import node_binary, workspace_node  # noqa: F401  (what `lead_node` is built on)

from poolhouse.isolation import ancestry
from tests.test_agent_task_carried_review import _carried, carried_fixture

carried = carried_fixture   # the run's harness, the same fixture the carried test names, resolved where it is named


def _runner_above() -> bool:
    """Whether the runner of an unattended agent (`ancestry.UNATTENDED`) stands above this process, at any depth — the one thing that stops a work
    pass from running a session (`isolation.require_attended`, which the harness makes of every pass). It is read of the *pytest* process, not of
    `ancestry.unattended()`, which answers of the process that asks it: every child of this test is a child of pytest, so where pytest stands under
    no runner, every pass of the run it starts may have a session, whatever the agent that started the run was. `detached` and `lead_node` are
    imported at the top for the same reason `carried` is named here: the fixture resolves them by name, in this module."""
    process = psutil.Process()
    while True:
        try:
            process = process.parent()
        except (psutil.Error, OSError):   # nothing above can be read
            return False
        if process is None:
            return False
        words = process.cmdline()
        if any(flag == "-m" and module in ancestry.UNATTENDED for flag, module in pairwise(words)):
            return True


@pytest.mark.timeout(600)
def test_a_later_round_reads_the_files_as_the_fix_pass_left_them_not_as_the_run_found_them(carried):
    """The fault on the run's own path, end to end; see `_carried`. It runs where the passes of the run may have sessions — wherever no runner of
    an unattended agent stands above the pytest process — and skips where one does, for then no pass of the run gets a session at all."""
    if _runner_above():
        pytest.skip("no pass of a run has a session under an unattended runner: the harness refuses it")
    _carried(carried)

