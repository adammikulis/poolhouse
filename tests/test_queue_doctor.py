"""The queue doctor ends a background test job whose runner is gone or that has no owner, tells the owner of a quiet or old one, and leaves live ones running."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import queue_doctor
import queue_notice
import testjobs
import testreuse_store as storage


def test_a_doctor_pass_does_not_reap_host_processes(tmp_path, monkeypatch):
    monkeypatch.setattr(queue_doctor, 'jobs_of', lambda root: testjobs.Jobs(tmp_path / 'store'))
    monkeypatch.setattr(queue_doctor, 'reap_nodes', lambda *args: (_ for _ in ()).throw(AssertionError('host-wide reaper')),
                        raising=False)
    assert queue_doctor.mend(tmp_path) == []


def job(folder: Path, name: str, *, created: float, log_age: float, process: subprocess.Popen | None) -> str:
    where = folder / "jobs" / name
    where.mkdir(parents=True)
    pid = process.pid if process else 0
    status = {"state": "running", "pid": pid, "started": storage.process_start(pid) if pid else 0.0, "at": created}
    (where / "status.json").write_text(json.dumps(status))
    (where / "spec.json").write_text(json.dumps({"id": name, "created": created, "owner": {"id": "alice"}}))
    log = where / "log"
    log.write_text("x")
    os.utime(log, (time.time() - log_age,) * 2)
    return name


def sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True)


def test_a_job_with_a_quiet_log_keeps_running_and_its_owner_is_told_once(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    process = sleeper()
    told = []

    def tell(table, name, kind, text, say):
        told.append((name, kind, text))
        return True

    try:
        name = job(tmp_path, "j1", created=time.time() - 3000, log_age=queue_doctor.QUIET_ALERT_S + 60, process=process)
        assert queue_doctor.sweep(jobs, tell=tell) == []
        assert process.poll() is None and jobs.read(name)["state"] == "running"
        assert [(n, k) for n, k, _ in told] == [(name, "quiet")] and "quiet" in queue_notice.NOTE_ONLY
        assert "QUIET_ALERT_S = 900 s" in told[0][2] and "a notice only" in told[0][2]
    finally:
        process.kill()


def test_a_job_whose_runner_is_gone_is_recorded_as_failed(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    process = sleeper()
    name = job(tmp_path, "j1", created=time.time() - 30, log_age=1, process=process)
    process.kill()
    process.wait(timeout=10)
    assert queue_doctor.sweep(jobs) == [name]
    status = jobs.read(name)
    assert status["state"] == "failed" and "its runner process is gone" in status["detail"]


def test_a_local_process_job_survives_a_doctor_sweep(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    process = sleeper()
    try:
        name = job(tmp_path, "local", created=time.time(), log_age=1, process=process)
        jobs.write(name, "spec.json", {"id": name, "owner": {"id": "", "source": "local-process",
                                                                  "pid": os.getpid(), "started": storage.process_start(os.getpid())}})
        assert queue_doctor.sweep(jobs) == []
        assert process.poll() is None and jobs.read(name)["state"] == "running"
    finally:
        process.kill()


def test_a_job_with_no_owner_is_not_signalled(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    process = sleeper()
    try:
        name = job(tmp_path, "j0", created=time.time(), log_age=1, process=process)
        (tmp_path / "jobs" / name / "spec.json").write_text(json.dumps({"id": name, "created": time.time(), "owner": {}}))
        said = []
        assert queue_doctor.sweep(jobs, say=said.append) == []
        assert process.poll() is None
        assert jobs.read(name)["state"] == "running" and any("it has no owner" in line for line in said)
    finally:
        process.kill()


def test_a_job_that_is_producing_output_is_left_alone(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    process = sleeper()
    try:
        name = job(tmp_path, "j2", created=time.time() - 3000, log_age=5, process=process)
        assert queue_doctor.sweep(jobs) == []
        assert process.poll() is None and jobs.read(name)["state"] == "running"
    finally:
        process.kill()


def test_a_job_older_than_the_mark_keeps_running_and_its_owner_is_told_how_long_it_ran(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    process = sleeper()
    told = []
    try:
        job(tmp_path, "j3", created=time.time() - queue_doctor.AGE_ALERT_S - 60, log_age=5, process=process)
        assert queue_doctor.sweep(jobs, tell=lambda *a, **k: told.append(a[2:4]) or True) == []
        assert process.poll() is None and [kind for kind, _ in told] == ["old"] and "AGE_ALERT_S = 5400 s" in told[0][1]
    finally:
        process.kill()


def test_a_reused_pid_is_never_signalled(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    process = sleeper()
    try:
        name = job(tmp_path, "j4", created=time.time() - 3000, log_age=queue_doctor.QUIET_ALERT_S + 60, process=process)
        status = jobs.read(name)
        jobs.write(name, "status.json", {**status, "started": status["started"] - 500})
        queue_doctor.sweep(jobs)
        assert process.poll() is None
    finally:
        process.kill()


def test_a_finished_job_is_not_touched(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    name = job(tmp_path, "j5", created=time.time() - 99999, log_age=99999, process=None)
    jobs.write(name, "status.json", {"state": "done", "exit": 0})
    assert queue_doctor.sweep(jobs) == []


def test_a_stray_entry_in_the_jobs_folder_does_not_stop_the_pass(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    (tmp_path / "jobs" / "stray.dir").mkdir(parents=True)
    process = sleeper()
    try:
        name = job(tmp_path, "j6", created=time.time() - 3000, log_age=5, process=process)
        (tmp_path / "jobs" / name / "spec.json").write_text(json.dumps({"id": name, "created": time.time(), "owner": {}}))
        said = []
        assert queue_doctor.sweep(jobs, say=said.append) == []
        assert process.poll() is None
        assert any("stray.dir" in line for line in said)
    finally:
        process.kill()


def test_an_old_job_that_is_still_printing_is_left_alone(tmp_path):
    jobs = testjobs.Jobs(tmp_path)
    process = sleeper()
    try:
        job(tmp_path, "j7", created=time.time() - queue_doctor.AGE_ALERT_S - 600, log_age=5, process=process)
        assert queue_doctor.sweep(jobs, tell=lambda *a, **k: True) == []
        assert process.poll() is None
    finally:
        process.kill()


def test_the_pass_survives_a_broken_jobs_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(queue_doctor, "jobs_of", lambda root: (_ for _ in ()).throw(OSError("no store")))
    said = []
    assert queue_doctor.mend(tmp_path, said.append) == [] and said


def test_doctor_startup_never_scans_host_processes(tmp_path, monkeypatch):
    from poolhouse.serve import process as processes

    class StaleNode:
        pid = 81234

        def parents(self):
            return []

        def parent(self):
            return None

        def terminate(self):
            raise AssertionError("signalled unrelated test node")

    row = {"pid": StaleNode.pid, "cmdline": ["/tmp/pytest-of-someone/run/poolhouse-node", "run", "--state", "/tmp/state"],
           "create_time": 1.0}
    monkeypatch.setattr(queue_doctor, "jobs_of", lambda root: testjobs.Jobs(tmp_path / "store"))
    monkeypatch.setattr(processes, "readable", lambda *args, **kwargs: [(StaleNode(), row)])
    assert queue_doctor.check(tmp_path) == []


def test_runner_reappearing_during_sweep_is_not_signalled(tmp_path, monkeypatch):
    jobs = testjobs.Jobs(tmp_path)
    name = job(tmp_path, "race", created=time.time(), log_age=1, process=None)
    status = jobs.read(name)
    jobs.write(name, "status.json", {**status, "pid": 42, "started": 1})
    checks = iter([False, True, True])
    monkeypatch.setattr(storage, "alive", lambda *args: next(checks))
    monkeypatch.setattr(testjobs, "end_group", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("signalled unowned process")), raising=False)
    assert queue_doctor.sweep(jobs) == []
    assert jobs.read(name)["state"] == "running"
