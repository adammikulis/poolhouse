"""One job's process: waiting for its time and for the device, running its steps, recording what came of each in the job's run,
ending missed, cancelled or interrupted, and telling whoever scheduled it.

The broker and the lease table are real (a test's own node), and the bench steps are real ``python -m poolhouse.bench`` reports
over an empty store, which load nothing. The clock is the test's, so a window of hours passes at once; no model runs.
"""

from __future__ import annotations

import calendar
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from reservation_kit import Wire

from poolhouse import caller, jobs, procscan, schedule_record as record
from poolhouse.schedule import device as device_module, execute, notice, runner, who
from poolhouse.schedule.device import Device
from poolhouse.serve import broker_holds, gpu
from poolhouse.serve.broker import Broker
from tests.kit.waiting import wait_until

pytest_plugins = ["serve_node", "reservation_kit", "schedule_kit"]
pytestmark = [pytest.mark.usefixtures("serve_leases"), pytest.mark.slow]
REPO = Path(__file__).resolve().parents[1]
REPORT = ["quants", "report", "--set", "qwen3.8-27b"]


class Clock:
    """A time the test moves: sleeping passes it at once."""

    def __init__(self) -> None:
        self.now = time.time()
        self.slept = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds


class Told:
    def __init__(self, error: str = "") -> None:
        self.calls, self.outcomes, self.error = [], [], error

    def __call__(self, job, run=None, next_due=0.0):
        self.calls.append((job, run, next_due))
        self.outcomes.append((run or job.current).outcome)
        return self.error


class NoSleepAssertion:
    def hold(self, how):
        pass

    def release(self):
        pass


def bench(n: int, argv: list[str], role: str = "step") -> dict:
    return {"n": n, "kind": "bench", "role": role, "words": " ".join(argv)[:60], "argv": argv}


def job(steps: list[dict], *, at: float, latest: float, every: float = 0.0) -> record.Record:
    """A kept job whose bench steps run this checkout's code."""
    def code(where: Path) -> None:
        (where / "code").mkdir()
        (where / "code" / "src").symlink_to(REPO / "src")

    return record.create({"max_hours": 1.0, "steps": steps,
                          "by": {"who": "user tester", "board": "b", "agent": "claude-lead", "cwd": str(REPO)},
                          "code": {"python": sys.executable, "copied": True}, "pins": {}},
                         name="night", times=(at, latest, every), prepare=code)


def kept_beside(job_id: str, **kept: object) -> record.Record:
    return record.update(job_id, lambda side: side.update(kept))


def running(made: record.Record, *, started: float, pid: int = 0) -> None:
    """A run an earlier process of the job left open in its first step, its command ``pid``."""
    run = jobs.begin(made.job, due=made.at, now=started)
    jobs.begin_step(run, made.steps[0]["words"], now=started)
    if pid:
        jobs.record_process(run, pid)


def states(run: jobs.Run | None) -> list[str]:
    return [one["state"] for one in record.results(run)]


def drive(made: record.Record, broker: Broker, clock: Clock | None = None, told: Told | None = None, selection=lambda: None) -> str:
    world = runner.World(clock=clock or time.time, sleep=clock.sleep if clock else time.sleep, tell=told or Told(),
                         selection=selection, look_s=0.05)
    device = Device(made.id, wire=Wire(broker, os.getpid()), measuring=lambda: None)
    return runner.Runner(made.id, world, device=device, awake=NoSleepAssertion()).run()


def events(name: str) -> list[dict]:
    return [row for row in caller.audit_rows() if row["event"] == name]


