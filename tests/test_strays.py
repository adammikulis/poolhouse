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

from poolhouse import node_health, procscan, runtime_age, strays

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
        for each in strays.descendants_alive(child.pid):
            each.kill()
        child.kill()
        child.wait()


def found(pid: int, **options) -> list[strays.Stray]:
    return [each for each in strays.scan(**options) if each.pid == pid]


def test_a_supervisor_whose_owner_has_exited_is_a_stray_that_is_stopped(tmp_path, children):
    state = tmp_path / "node"
    state.mkdir()
    leaked = supervisor_of(state, gone_pid())
    children.append(leaked)
    [stray] = found(leaked.pid)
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


def test_a_supervisor_on_temporary_state_is_named_after_its_hour_and_never_signalled_for_its_age(tmp_path, children):
    state = tmp_path / "node"
    state.mkdir()
    experiment = supervisor_of(state, os.getpid())
    children.append(experiment)
    assert found(experiment.pid) == []
    [stray] = found(experiment.pid, now=time.time() + strays.STRAY_AFTER_S + 5)
    assert "temporary state" in stray.why and stray.ends == f"kill {experiment.pid}"
    assert not stray.safe and strays.stop([stray], grace_s=5) == [] and experiment.poll() is None


def test_the_devices_own_node_state_and_a_state_outside_the_temporary_area_are_never_a_test_stray(tmp_path, children, monkeypatch):
    # the temporary area of this test is its own folder, so that a checkout that itself lies in the system's is still outside it
    monkeypatch.setattr(strays, "temporary_areas", lambda: (Path(os.path.realpath(tmp_path)),))
    state = tmp_path / "node"
    state.mkdir()
    own = supervisor_of(state, gone_pid())
    children.append(own)
    assert len(found(own.pid)) == 1
    monkeypatch.setattr(node_health, "default_state", lambda: state)
    assert found(own.pid) == []
    here = Path(__file__).resolve().parent / "no-such-state-folder"
    elsewhere = supervisor_of(here, gone_pid())
    children.append(elsewhere)
    assert found(elsewhere.pid) == []


def test_a_node_with_no_supervisor_above_it_on_temporary_state_is_a_stray(tmp_path):
    state = tmp_path / "node"
    state.mkdir()
    argv = ("/x/Poolhouse.app/Contents/MacOS/poolhouse-node", "run", "--state", str(state))
    [stray] = strays.scan(procs=[(1, 0, 0.0, ("init",)), (10, 1, time.time(), argv)])
    assert stray.pid == 10 and stray.safe and "supervisor has gone" in stray.why
    above = (11, 1, time.time(), ("a-supervisor-that-lives",))
    assert strays.scan(procs=[above, (10, 11, time.time(), argv)]) == []


def runtime_tree(root: Path, commit: str, verified_at: float) -> Path:
    prefix = root / (commit * 40) / "tree"
    (prefix / "bin").mkdir(parents=True)
    (prefix / runtime_age.MARK).write_text(f'{{"verified_at": {verified_at}}}')
    (prefix / "bin" / "python").symlink_to(sys.executable)
    return prefix


AFTER_S = 60.0
"""How long after the processes of a test begin the selected runtime is verified: later than they began, which is what makes them older."""


def test_a_process_of_an_older_runtime_is_a_stray_an_hour_after_the_selected_one_was_verified(tmp_path, children):
    verified = time.time() + AFTER_S
    old, new = runtime_tree(tmp_path, "a", verified), runtime_tree(tmp_path, "b", verified)
    daemon = sleeper("-m", "poolhouse.cli.daemon", "--port", "8791", program=str(old / "bin" / "python"))
    children.append(daemon)
    assert found(daemon.pid, prefix=new) == []   # the selected runtime was verified just now
    later = verified + strays.STRAY_AFTER_S + 5
    [stray] = found(daemon.pid, prefix=new, now=later)
    assert stray.kind == "older runtime" and not stray.safe and stray.ends == "poolhouse runtime restart-host --port 8791"
    assert found(daemon.pid, prefix=old, now=later) == []   # it runs the selected runtime


def test_a_process_that_began_after_the_selected_runtime_was_verified_is_not_of_an_older_one(tmp_path, children):
    old, new = runtime_tree(tmp_path, "a", 1000.0), runtime_tree(tmp_path, "b", time.time() - AFTER_S)
    daemon = sleeper("-m", "poolhouse.cli.daemon", "--port", "8791", program=str(old / "bin" / "python"))
    children.append(daemon)
    assert found(daemon.pid, prefix=new, now=time.time() + 10 * strays.WORKING_AFTER_S) == []


