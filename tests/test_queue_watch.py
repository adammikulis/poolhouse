"""The queue doctor runs inside the broker: it tells an agent's owner once about a job that is long and ends nothing for it, leaves a person's run alone, and every status names the longest run first."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import queue_doctor  # noqa: E402
import testkind  # noqa: E402
import testqueue  # noqa: E402

from poolhouse import testentry  # noqa: E402
from poolhouse.workspace import testboard  # noqa: E402
from tests.kit.sleeper_helpers import sleeper  # noqa: E402

pytest_plugins = ["node_kit"]
AGENT = {"source": "workspace-session"}
PERSON = {"id": "person", "source": "terminal"}


def make_job(jobs: testkind.Jobs, name: str, owner: dict, process: subprocess.Popen | None = None, **options) -> str:
    """A running job; ``options`` are estimate, workers, ran (seconds since it started), quiet (seconds its log is quiet) and argv."""
    ran = options.get("ran", 60.0)
    jobs.record(name, list(options.get("argv", ("full",))), owner, ROOT, {})
    jobs.update(name, created=time.time() - ran)
    jobs.mark_running(name, process.pid if process else 0)
    jobs.note(name, at=time.time() - ran)
    if options.get("estimate") is not None:
        jobs.note(name, estimate_s=options["estimate"], workers=options.get("workers", 15))
    (jobs.path(name) / "log").write_text("x")
    os.utime(jobs.path(name) / "log", (time.time() - options.get("quiet", 5.0),) * 2)
    return name


@pytest.fixture
def board(workspace_node, monkeypatch):
    """A real node with an owner of the job and the session of the process that runs the doctor."""
    owner, doctor = workspace_node.member("job-owner"), workspace_node.member("doctor-process")
    monkeypatch.setattr(testboard, "acting", lambda: workspace_node.session(doctor))
    return workspace_node, owner, doctor


def words(entries) -> str:
    return " ".join(entry.fields["body"] for entry in entries)


def test_an_agent_job_estimated_at_two_hours_keeps_running_and_its_owner_is_told_once(tmp_path, board):
    node, owner, doctor = board
    jobs, process = testkind.Jobs("project", tmp_path), sleeper(600, start_new_session=True)
    try:
        name = make_job(jobs, "j1", {"id": owner.name, **AGENT}, estimate=7200.0 * 1.4, process=process)
        assert queue_doctor.sweep(jobs) == []
        assert queue_doctor.sweep(jobs) == []
        assert process.poll() is None and jobs.read(name)["state"] == "running"
        inbox = words(node.session(owner).read_all(inbox=True))
        assert name in inbox and "estimated 2.8 h on 15 workers" in inbox and "ESTIMATE_ALERT_S = 1200 s" in inbox
        assert inbox.count("ESTIMATE_ALERT_S") == 1
        assert name not in words(node.session(doctor).read_all(channel="#announcements"))
    finally:
        process.kill()
        process.wait(timeout=5)


def test_a_persons_run_is_never_ended(tmp_path, board):
    jobs, process = testkind.Jobs("project", tmp_path), sleeper(600, start_new_session=True)
    try:
        make_job(jobs, "j1", PERSON, estimate=9000.0, quiet=queue_doctor.QUIET_ALERT_S + 600, ran=99999.0, process=process)
        assert queue_doctor.sweep(jobs) == []
        assert process.poll() is None
        assert queue_doctor.hung(jobs, "j1", time.time()) == ""
    finally:
        process.kill()
        process.wait(timeout=5)


def test_an_agent_job_twenty_minutes_past_its_estimate_keeps_running_and_its_owner_is_told(tmp_path, board):
    jobs, process = testkind.Jobs("project", tmp_path), sleeper(600, start_new_session=True)
    try:
        name = make_job(jobs, "j1", {"id": board[1].name, **AGENT}, estimate=600.0, ran=600.0 + queue_doctor.OVERRUN_ALERT_S + 60,
                        argv=("all", "tests/test_x.py"), process=process)
        assert queue_doctor.sweep(jobs) == []
        assert process.poll() is None and jobs.read(name)["state"] == "running"
        inbox = words(board[0].session(board[1]).read_all(inbox=True))
        assert "past its estimate of 10 min" in inbox and "OVERRUN_ALERT_S = 1200 s" in inbox
    finally:
        process.kill()
        process.wait(timeout=5)


def test_a_job_inside_its_estimate_is_left_running(tmp_path, board):
    jobs, process = testkind.Jobs("project", tmp_path), sleeper(600, start_new_session=True)
    try:
        make_job(jobs, "j1", {"id": board[1].name, **AGENT}, estimate=900.0, ran=1000.0, process=process)
        assert queue_doctor.sweep(jobs) == []
    finally:
        process.kill()
        process.wait(timeout=5)


def test_a_run_admitted_over_ten_minutes_is_announced_once_and_none_is_ended(tmp_path, board):
    node, owner, doctor = board
    jobs = testkind.Jobs("project", tmp_path)
    make_job(jobs, "slow", {"id": owner.name, **AGENT}, argv=("all", "tests/test_x.py"))
    assert queue_doctor.admitted(jobs, "slow", 900.0, 4) is None
    assert queue_doctor.admitted(jobs, "slow", 900.0, 4) is None
    assert jobs.read("slow")["estimate_s"] == 900.0
    assert f"job of kind test slow (owner {owner.name}) admitted: estimated 15 min on 4 workers" in words(node.session(owner).read_all(inbox=True))
    assert words(node.session(doctor).read_all(channel="#announcements")).count("slow") == 1
    make_job(jobs, "huge", {"id": owner.name, **AGENT})
    assert queue_doctor.admitted(jobs, "huge", 10080.0, 15) is None
    assert jobs.read("huge")["estimate_s"] == 10080.0 and jobs.read("huge")["state"] == "running"
    make_job(jobs, "short", {"id": owner.name, **AGENT}, argv=("all", "tests/test_x.py"))
    assert queue_doctor.admitted(jobs, "short", 60.0, 2) is None
    assert "short" not in words(node.session(owner).read_all(inbox=True))


def test_a_person_run_admitted_over_ten_minutes_posts_nothing(tmp_path, board):
    node, owner, _ = board
    jobs = testkind.Jobs("project", tmp_path)
    make_job(jobs, "mine", PERSON)
    assert queue_doctor.admitted(jobs, "mine", 90000.0, 15) is None
    assert node.session(owner).read_all(inbox=True) == []


def test_the_doctor_passes_at_most_once_in_ten_seconds(tmp_path, monkeypatch):
    monkeypatch.setenv("DEV_TEST_REUSE_DIR", str(tmp_path / "reuse"))
    passes = []
    monkeypatch.setattr(queue_doctor, "mend", lambda root, say, now: passes.append(now) or [])
    queue_doctor.check(tmp_path, now=1000.0)
    queue_doctor.check(tmp_path, now=1005.0)
    queue_doctor.check(tmp_path, now=1011.0)
    assert passes == [1000.0, 1011.0]


def run_record(directory: Path, label: str, estimate: float, owner: str, state: str = "running") -> testqueue.RunRecord:
    record = testqueue.RunRecord(directory, label, "interactive", estimate, 4)
    record.update(owner=owner, state=state, granted=4 if state == "running" else 0, started=time.time() if state == "running" else None)
    return record


def environment(tmp_path: Path) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE"))}
    return {**base, "DEV_TEST_SLOTS_DIR": str(tmp_path / "slots"), "DEV_TEST_REUSE_DIR": str(tmp_path / "reuse"),
            "POOLHOUSE_JOBS_HOME": str(tmp_path / "jobs")}


@pytest.mark.parametrize("command", [["scripts/testslots.py", "status"], ["-m", "poolhouse.cli", "test", "status"]])
def test_every_status_starts_with_the_longest_run(tmp_path, command):
    directory = tmp_path / "slots"
    directory.mkdir()
    small = run_record(directory, "small run", 30.0, "agent-small")
    big = run_record(directory, "big run", 10080.0, "agent-big", state="queued")
    try:
        program = [command[0]] if command[0] == "-m" else [str(ROOT / command[0])]
        done = subprocess.run([sys.executable, *program, *command[1:]], cwd=ROOT, env=testentry.environment(ROOT, environment(tmp_path)),
                              capture_output=True, text=True, timeout=120, check=False)
    finally:
        small.close()
        big.close()
    assert done.returncode == 0, done.stderr
    first = done.stdout.splitlines()[0]
    assert first.startswith("longest run: queued") and "owner agent-big" in first and "est 10080s" in first and "big run" in first, done.stdout


def test_a_scripts_test_call_runs_the_doctor_and_leaves_an_agents_two_hour_job_running(tmp_path):
    from poolhouse.workspace import testruns
    env = environment(tmp_path)
    jobs = testkind.Jobs(testruns.scope(ROOT), Path(env["POOLHOUSE_JOBS_HOME"]))
    process = sleeper(600, start_new_session=True)
    try:
        name = make_job(jobs, "j1", {"id": "claude-aaaaaa", **AGENT}, estimate=10080.0, process=process)
        done = subprocess.run(testentry.command("status"), cwd=ROOT, env=testentry.environment(ROOT, env),
                              capture_output=True, text=True, timeout=120, check=False)
        assert done.returncode == 0, done.stderr
        assert "queue doctor: ended job" not in done.stderr
        assert "no board identity here, so the estimate notice for job j1 is not sent" in done.stderr
        assert process.poll() is None
        assert jobs.read(name)["state"] == "running"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