def test_a_free_device_runs_the_steps_in_order_and_records_each_with_the_smoke_rule_and_the_removal_gate(device_broker):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, ["quants", "report", "--set", "no-such-set"], "smoke"), bench(2, REPORT, "then"), bench(3, REPORT),
                {"n": 4, "kind": "remove-model", "role": "step", "words": "remove-model", "ref": "hf:a/b/c.gguf"}],
               at=now - 1, latest=now + 600)
    told = Told()
    assert drive(made, broker, told=told) == "failed"
    kept = record.load(made.id)
    came = record.results(kept.current)
    assert states(kept.current) == ["failed", "skipped", "ok", "skipped"], came
    assert "step 1" in came[1]["why"] and "every step before it passed" in came[3]["why"]
    assert [step.name for step in kept.current.steps] == [step["words"] for step in made.steps]
    output = record.log_tail(made.id)
    assert "nothing kept yet" in output and "python -m poolhouse.bench quants report --set qwen3.8-27b" in output
    assert kept.started and kept.ended and not kept.current.pid and broker_holds.JOB_CLAIM not in broker.claims
    assert told.outcomes == ["failed"] and kept.notice["sent"]
    assert events("schedule.run")[0]["agent"] == "claude-lead" and events("schedule.end")[0]["state"] == "failed"


def test_a_job_whose_steps_pass_ends_done_and_holds_the_device_while_a_step_runs(device_broker, monkeypatch):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT), bench(2, REPORT)], at=now - 1, latest=now + 600)
    held: list[bool] = []
    ran = execute.bench

    def watched(run, step):
        held.append(broker.claims.get(broker_holds.JOB_CLAIM, {}).get("pid") == os.getpid())
        return ran(run, step)

    monkeypatch.setitem(runner.STEPS, "bench", watched)
    assert drive(made, broker) == "done"
    assert held == [True, True] and record.load(made.id).why == "" and not broker.claims


def test_it_waits_for_its_time_before_asking_for_the_device(device_broker):
    broker, _process = device_broker
    clock = Clock()
    made = job([bench(1, REPORT)], at=clock.now + 3600, latest=clock.now + 7200)
    asked: list[float] = []
    claim = broker.claim
    broker.claim = lambda *a, **k: asked.append(clock.now) or claim(*a, **k)
    assert drive(made, broker, clock) == "done"
    assert asked and min(asked) >= made.at and clock.slept >= 3600


def test_a_busy_device_is_waited_for_with_the_reason_and_the_job_is_missed_at_the_latest_start(device_broker):
    broker, process = device_broker
    other = process().pid
    broker.claim(gpu.CLAIM, other, {"purpose": "a long training run"})
    clock = Clock()
    made = job([bench(1, REPORT)], at=clock.now, latest=clock.now + 600)
    seen: list[str] = []
    sleep = clock.sleep
    clock.sleep = lambda seconds: (seen.append(record.load(made.id).why), sleep(seconds))
    told = Told()
    assert drive(made, broker, clock, told) == "failed"
    kept = record.load(made.id)
    assert "a long training run" in seen[0] and str(other) in seen[0]
    assert kept.why.startswith(record.MISSED) and "the device was not free" in kept.why and "a long training run" in kept.why
    assert record.results(kept.current) == [] and told.outcomes == ["failed"]
    assert broker.claims[gpu.CLAIM]["pid"] == other, "the work in the way is left as it was"


def test_a_time_that_passed_with_nothing_watching_is_a_failed_run_that_never_started(device_broker):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT)], at=now - 7200, latest=now - 3600)
    assert drive(made, broker) == "failed"
    kept = record.load(made.id)
    [run] = kept.runs
    assert kept.why.startswith(record.MISSED) and "asleep or off" in kept.why and not broker.claims
    assert (run.outcome, run.steps) == ("failed", ()) and record.due(run) == pytest.approx(now - 7200)


def test_a_cancel_before_the_start_ends_it_without_running(device_broker):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT)], at=now + 3600, latest=now + 7200)
    kept_beside(made.id, cancel={"by": "user tester", "at": now})
    assert drive(made, broker) == "stopped"
    kept = record.load(made.id)
    assert record.results(kept.current) == [] and "cancelled by user tester" in kept.why


