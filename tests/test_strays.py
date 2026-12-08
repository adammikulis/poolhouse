"""A process that outlives its owner or the runtime it runs from is found, named and, when it is a test's, stopped (`poolhouse.strays`).

The processes here are real ones: a sleeper that carries the command line of a node supervisor (the process list is what the scan reads, and
what a supervisor that leaked looks like in it), started in a temporary folder the way a test starts its node.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from poolhouse import runtime_age, strays

SLEEP = "import time; time.sleep(300)"


def sleeper(*words: str, program: str = "") -> subprocess.Popen:
    """A real process that sleeps and whose command line ends in ``words``."""
    return subprocess.Popen([program or sys.executable, "-c", SLEEP, *words], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


def supervisor_of(state: Path, owner: int | None) -> subprocess.Popen:
    return sleeper("-m", "poolhouse.node_launch", "supervise", "--state", str(state), *(["--parent-pid", str(owner)] if owner else []))


def gone_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


@pytest.fixture
def children():
    started: list[subprocess.Popen] = []
    yield started
    for child in started:
        child.kill()
        child.wait()


def found(pid: int, **options) -> list[strays.Stray]:
    return [each for each in strays.scan(default=Path("/nonexistent/default"), **options) if each.pid == pid]


def test_a_supervisor_whose_owner_has_exited_is_a_stray_that_is_stopped(tmp_path, children):
    state = tmp_path / "node"
    state.mkdir()
    leaked = supervisor_of(state, gone_pid())
    children.append(leaked)
    [stray] = found(leaked.pid, temp_after_s=3600.0)
    assert stray.safe and "has exited" in stray.why and stray.ends == f"kill {leaked.pid}"
    assert [each.pid for each in strays.stop([stray], grace_s=5)] == [leaked.pid]
    assert leaked.wait(timeout=10) is not None


def test_a_supervisor_with_a_live_owner_on_a_folder_that_exists_is_not_a_stray(tmp_path, children):
    state = tmp_path / "node"
    state.mkdir()
    owned = supervisor_of(state, os.getpid())
    children.append(owned)
    assert found(owned.pid) == []
    assert [each.pid for each in strays.stop(found(owned.pid))] == []


def test_a_supervisor_whose_state_folder_is_gone_is_a_stray(tmp_path, children):
    state = tmp_path / "node"
    gone = supervisor_of(state, os.getpid())
    children.append(gone)
    [stray] = found(gone.pid)
    assert "is gone" in stray.why and stray.safe


def test_a_supervisor_on_temporary_state_with_no_owner_is_a_stray_only_after_its_hour(tmp_path, children):
    state = tmp_path / "node"
    state.mkdir()
    experiment = supervisor_of(state, None)
    children.append(experiment)
    assert found(experiment.pid) == []
    [stray] = found(experiment.pid, now=time.time() + strays.STRAY_AFTER_S + 5)
    assert "temporary state" in stray.why and "no owner" not in stray.why


def test_the_devices_own_node_state_and_a_state_outside_the_temporary_area_are_never_a_test_stray(tmp_path, children):
    state = tmp_path / "node"
    state.mkdir()
    own = supervisor_of(state, gone_pid())
    children.append(own)
    assert [each for each in strays.scan(default=state) if each.pid == own.pid] == []
    here = Path(__file__).resolve().parent / "no-such-state-folder"
    elsewhere = supervisor_of(here, gone_pid())
    children.append(elsewhere)
    assert found(elsewhere.pid) == []


def test_a_node_with_no_supervisor_above_it_on_temporary_state_is_a_stray(tmp_path):
    state = tmp_path / "node"
    state.mkdir()
    argv = ("/x/Poolhouse.app/Contents/MacOS/poolhouse-node", "run", "--state", str(state))
    [stray] = strays.scan(procs=[(1, 0, 0.0, ("init",)), (10, 1, time.time(), argv)], default=Path("/nonexistent/default"))
    assert stray.pid == 10 and stray.safe and "supervisor has gone" in stray.why
    above = (11, 1, time.time(), ("a-supervisor-that-lives",))
    assert strays.scan(procs=[above, (10, 11, time.time(), argv)], default=Path("/nonexistent/default")) == []


def runtime_tree(root: Path, commit: str, verified_at: float) -> Path:
    prefix = root / (commit * 40) / "tree"
    (prefix / "bin").mkdir(parents=True)
    (prefix / runtime_age.MARK).write_text(f'{{"verified_at": {verified_at}}}')
    (prefix / "bin" / "python").symlink_to(sys.executable)
    return prefix


def test_a_process_of_an_older_runtime_is_a_stray_an_hour_after_the_selected_one_was_verified(tmp_path, children):
    old, new = runtime_tree(tmp_path, "a", 1000.0), runtime_tree(tmp_path, "b", time.time())
    daemon = sleeper("-m", "poolhouse.cli.daemon", "--port", "8791", program=str(old / "bin" / "python"))
    children.append(daemon)
    trees = [old, new]
    assert found(daemon.pid, prefix=new, trees=trees) == []   # the selected runtime was verified just now
    later = time.time() + strays.STRAY_AFTER_S + 5
    [stray] = found(daemon.pid, prefix=new, trees=trees, now=later)
    assert stray.kind == "older runtime" and not stray.safe and stray.ends == "poolhouse runtime restart-host --port 8791"
    assert found(daemon.pid, prefix=old, trees=trees, now=later) == []   # it runs the selected runtime


def test_work_that_ends_by_itself_on_an_older_runtime_is_a_stray_only_after_a_day(tmp_path, children):
    old, new = runtime_tree(tmp_path, "a", 1000.0), runtime_tree(tmp_path, "b", time.time())
    run = sleeper("-m", "poolhouse.agent_task_run", "agent-1", program=str(old / "bin" / "python"))
    children.append(run)
    assert found(run.pid, prefix=new, trees=[old, new], now=time.time() + strays.STRAY_AFTER_S + 5) == []
    assert len(found(run.pid, prefix=new, trees=[old, new], now=time.time() + strays.WORKING_AFTER_S + 5)) == 1
    assert len(found(run.pid, prefix=new, trees=[old, new], working_after_s=0.0, older_after_s=0.0)) == 1


def test_a_process_that_runs_from_no_runtime_is_never_an_older_runtime_stray(tmp_path, children):
    new = runtime_tree(tmp_path, "b", 1000.0)
    plain = sleeper("-m", "poolhouse.cli.daemon")
    children.append(plain)
    assert found(plain.pid, prefix=new, trees=[new], now=time.time() + 10 * strays.WORKING_AFTER_S) == []


def test_what_a_run_left_behind_is_found_by_its_group_and_by_its_owner(tmp_path):
    leader = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)']); "
                               "time.sleep(300)"], start_new_session=True)
    try:
        deadline = time.monotonic() + 20
        while len(strays.in_group(leader.pid)) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert {each.pid for each in strays.in_group(leader.pid)} >= {leader.pid}
        assert len(strays.in_group(leader.pid)) == 2
        assert len(strays.descendants_alive(leader.pid)) == 1
    finally:
        for each in strays.in_group(leader.pid):
            each.kill()
        leader.wait()
    state = tmp_path / "node"
    rows = [(5, 1, 0.0, ("python", "-m", "poolhouse.node_launch", "supervise", "--state", str(state), "--parent-pid", "77")),
            (6, 5, 0.0, ("poolhouse-node", "run", "--state", str(state))),
            (7, 1, 0.0, ("poolhouse-node", "run", "--state", str(tmp_path / "other")))]
    assert [row[0] for row in strays.owned_by(77, procs=rows)] == [5, 6]
    assert strays.owned_by(78, procs=rows) == []