def test_work_on_an_older_runtime_is_a_stray_only_after_a_day_and_an_idle_service_after_an_hour(tmp_path, children):
    verified = time.time() + AFTER_S
    old, new = runtime_tree(tmp_path, "a", verified), runtime_tree(tmp_path, "b", verified)
    parent = sleeper("-m", "poolhouse.cli.daemon", program=str(old / "bin" / "python"))
    children.append(parent)
    work = subprocess.Popen([str(old / "bin" / "python"), "-c", f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {SLEEP!r}]); {SLEEP}"])
    children.append(work)
    deadline = time.monotonic() + 20
    while not strays.descendants_alive(work.pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    [child] = strays.descendants_alive(work.pid)   # it runs the same runtime's interpreter, so it is of the same runtime
    ours = {parent.pid, work.pid, child.pid}
    listed = [row for row in strays.rows() if row[0] in ours]
    hour, day = verified + strays.STRAY_AFTER_S + 5, verified + strays.WORKING_AFTER_S + 5
    options = {"procs": listed, "prefix": new}
    assert {each.pid: each.working for each in strays.scan(now=hour, **options)} == {parent.pid: False}   # work with a live parent or live children has its day
    assert {each.pid: each.working for each in strays.scan(now=day, **options)} == {parent.pid: False, work.pid: True, child.pid: True}
    assert {each.pid: each.working for each in strays.scan(limits=strays.NOW, now=verified + 1, **options)} == {parent.pid: False, work.pid: True, child.pid: True}


def test_a_process_that_runs_from_no_runtime_is_never_an_older_runtime_stray(tmp_path, children):
    new = runtime_tree(tmp_path, "b", time.time() + AFTER_S)
    plain = sleeper("-m", "poolhouse.cli.daemon")
    children.append(plain)
    assert found(plain.pid, prefix=new, now=time.time() + 10 * strays.WORKING_AFTER_S) == []


def test_a_relative_state_folder_is_read_against_the_processs_own_working_directory(tmp_path, children, monkeypatch):
    (tmp_path / "node").mkdir()
    (tmp_path / "elsewhere").mkdir()
    words = ["-m", "poolhouse.node_launch", "supervise", "--state", "node", "--parent-pid", str(os.getpid())]
    owned = subprocess.Popen([sys.executable, "-c", SLEEP, *words], cwd=tmp_path, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    children.append(owned)
    monkeypatch.chdir(tmp_path / "elsewhere")   # the scan runs somewhere with no folder of that name
    assert found(owned.pid) == [] and owned.poll() is None


def test_an_owner_that_runs_is_not_taken_for_exited_because_the_list_does_not_hold_it(tmp_path, children):
    state = tmp_path / "node"
    state.mkdir()
    owner = sleeper()
    children.append(owner)
    owned = supervisor_of(state, owner.pid)
    children.append(owned)
    listed = [row for row in strays.rows() if row[0] == owned.pid]   # as when the owner's command line cannot be read
    assert strays.scan(procs=listed) == []
    node = ("/x/poolhouse-node", "run", "--state", str(state))
    assert strays.scan(procs=[(owned.pid, owner.pid, time.time(), node)]) == []


def test_a_jobs_or_leases_own_process_on_an_older_runtime_is_no_daily_failure_and_never_said_to_be_killed(tmp_path, children):
    verified = time.time() + AFTER_S
    old, new = runtime_tree(tmp_path, "a", verified), runtime_tree(tmp_path, "b", verified)
    job, lease = (sleeper("-m", module, "hold", name, program=str(old / "bin" / "python"))
                  for module, name in (("poolhouse.schedule.cli", "job-1"), ("poolhouse.serve.cli", "lease-1")))
    children += [job, lease]
    options = {"procs": [row for row in strays.rows() if row[0] in {job.pid, lease.pid}], "prefix": new}
    assert strays.scan(now=verified + 30 * 86400, **options) == [], "a job may wait days for its time, and its process ends with it"
    listed = {each.pid: (each.ends, each.working, each.safe) for each in strays.scan(limits=strays.NOW, now=verified + 1, **options)}
    assert listed == {job.pid: ("poolhouse schedule cancel job-1", True, False), lease.pid: ("poolhouse serve down lease-1", True, False)}


def test_what_a_run_left_behind_is_found_by_its_group_and_by_its_owner(tmp_path):
    leader = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)']); "
                               "time.sleep(300)"], start_new_session=True)
    try:
        deadline = time.monotonic() + 20
        while len(procscan.in_group(leader.pid)) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert {each.pid for each in procscan.in_group(leader.pid)} >= {leader.pid}
        assert len(procscan.in_group(leader.pid)) == 2
        assert len(strays.descendants_alive(leader.pid)) == 1
    finally:
        for each in procscan.in_group(leader.pid):
            each.kill()
        leader.wait()
    state = tmp_path / "node"
    rows = [(5, 1, 0.0, ("python", "-m", "poolhouse.node_launch", "supervise", "--state", str(state), "--parent-pid", "77")),
            (6, 5, 0.0, ("poolhouse-node", "run", "--state", str(state))),
            (7, 1, 0.0, ("poolhouse-node", "run", "--state", str(tmp_path / "other")))]
    assert [row[0] for row in strays.owned_by(77, procs=rows)] == [5, 6]
    assert strays.owned_by(78, procs=rows) == []