def test_a_cancel_while_a_step_runs_ends_that_steps_processes(device_broker, monkeypatch):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT), bench(2, REPORT)], at=now - 1, latest=now + 600)
    pids: list[int] = []

    def long(run, _step):
        child = run.child
        run.child = lambda pid: (pids.append(pid) if pid else None, child(pid))
        threading.Timer(0.5, record.cancel, (made.id, "user tester")).start()
        return execute._ended(*run.command([sys.executable, "-c", "import time;time.sleep(60)"], cwd=run.folder / "work",
                                           env=dict(os.environ)))

    monkeypatch.setitem(runner.STEPS, "bench", long)
    began = time.monotonic()
    assert drive(made, broker) == "stopped"
    kept = record.load(made.id)
    assert time.monotonic() - began < 30 and states(kept.current) == ["failed"]
    assert pids and procscan.started_at(pids[0]) is None and not broker.claims


def test_a_job_past_its_time_limit_stops_its_step(device_broker, monkeypatch):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT)], at=now - 1, latest=now + 600)
    kept_beside(made.id, max_hours=1 / 3600)
    monkeypatch.setitem(runner.STEPS, "bench", lambda run, _step: execute._ended(*run.command(
        [sys.executable, "-c", "import time;time.sleep(60)"], cwd=run.folder / "work", env=dict(os.environ))))
    assert drive(made, broker) == "failed"
    assert "ran past its" in record.load(made.id).why


def test_a_job_with_no_time_limit_is_never_stopped_for_its_time_and_one_that_names_a_limit_is(device_broker):
    """The owner's order: no arbitrary limit ends a running job (its default of 24 hours did, with a working model agent in it)."""
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT)], at=now - 1, latest=now + 600)
    world = runner.World(clock=time.time, sleep=time.sleep, tell=Told(), selection=lambda: None, look_s=0.05)
    device = Device(made.id, wire=Wire(broker, os.getpid()), measuring=lambda: None)
    walking = runner.Runner(made.id, world, device=device, awake=NoSleepAssertion())
    jobs.begin(made.job, due=made.at, now=now - 1000 * 3600)
    kept_beside(made.id, max_hours=None)
    assert walking._stop() == "", "a job of 1000 hours with no limit named works on"
    kept_beside(made.id, max_hours=200.0)   # past the old ceiling of 168 hours, named on purpose
    assert "ran past its 200 hours" in walking._stop()


STARTS_ONE_OF_ITS_OWN = ("import subprocess, sys, time\n"
                         "own = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
                         "open(sys.argv[1], 'w').write(str(own.pid))\n"
                         "time.sleep(60)\n")


def started_by(told: Path) -> int:
    """The process the step's command wrote into ``told``, once it has."""
    return int(wait_until(lambda: told.exists() and told.read_text(), what="the step to start a process of its own"))


@pytest.mark.parametrize("left", [False, True], ids=["in the job's process", "left running by an earlier one"])
def test_a_cancel_ends_what_a_step_started_in_a_session_of_its_own(device_broker, monkeypatch, tmp_path, left):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT)], at=now - 60, latest=now + 600)
    told = tmp_path / "started"
    argv = [sys.executable, "-c", STARTS_ONE_OF_ITS_OWN, str(told)]
    command, own = None, 0

    def cancel() -> None:
        started_by(told)
        record.cancel(made.id, "user tester")

    try:
        if left:
            command = subprocess.Popen(argv, start_new_session=True)
            running(made, started=now - 30, pid=command.pid)
            cancel()
            assert drive(made, broker) == "failed"
        else:
            monkeypatch.setitem(runner.STEPS, "bench", lambda run, _step: execute._ended(*run.command(
                argv, cwd=run.folder / "work", env=dict(os.environ))))
            threading.Thread(target=cancel).start()
            assert drive(made, broker) == "stopped"
        own = started_by(told)
        wait_until(lambda: not procscan.alive(own), timeout=10, what="what the step started to have ended")
    finally:
        own = own or (int(told.read_text()) if told.exists() else 0)
        if procscan.alive(own):
            os.kill(own, signal.SIGKILL)
        if command is not None:
            command.kill()
            command.wait(timeout=10)


