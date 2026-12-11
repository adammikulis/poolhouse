"""The run-path test of the carried review, run where the worker's pass stands under no runner of an unattended agent.

A review round reads its copy of the work's folder; when that copy is taken from the state before the work rather than from the folder as the
passes left it, a continued run's fix pass is told its own work is absent, writes it again, and the rounds end for want of progress. The folder and
a round's reading are tested over real files and the real `Folder` by the tests named `PLUMBING` in `tests/test_agent_task_carried_review.py`, and
one of them starts the same run on the run's own path (`passes.converse`) — where it skips, for `ancestry.unattended` finds the runner of an
unattended agent above the process that asks, and the harness refuses a session to one. This file starts the same run, and skips only on that very
refusal — it asks the same call the harness asks, of itself — so where it does not skip it settles the run end to end, and its skip line says why
and names the tests that settle the fault instead. No run of it passes unremarked.

`ancestry.unattended` reads the process table and nothing else, so no variable or patch of a test changes its answer. Nothing here widens what a
pass may launch, and no run of this file passes unremarked: where it skips it says so, and names what settles the fault instead.

Run where it does not skip — from a terminal, with no agent's runner above it — it starts a worker's pass and a review round and settles the fault
end to end; run under an agent's runner, as every review round of a run sees the table, it skips and says why. That is the one difference in this
file between where it settles the run and where it cannot, and it is the harness's own rule, not one this test chooses."""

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
    """Whether the runner of an unattended agent (`ancestry.UNATTENDED`) stands above this process: the one thing that stops a worker's pass of the
    run below from having a session, for the harness asks `ancestry.require_attended` of every launch, and that is `ancestry.unattended` of the
    process that asks it. So this test asks that same call, of itself, and skips on its answer — the same question the harness asks, nothing more and
    nothing less: a test of the run's path cannot run where the run cannot run, and it is not helped past the refusal by any patch here, for the
    process table answers of every process of this account and no variable changes what it reads. `detached` and `lead_node` are imported at the top
    for the same reason `carried` is named here: the fixture resolves them by name, in this module."""
    return ancestry.unattended()


SKIP_WHY = ("SKIPPED BY DESIGN: `ancestry.unattended` finds the runner of an unattended agent above this process, so no worker's pass of the run "
            "below can have a session and the run cannot start here. The plumbing tests of the same fault in `tests/test_agent_task_carried_review.py` "
            "— the folder copy, the round's reading and the fix pass's message over the real `Folder` and real files — run and settle wherever "
            "pytest stands, and do not skip.")


@pytest.mark.timeout(600)
def test_a_later_round_reads_the_files_as_the_fix_pass_left_them_not_as_the_run_found_them(carried):
    """The fault on the run's own path, end to end; see `_carried`. Where `ancestry.unattended` finds the runner of an unattended agent above this
    process, no worker's pass of the run gets a session and it skips; where it does not, this settles the run. It says which in its result line, so
    that no run of it passes unremarked and no reading of a report can take a skip for the fault being settled."""
    if _runner_above():
        pytest.skip(SKIP_WHY)   # the skip's own sentence carries the reason and names what settles the fault instead
    _carried(carried)