def test_a_time_limit_is_not_reached_an_hour_early_when_the_clocks_go_back(device_broker, monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("this system cannot take another time zone while it runs")
    broker, _process = device_broker
    monkeypatch.setenv("TZ", "EST5EDT,M3.2.0,M11.1.0")
    time.tzset()
    try:
        second = calendar.timegm((2026, 11, 1, 6, 30, 0))   # the second 01:30 of the night the clocks go back
        made = job([bench(1, REPORT)], at=second, latest=second + 600)
        world = runner.World(clock=lambda: second + 600, sleep=time.sleep, tell=Told(), selection=lambda: None)
        walking = runner.Runner(made.id, world, device=Device(made.id, wire=Wire(broker, os.getpid()), measuring=lambda: None),
                                awake=NoSleepAssertion())
        jobs.begin(made.job, due=second, now=second)
        assert walking._stop() == "", "ten minutes into a job limited to an hour"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_a_job_whose_process_ended_while_it_ran_is_failed_and_nothing_is_run_again(device_broker):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT), bench(2, REPORT)], at=now - 60, latest=now + 600)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    running(made, started=now - 30, pid=gone.pid)
    assert drive(made, broker) == "failed"
    kept = record.load(made.id)
    assert "during step 1" in kept.why and "nothing is run again" in kept.why
    assert states(kept.current) == ["failed"] and "quants" not in record.log_tail(made.id)


def test_an_agent_job_an_earlier_process_left_running_is_stopped_when_its_job_is_cancelled(device_broker, agent_job_command):
    broker, _process = device_broker
    clock = Clock()
    made = job([bench(1, REPORT)], at=clock.now - 60, latest=clock.now + 600)
    running(made, started=clock.now - 30)
    kept_beside(made.id, awaiting="plumb-1", cancel={"by": "user tester", "at": clock.now})
    assert drive(made, broker, clock) == "failed"
    assert agent_job_command.exists() and not record.load(made.id).side["awaiting"]


def test_a_job_waits_for_an_agent_job_its_earlier_process_left_running(device_broker, agent_job_command):
    broker, _process = device_broker
    clock = Clock()
    made = job([bench(1, REPORT)], at=clock.now - 60, latest=clock.now + 600)
    running(made, started=clock.now - 30)
    kept_beside(made.id, awaiting="plumb-1")
    sleep = clock.sleep

    def ends_after_a_while(seconds: float) -> None:
        sleep(seconds)
        if clock.slept >= 60:
            agent_job_command.touch()

    clock.sleep = ends_after_a_while
    assert drive(made, broker, clock) == "failed"
    assert clock.slept >= 60


def installed(tmp_path: Path, name: str, *, schedules: bool) -> Path:
    """The prefix of an installed runtime as its files show it."""
    package = tmp_path / name / "lib" / "python3.13" / "site-packages" / "poolhouse"
    (package / "schedule").mkdir(parents=True) if schedules else package.mkdir(parents=True)
    if schedules:
        (package / "schedule" / "cli.py").touch()
    return tmp_path / name


def test_a_waiting_job_hands_over_to_a_newly_selected_runtime_and_stays_waiting(device_broker, tmp_path):
    broker, _process = device_broker
    clock = Clock()
    made = job([bench(1, REPORT)], at=clock.now + 3600, latest=clock.now + 7200)
    selected = iter([installed(tmp_path, "old", schedules=True), installed(tmp_path, "new", schedules=True)])
    assert drive(made, broker, clock, selection=lambda: next(selected)) == "handover"
    assert record.load(made.id).state == "waiting"


@pytest.mark.parametrize("near", [False, True])
def test_a_waiting_job_keeps_its_process_for_a_runtime_without_schedules_and_close_to_its_time(device_broker, tmp_path, near):
    broker, _process = device_broker
    clock = Clock()
    early = 120 if near else 3600
    made = job([bench(1, REPORT)], at=clock.now + early, latest=clock.now + 7200)
    old, new = installed(tmp_path, "old", schedules=True), installed(tmp_path, "new", schedules=near)
    looked: list[Path] = []

    def selection() -> Path:
        looked.append(old if not looked else new)
        return looked[-1]

    assert drive(made, broker, clock, selection=selection) == "done"


def test_a_waiting_jobs_process_ends_by_itself_once_its_record_is_gone(device_broker):
    broker, _process = device_broker
    clock = Clock()
    made = job([bench(1, REPORT)], at=clock.now + 3600, latest=clock.now + 7200)
    sleep = clock.sleep

    def removed(seconds: float) -> None:
        (record.folder(made.id) / "schedule.json").unlink(missing_ok=True)
        sleep(seconds)

    clock.sleep = removed
    assert drive(made, broker, clock) == "gone"
    assert "its record is gone" in record.log_tail(made.id)


def test_a_process_started_for_a_job_with_no_record_ends_at_once_and_makes_nothing(monkeypatch):
    made = job([bench(1, REPORT)], at=time.time() + 3600, latest=time.time() + 7200)
    shutil.rmtree(record.folder(made.id))
    monkeypatch.setattr(who, "refused_here", lambda: "")
    assert runner.hold(made.id) == 0 and not record.folder(made.id).exists()


def full_disk(monkeypatch, refused) -> None:
    """Refuse the writes of the job's record for which ``refused(file, what)`` holds, as a full disk does."""
    for module in (jobs, record):
        def write(where, kept, real=module.write_json, **said):
            if refused(Path(where), kept):
                raise OSError(28, "No space left on device")
            real(where, kept, **said)

        monkeypatch.setattr(module, "write_json", write)


def of_a_run(where: Path) -> bool:
    return where.parent.name == "runs"


@pytest.mark.parametrize("refused", [1, 2, 3, 4])
def test_a_record_that_cannot_be_written_once_neither_ends_the_job_nor_kills_its_step(device_broker, monkeypatch, refused):
    broker, _process = device_broker
    clock = Clock()
    made = job([bench(1, REPORT), bench(2, REPORT)], at=clock.now - 1, latest=clock.now + 600)
    writes: list[int] = []
    begun: list[int] = []

    def once(where, _kept):
        if not begun:
            begun.extend([1] if of_a_run(where) else [])   # the write that begins the run is made
            return False
        writes.append(1)
        return len(writes) == refused

    full_disk(monkeypatch, once)
    told = Told()
    assert drive(made, broker, told=told) == "done"
    kept = record.load(made.id)
    assert kept.state == "done" and states(kept.current) == ["ok", "ok"], kept
    assert told.outcomes == ["done"] and "could not be written" in record.log_tail(made.id)


def test_a_start_that_cannot_be_recorded_is_tried_again_and_nothing_runs_unrecorded(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = job([bench(1, REPORT)], at=clock.now, latest=clock.now + 600)
    failed: list[int] = []
    ran: list[str] = []
    real = execute.bench
    monkeypatch.setitem(runner.STEPS, "bench", lambda run, step: (ran.append(record.load(made.id).state), real(run, step))[1])

    def twice(where, _kept):
        if of_a_run(where) and len(failed) < 2:
            failed.append(1)
            return True
        return False

    full_disk(monkeypatch, twice)
    assert drive(made, broker, clock) == "done"
    assert len(failed) == 2 and ran == ["running"]


def test_an_end_that_cannot_be_written_is_told_at_once_and_written_when_the_disk_has_room(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = job([bench(1, REPORT)], at=clock.now - 1, latest=clock.now + 600)
    failed: list[int] = []

    def for_a_while(where, kept):
        if of_a_run(where) and kept["outcome"] == "done" and len(failed) < 6:
            failed.append(1)
            return True
        return False

    full_disk(monkeypatch, for_a_while)
    told = Told()
    assert drive(made, broker, clock, told) == "done"
    assert record.load(made.id).state == "done" and told.outcomes == ["done"] and not broker.claims


def measured(rows: list[tuple[str, int]]):
    """A measuring step as the runner sees it. PLUMBING: it leaves the receipt a bench step's kept runs leave; nothing is measured."""
    def step(run, step_):
        receipt = run.folder / f"kept-{step_['n']}.jsonl"
        receipt.write_text("".join(json.dumps({"label": label, "rows": 4, "usable": usable}) + "\n" for label, usable in rows),
                           encoding="utf-8")
        return "ok", ""

    return step


def removal_after(*before: dict) -> list[dict]:
    return [*before, {"n": len(before) + 1, "kind": "remove-model", "role": "step", "words": "remove-model",
                      "ref": "hf:a/b/c.gguf"}]


@pytest.mark.parametrize(("rows", "why"), [
    ([], "kept no result"), ([("set:one", 4), ("set:two", 0)], "nothing usable for set:two")])
def test_a_model_stays_when_a_measuring_step_before_it_kept_nothing_usable(device_broker, monkeypatch, rows, why):
    broker, _process = device_broker
    now = time.time()
    made = job(removal_after({**bench(1, ["quants", "speed"]), "measures": True}), at=now - 1, latest=now + 600)
    monkeypatch.setitem(runner.STEPS, "bench", measured(rows))
    assert drive(made, broker) == "failed"
    kept = record.load(made.id)
    came = record.results(kept.current)
    assert came[1]["state"] == "skipped" and why in came[1]["why"], came
    assert why in came[0]["why"] and why in kept.why


def test_a_report_that_found_nothing_is_no_reason_to_remove_a_model(device_broker):
    broker, _process = device_broker
    now = time.time()
    made = job(removal_after({**bench(1, REPORT), "measures": False}), at=now - 1, latest=now + 600)
    assert drive(made, broker) == "failed"
    kept = record.load(made.id)
    assert states(kept.current) == ["ok", "skipped"]
    assert "no step before it kept a result" in record.results(kept.current)[1]["why"]


def test_a_removal_after_a_usable_measurement_is_run(device_broker, monkeypatch):
    broker, _process = device_broker
    now = time.time()
    made = job(removal_after({**bench(1, ["quants", "speed"]), "measures": True}), at=now - 1, latest=now + 600)
    monkeypatch.setitem(runner.STEPS, "bench", measured([("set:one", 3)]))
    assert drive(made, broker) == "failed"
    came = record.results(record.load(made.id).current)
    assert (came[0]["state"], came[0]["why"]) == ("ok", "")
    assert came[1]["state"] == "failed" and "holds no a/b/c.gguf" in came[1]["why"], "the removal itself ran"


def test_what_holds_the_device_is_named_without_taking_it(device_broker):
    broker, process = device_broker
    other = process().pid
    broker.claim(gpu.CLAIM, other, {"purpose": "a long training run"})
    found = device_module.blockers(wire=Wire(broker, os.getpid()), measuring=lambda: None)
    assert len(found) == 1 and "a long training run" in found[0] and str(other) in found[0]
    assert set(broker.claims) == {gpu.CLAIM}
    broker.unclaim(gpu.CLAIM, other)
    assert device_module.blockers(wire=Wire(broker, os.getpid()), measuring=lambda: None) == []


def test_a_notice_that_cannot_be_sent_is_kept_to_try_again(device_broker):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT)], at=now - 7200, latest=now - 3600)
    drive(made, broker, told=Told("the node did not answer"))
    kept = record.load(made.id)
    assert not kept.notice["sent"] and kept.notice["error"] == "the node did not answer"
    again = Told()
    drive(made, broker, told=again)
    assert record.load(made.id).notice["sent"] and again.outcomes == ["failed"] and len(events("schedule.end")) == 1


def test_a_changed_input_file_fails_the_step_before_it_runs(device_broker, tmp_path):
    broker, _process = device_broker
    now = time.time()
    made = job([bench(1, REPORT)], at=now - 1, latest=now + 600)
    held = tmp_path / "model.gguf"
    held.write_bytes(b"x")
    kept_beside(made.id, pins={str(held): [0, 0, 0]})
    assert drive(made, broker) == "failed"
    assert "is not the file it was" in record.results(record.load(made.id).current)[0]["why"]
    assert "nothing kept yet" not in record.log_tail(made.id)


def test_the_notice_says_how_the_job_ended_and_how_to_read_it():
    now = jobs.stamp(time.time())
    came = (jobs.Step("one", now, now, "done"), jobs.Step("two", now, now, "done", record.SKIPPED + "its smoke failed"))
    run = jobs.Run(job="s-20261128-0a0b0c0d", number=1, started=now, ended=now, outcome="failed", reason=record.MISSED + "asleep",
                   steps=came)
    found = record.Record(jobs.Job(kind="sequence", id="s-20261128-0a0b0c0d", name="night", home=record.root(),
                                   schedule="at=0.0 latest=0.0 every=0.0"), runs=(run,))
    said = notice.message(found)
    assert "ended failed: missed: asleep" in said and "1 ok, 1 skipped" in said
    assert "poolhouse schedule show s-20261128-0a0b0c0d" in said


# -- recurring jobs -------------------------------------------------------------------------

def repeating(clock: Clock, *, at: float, every: float = 3600.0, window: float = 600.0) -> record.Record:
    return job([bench(1, REPORT)], at=at, latest=at + window, every=every)


def outcomes(monkeypatch, made: record.Record, clock: Clock, *said: str) -> list[float]:
    """The bench step of each run comes to the next of ``said``; the run after the last cancels the job. When each ran."""
    ran: list[float] = []

    def step(_run, _step):
        ran.append(clock.now)
        if len(ran) > len(said):
            record.cancel(made.id, "user tester")
            return "failed", "cancelled"
        return said[len(ran) - 1], "" if said[len(ran) - 1] == "ok" else "exit 1"

    monkeypatch.setitem(runner.STEPS, "bench", step)
    return ran


def test_a_recurring_job_runs_once_a_period_keeps_each_run_and_ends_only_when_cancelled(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 1)
    ran = outcomes(monkeypatch, made, clock, "ok", "ok")
    told = Told()
    assert drive(made, broker, clock, told) == "stopped"
    kept = record.load(made.id)
    assert [one.outcome for one in kept.history] == ["done", "done"] and states(kept.history[0]) == ["ok"]
    assert [made.at + n * 3600 <= at < made.at + n * 3600 + 600 for n, at in enumerate(ran)] == [True, True, True], ran
    assert told.outcomes == ["stopped"] and not broker.claims
    assert [row["state"] for row in events("schedule.end")] == ["done", "done", "stopped"]


def test_a_recurring_job_is_told_when_its_runs_start_failing_and_when_they_pass_again(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 1)
    outcomes(monkeypatch, made, clock, "failed", "failed", "ok", "ok")
    told = Told()
    assert drive(made, broker, clock, told) == "stopped"
    assert told.outcomes == ["failed", "done", "stopped"]
    assert [one.outcome for one in record.load(made.id).history] == ["failed", "failed", "done", "done"]
    assert "repeats every 1h" in notice.message(*told.calls[0])


def test_a_notice_of_a_recurring_run_that_was_not_sent_is_said_again_at_the_next(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 1)
    outcomes(monkeypatch, made, clock, "failed", "failed", "failed")
    errors = iter(["the node did not answer", "", ""])
    told: list[str] = []

    def tell(job_, run=None, _next_due=0.0):
        told.append((run or job_.current).outcome)
        return next(errors)

    assert drive(made, broker, clock, tell) == "stopped"
    assert told == ["failed", "failed", "stopped"]


def test_the_log_of_a_job_that_repeats_keeps_its_newer_half(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 1)
    outcomes(monkeypatch, made, clock, "ok")
    (record.folder(made.id) / "log").write_text("oldest\n" + "x" * 5000 + "\nnewer\n", encoding="utf-8")
    monkeypatch.setattr(runner, "LOG_MOST", 2000)
    assert drive(made, broker, clock) == "stopped"
    kept = (record.folder(made.id) / "log").read_text(encoding="utf-8")
    assert len(kept) < 3000 and "oldest" not in kept and "newer" in kept and "job stopped: cancelled by user tester" in kept


def test_periods_that_passed_with_the_computer_off_are_one_missed_run_and_the_job_goes_on(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 10 * 3600 - 60)
    ran = outcomes(monkeypatch, made, clock, "ok")
    first = clock.now
    assert drive(made, broker, clock) == "stopped"
    past = record.load(made.id).history
    assert [one.outcome for one in past] == ["failed", "done"]
    assert past[0].reason.startswith(record.MISSED) and "asleep or off" in past[0].reason
    assert ran[0] == pytest.approx(first, abs=1), "the period that is still open runs at once"
    assert record.due(past[1]) == pytest.approx(made.at + 10 * 3600)


def test_a_run_cut_off_by_a_restart_is_kept_failed_and_only_the_next_one_runs(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 60)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    running(made, started=clock.now - 30, pid=gone.pid)
    ran = outcomes(monkeypatch, made, clock, "ok")
    assert drive(made, broker, clock) == "stopped"
    past = record.load(made.id).history
    assert [one.outcome for one in past] == ["failed", "done"] and states(past[0]) == ["failed"]
    assert ran[0] >= made.at + 3600, "the run that was cut off is not run again"


def test_a_run_that_is_over_whose_next_time_was_not_kept_is_not_run_again(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 60)
    jobs.finish(jobs.begin(made.job, due=made.at, now=clock.now - 30), "done", now=clock.now - 10)
    ran = outcomes(monkeypatch, made, clock, "ok")
    assert drive(made, broker, clock) == "stopped"
    assert ran[0] >= made.at + 3600
    assert [record.due(one) for one in record.load(made.id).history] == pytest.approx([made.at, made.at + 3600])


def test_a_process_told_to_stop_during_a_recurring_run_leaves_the_job_waiting_for_the_next(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 1)

    def stopped(_run, _step):
        raise SystemExit(143)

    monkeypatch.setitem(runner.STEPS, "bench", stopped)
    with pytest.raises(SystemExit):
        drive(made, broker, clock)
    kept = record.load(made.id)
    assert kept.state == "waiting" and kept.at == made.at + 3600 and kept.history[0].outcome == "failed"
    assert not broker.claims


def test_a_recurring_job_moves_to_a_newly_selected_runtime_after_a_run_however_short_its_period(device_broker, monkeypatch,
                                                                                                tmp_path):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now - 1, every=120.0, window=120.0)
    old, new = installed(tmp_path, "old", schedules=True), installed(tmp_path, "new", schedules=True)
    selected = [old]
    ran: list[float] = []

    def deployed(_run, _step):
        ran.append(clock.now)
        if len(ran) > 1:
            record.cancel(made.id, "user tester")
        selected[0] = new
        return "ok", ""

    monkeypatch.setitem(runner.STEPS, "bench", deployed)
    assert drive(made, broker, clock, selection=lambda: selected[0]) == "handover"
    kept = record.load(made.id)
    assert len(ran) == 1 and kept.state == "waiting" and kept.at == made.at + 120


def test_a_waiting_recurring_job_does_not_keep_the_computer_awake(device_broker, monkeypatch):
    broker, _process = device_broker
    clock = Clock()
    made = repeating(clock, at=clock.now + 3600)
    outcomes(monkeypatch, made, clock)
    held: list[tuple[str, str]] = []

    class Held(NoSleepAssertion):
        def hold(self, how):
            held.append((record.load(made.id).state, how))

    world = runner.World(clock=clock, sleep=clock.sleep, tell=Told(), selection=lambda: None, look_s=0.05)
    device = Device(made.id, wire=Wire(broker, os.getpid()), measuring=lambda: None)
    assert runner.Runner(made.id, world, device=device, awake=Held()).run() == "stopped"
    assert held[:5] == [("waiting", "")] * 5 and ("running", "running") in held
