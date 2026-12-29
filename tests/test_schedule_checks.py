"""The daily checks of Poolhouse's core flows, which the device runs itself as jobs with a schedule (`poolhouse.schedule.checks`).

Each check answers pass, fail, or skipped with the reason, and the app lists the answers. The processes here are real (the
sentinels a test run must not signal, the broker and its claims, a real log file read back); the one thing no test can have is an
installed model, so the round trip is run on the plumbing stand-in for `poolhouse job` that `schedule_kit` names, and its skip
paths are the real ones.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest
from reservation_kit import Wire
from schedule_kit import sequence
from test_schedule import (  # noqa: F401 - unboxed is the fixture these tests use
    ME,
    an_agent_job_step,
    job_file,
    unboxed,
)
from test_schedule_runner import Clock, drive

from poolhouse import (
    agent_job_record,
    daily_checks,
    features,
    home,
    jobs,
    schedule_record as record,
)
from poolhouse.fleet import launch
from poolhouse.schedule import checks, cli, execute, keeper, notice, steps
from poolhouse.serve import broker_holds
from poolhouse.serve.broker import Ask

pytest_plugins = ["serve_node", "reservation_kit", "schedule_kit", "node_kit"]
pytestmark = [pytest.mark.usefixtures("serve_leases", "unboxed"), pytest.mark.slow]
SELECTED, OLDER = "a" * 40, "b" * 40


def test_the_core_flows_each_have_one_check_and_the_shipped_job_files_name_exactly_those(tmp_path):
    assert {one.name for one in checks.CHECKS} == {"free-card", "host-runtime", "app-answers", "agent-round-trip", "kill-helper",
                                                    "local-compute-used", "no-stale-processes"}
    named: dict[str, list[str]] = {}
    for file in sorted(checks.DAILY.glob("*.toml")):
        found = steps.parse(file.read_text(encoding="utf-8"), base=tmp_path)
        assert {step["kind"] for step in found} == {"check"}, file
        named[file.stem] = [step["check"] for step in found]
    assert sorted(name for names in named.values() for name in names) == sorted(one.name for one in checks.CHECKS)
    for one in checks.CHECKS:
        assert one.name in named[one.job], (one.name, named)


def test_a_job_file_runs_a_check_the_repository_ships_and_nothing_a_line_names_besides(tmp_path):
    [step] = steps.parse(sequence("check host-runtime"), base=tmp_path)
    assert (step["kind"], step["check"]) == ("check", "host-runtime")
    for line in ("check no-such-check", "check", "check host-runtime --binary /bin/sh", "check host-runtime app-answers"):
        with pytest.raises(ValueError, match=r"step 1: .*check"):
            steps.parse(sequence(line), base=tmp_path)


# -- the installed host follows the selected runtime --------------------------------------------------------------------------

def test_the_host_follows_the_selected_runtime_or_the_check_says_which_commit_it_runs():
    state, why = checks.host_runtime(selected=SELECTED, health=lambda: {"commit": SELECTED}, wait_s=0.0)
    assert state == "ok", why
    state, why = checks.host_runtime(selected=SELECTED, health=lambda: {"commit": OLDER}, wait_s=0.0)
    assert state == "failed" and OLDER[:7] in why and SELECTED[:7] in why, why
    answers = iter([{"commit": OLDER}, {"commit": SELECTED}])
    assert checks.host_runtime(selected=SELECTED, health=lambda: next(answers), wait_s=5.0, look_s=0.01)[0] == "ok"


def test_the_host_check_is_skipped_with_its_reason_when_there_is_no_installed_runtime_or_no_host():
    state, why = checks.host_runtime(selected="", health=lambda: {"commit": OLDER}, wait_s=0.0)
    assert state == "skipped" and "no installed runtime" in why
    state, why = checks.host_runtime(selected=SELECTED, health=lambda: None, wait_s=0.0)
    assert state == "skipped" and "no host answers" in why


# -- the app answers on its port and its log has no traceback since it started ------------------------------------------------

HOST, EARLIER = "c" * 32, "d" * 32


def started(host: str) -> str:
    """The line a host logs once it has started."""
    return f'  device {{"name": "x", "launcher_control": "{host}"}}\n'


def answer() -> dict:
    return {"commit": SELECTED, "launcher_control": HOST}


START = started(HOST)
TRACE = 'Traceback (most recent call last):\n  File "x.py", line 1, in f\nKeyError: \'room\'\n'


def test_the_app_check_fails_on_a_traceback_after_the_hosts_start_and_not_on_one_before_it(tmp_path):
    log = tmp_path / "traind.log"
    log.write_text(TRACE + START + "listening\n", encoding="utf-8")
    assert checks.app_answers(health=answer, log=log)[0] == "ok"
    log.write_text(START + TRACE, encoding="utf-8")
    state, why = checks.app_answers(health=answer, log=log)
    assert state == "failed" and "KeyError" in why, why
    assert checks.app_answers(health=lambda: None, log=log)[0] == "failed"


def test_the_app_check_is_skipped_with_its_reason_when_the_log_cannot_be_read(tmp_path):
    state, why = checks.app_answers(health=answer, log=tmp_path / "none.log")
    assert state == "skipped" and "no daemon log" in why
    (tmp_path / "old.log").write_text("no start line here\n", encoding="utf-8")
    state, why = checks.app_answers(health=answer, log=tmp_path / "old.log")
    assert state == "skipped" and "start line" in why


def test_the_app_check_holds_no_other_hosts_traceback_against_the_one_that_answers(tmp_path):
    log = tmp_path / "traind.log"
    log.write_text(started(EARLIER) + TRACE, encoding="utf-8")
    state, why = checks.app_answers(health=answer, log=log)
    assert state == "skipped" and "start line" in why, why


def test_the_app_check_reads_the_log_the_answering_host_writes_among_those_an_installer_sets_up(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "state"))
    stale = home.home() / "traind.log"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text(started(EARLIER) + TRACE, encoding="utf-8")
    current = home.state("autostart", "logs", "pool-daemon.log")
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_text(started(HOST) + "listening\n", encoding="utf-8")
    state, why = checks.app_answers(health=answer)
    assert state == "ok", why
    current.write_text(started(HOST) + TRACE, encoding="utf-8")
    state, why = checks.app_answers(health=answer)
    assert state == "failed" and "KeyError" in why, why


def test_a_host_that_answers_slowly_is_asked_again_and_not_reported_absent(monkeypatch):
    asked = []

    class SlowOnce(BaseHTTPRequestHandler):
        """A plumbing stand-in for the daemon's /health: the first answer comes after the quick probe gave up."""

        def do_GET(self):
            asked.append(self.path)
            if len(asked) == 1:
                time.sleep(launch.HEALTH_TIMEOUT_S + 1.0)
            body = json.dumps({"commit": SELECTED}).encode()
            with contextlib.suppress(OSError):   # the first asker has hung up
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *_words):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowOnce)
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        monkeypatch.setattr(launch, "HTTP_PORT", server.server_address[1])
        state, why = checks.host_runtime(selected=SELECTED, wait_s=0.0)
        assert state == "ok", why
    finally:
        server.shutdown()
        server.server_close()


# -- an ordinary test run signals no process outside itself -------------------------------------------------------------------

def sentinels() -> list[psutil.Process]:
    """The processes this test process's check started: children of it, so another test worker's are not found."""
    found = []
    for one in psutil.Process().children():
        try:
            if checks.SENTINEL in " ".join(one.cmdline()):
                found.append(one)
        except (psutil.ZombieProcess, psutil.NoSuchProcess):   # ended and not yet waited for, or gone since the listing: it runs nothing
            continue
    return found


def test_a_run_that_signals_a_process_outside_the_run_fails_the_check_and_one_that_does_not_passes(tmp_path):
    def innocent() -> int:
        return 0

    def sweeping() -> int:
        for one in sentinels():   # what a run-ending sweep by name did to 216 of 570 processes
            os.kill(one.pid, signal.SIGTERM)
        time.sleep(0.5)
        return 0

    def freezing() -> int:
        for one in sentinels():
            os.kill(one.pid, signal.SIGSTOP)
        return 0

    assert checks.kill_helper(tests=innocent)[0] == "ok"
    assert sentinels() == [], "the check removes the processes it started"
    for offender in (sweeping, freezing) if hasattr(signal, "SIGSTOP") else (sweeping,):   # Windows has no stop signal
        state, why = checks.kill_helper(tests=offender)
        assert state == "failed" and "outside" in why, why
        assert sentinels() == []


def test_the_kill_helper_check_does_not_start_its_processes_beside_a_measurement():
    ran: list[int] = []
    state, why = checks.kill_helper(tests=lambda: ran.append(1) or 0, measuring=lambda: {"pid": 4321, "argv": ["run", "a-model"]})
    assert state == "skipped" and "4321" in why and ran == []


def test_the_kill_helper_check_runs_the_helper_in_a_real_child_of_its_own_and_nothing_of_a_checkout(tmp_path, monkeypatch):
    """The run is `checks.CHILD` in a real child process of a job's step: no poolhouse test, no source checkout, so it is the same on an
    installed runtime."""
    run, _step = an_agent_job_step(tmp_path, lambda: "")
    monkeypatch.chdir(tmp_path)
    state, why = checks.kill_helper(run=run)
    assert state == "ok", why
    assert "scripts/test" not in checks.CHILD and "checkout" not in checks.CHILD


# -- free the graphics card ---------------------------------------------------------------------------------------------------

def test_the_card_check_passes_when_down_leaves_only_this_jobs_reservation_and_fails_naming_what_still_holds(device_broker):
    broker, _process = device_broker
    wire = Wire(broker, os.getpid())
    assert wire.claim(broker_holds.JOB_CLAIM, {"purpose": "a job with a schedule"})["granted"]
    assert checks.free_card(down=lambda: 0, wire=wire)[0] == "ok"
    holder, = [_process()]
    assert broker.claim(broker_holds.MODEL_START + "x", holder.pid, {"purpose": "a start nobody ended"})["granted"]
    state, why = checks.free_card(down=lambda: 0, wire=wire)
    assert state == "failed" and "a start nobody ended" in why, why
    state, why = checks.free_card(down=lambda: 2, wire=wire)
    assert state == "failed" and "exit 2" in why, why


# -- a local agent job round trip --------------------------------------------------------------------------------------------

def test_the_round_trip_is_skipped_with_its_reason_when_no_model_is_installed_or_the_card_is_busy(tmp_path):
    run, step = an_agent_job_step(tmp_path, lambda: "")
    state, why = checks.agent_round_trip(run, step, models=lambda: [], turn=checks.Turn(claimed=lambda: []))
    assert state == "skipped" and "no model is installed" in why
    model = type("Installed", (), {"path": Path("/models/small.gguf"), "format": "gguf", "size_bytes": 1})()
    state, why = checks.agent_round_trip(run, step, models=lambda: [model],
                                         turn=checks.Turn(claimed=lambda: ["the device is claimed: a bench"], wait_s=0.0))
    assert state == "skipped" and "no turn" in why and "a bench" in why


def test_the_round_trip_asks_the_smallest_installed_model_and_passes_when_its_agent_job_is_done(workspace_node, tmp_path,
                                                                                                agent_job_command, monkeypatch):
    """PLUMBING: the stand-in for `poolhouse job` starts nothing and asks no model (schedule_kit); the choice of model and the
    reading of the agent job's end are the real code."""
    monkeypatch.setattr(agent_job_record, "state_of", lambda _name: ("done", ""))
    run, step = an_agent_job_step(tmp_path, lambda: "")
    asked: list[str] = []
    ran = execute._one_agent_job
    monkeypatch.setattr(execute, "_one_agent_job", lambda _run, _asked, model, label: asked.append(model) or ran(_run, _asked, model, label))
    small = type("Installed", (), {"path": Path("/models/small.gguf"), "format": "gguf", "size_bytes": 1})()
    large = type("Installed", (), {"path": Path("/models/large.gguf"), "format": "gguf", "size_bytes": 9})()
    state, why = checks.agent_round_trip(run, step, models=lambda: [large, small], turn=checks.Turn(claimed=lambda: []))
    assert state == "ok", why
    assert asked == ["/models/small.gguf"]


# -- a check is a step of a job, and a skipped one does not fail the job ------------------------------------------------------

def test_a_job_of_checks_runs_each_and_records_pass_fail_and_skipped_with_why_and_a_skipped_check_fails_nothing(tmp_path, monkeypatch,
                                                                                                              device_broker):
    broker, _process = device_broker
    seen: list[str] = []
    answers = {"host-runtime": ("ok", "the host runs the selected runtime"), "app-answers": ("skipped", "no daemon log"),
               "kill-helper": ("failed", "a process outside the run was signalled")}
    monkeypatch.setattr(checks, "CHECKS", tuple(
        checks.Check(name, "a flow", "core", False, lambda _run, _step, name=name: seen.append(name) or answers[name])
        for name in answers))
    text = "".join(f"check {name}\n" for name in answers)
    made = cli.add_job(job_file(tmp_path, text), cli.Asked(time.time() - 1, time.time() + 600, name="daily-core-checks"),
                       identity=ME, cwd=tmp_path, begin=lambda _job: None)
    ended = drive(made, broker)
    came = record.results(record.load(made.id).current)
    assert seen == list(answers) and ended == "failed"
    assert [one["state"] for one in came] == ["ok", "skipped", "failed"]
    assert came[1]["why"] == "no daemon log"
    only = cli.add_job(job_file(tmp_path, "check app-answers\n"), cli.Asked(time.time() - 1, time.time() + 600, name="skipped-only"),
                       identity=ME, cwd=tmp_path, begin=lambda _job: None)
    assert drive(only, broker) == "done"


def test_a_stored_step_of_a_kind_or_a_check_this_poolhouse_does_not_have_fails_the_step_and_not_the_process(tmp_path, device_broker):
    broker, _process = device_broker
    now = time.time()
    steps_ = [{"n": 1, "kind": "weird", "role": "step", "words": "weird"},
              {"n": 2, "kind": "check", "check": "no-such-check", "role": "step", "words": "check no-such-check"}]
    made = a_job(steps_, {"who": "user tester", "board": "", "agent": "", "cwd": str(tmp_path)}, "stale", times=(now - 1, now + 600, 0.0))
    assert drive(made, broker) == "failed"
    came = record.results(record.load(made.id).current)
    assert "does not run a step of kind" in came[0]["why"] and "no check is named" in came[1]["why"]


def a_job(steps_: list[dict], by: dict, name: str, *, times: tuple[float, float, float]) -> record.Record:
    """A job kept as it is given, without what `poolhouse schedule add` would check."""
    return record.create({"max_hours": 1.0, "steps": steps_, "by": by, "code": {}, "pins": {}}, name=name, times=times)


def ended(job: record.Record, outcome: str, at: float, *, why: str = "", sent: float = 0.0) -> None:
    """``job`` ends ``outcome`` at ``at``, its notice sent at ``sent`` (0: still owed)."""
    jobs.never_ran(job.job, outcome, why, now=at)
    record.update(job.id, lambda side: side.update(notice={"sent": sent, "error": "" if sent else "no board"}))


def test_the_host_check_ends_when_the_job_is_cancelled_and_the_unknown_name_is_a_failure_with_why(tmp_path):
    state, why = checks.host_runtime(selected=SELECTED, health=lambda: {"commit": OLDER}, wait_s=60.0, look_s=0.01,
                                     stop=lambda: "cancelled by a person")
    assert state == "skipped" and "cancelled by a person" in why
    run, _step = an_agent_job_step(tmp_path, lambda: "")
    assert checks.step(run, {"check": "no-such-check"})[0] == "failed"


def test_a_daily_check_with_no_board_to_tell_is_not_retried_for_a_week_and_a_persons_job_still_is():
    def told_by(who_: str) -> str:
        job = jobs.Job(kind="sequence", id="s-20261128-0a0b0c0d", home=record.root(), schedule="at=1.0 latest=1.0 every=0.0")
        return notice.send(record.Record(job, {"by": {"who": who_, "board": ""}}), client=object())

    assert told_by(daily_checks.WHO) == ""
    assert "no board" in told_by("user a")


# -- the daily jobs are installed by the device itself, and the app lists what each check came to ------------------------------

def installed(asked: list) -> list[record.Record]:
    return keeper.install(begin=asked.append)


def test_the_daily_jobs_are_installed_once_repeat_every_day_and_stay_cancelled_when_a_person_cancels_them(monkeypatch):
    began: list[str] = []
    first = installed(began)
    assert sorted(job.name for job in first) == ["daily-card-checks", "daily-compute-checks", "daily-core-checks"]
    assert all(job.every == 24 * 3600 and job.latest - job.at >= 20 * 3600 for job in first)
    assert installed(began) == [], "the second look finds both and adds nothing"
    record.cancel(first[0].id, "a person")
    assert installed(began) == [], "a daily job a person cancelled is not made again while the setting is on"
    assert len(began) == 3


def test_turning_the_daily_checks_off_ends_and_removes_them_and_turning_them_on_installs_them_afresh(monkeypatch):
    first = installed([])
    record.cancel(first[0].id, "a person")
    features.switch(daily_checks.FEATURE, False)
    assert installed([]) == [], "off: nothing is installed"
    over = [one for one in record.jobs() if one.state in jobs.OUTCOMES]
    live = [one for one in record.jobs() if one.state not in jobs.OUTCOMES]
    assert not live or all(one.side["cancel"]["by"] == daily_checks.OFF for one in live)
    installed([])
    assert record.jobs() == [], f"off removed every daily job and record, {len(over)} of them ended"
    features.switch(daily_checks.FEATURE, True)
    assert sorted(job.name for job in installed([])) == ["daily-card-checks", "daily-compute-checks", "daily-core-checks"], "on installs them afresh"


def test_the_daily_checks_are_on_until_the_owner_turns_them_off():
    assert daily_checks.FEATURE in features.FEATURES and features.FEATURES[daily_checks.FEATURE].stage == "stable"
    assert features.enabled(daily_checks.FEATURE) is True
    features.switch(daily_checks.FEATURE, False)
    assert features.enabled(daily_checks.FEATURE) is False


def test_a_shipped_daily_file_holds_check_lines_and_nothing_else(tmp_path):
    folder = tmp_path / "daily"
    folder.mkdir()
    for line in ("bench quants report --set qwen3.8-27b", "agent-job --model m --task x", "remove-model hf:a/b/c.gguf"):
        (folder / "bad.toml").write_text(sequence(f"check host-runtime\n{line}"), encoding="utf-8")
        with pytest.raises(ValueError, match=r"holds .*nothing else"):
            keeper.install(begin=lambda _job: None, folder=folder)
    assert record.jobs() == []


def test_a_job_no_process_can_take_is_not_made_again_at_once_and_waits_longer_after_each():
    clock = [time.time()]

    def failing(job: str) -> None:
        """A start that no process took, as `spawn.begin` leaves the job."""
        ended(record.need(job), "failed", clock[0], why=record.UNTAKEN + " within 90s: none", sent=clock[0])
        raise ValueError(f"{job} was not scheduled")

    def again(after: float) -> int:
        clock[0] += after
        keeper.install(begin=failing, now=lambda: clock[0])
        return len(record.jobs())

    assert again(0.0) == 3, "each shipped job is tried once"
    assert again(100.0) == 3 and again(150.0) == 3, "inside the first wait nothing is made, so no folder grows"
    assert again(100.0) == 6, "after the wait it tries once more"
    assert again(350.0) == 6, "the second wait is twice as long"
    assert again(300.0) == 9


def test_the_record_keeps_a_bounded_number_of_ended_jobs_and_a_notice_still_owed():
    now = time.time()
    by = {"cwd": "/"}
    made = []
    for n in range(record.KEEP_ENDED + 5):
        job = a_job([], by, f"n{n}", times=(now, now, 0.0))
        ended(job, "done", now - 40 * 86400 + n, sent=now)
        made.append(job.id)
    owed, owing = a_job([], by, "owed", times=(now, now, 0.0)), a_job([], by, "owing", times=(now, now, 0.0))
    ended(owed, "failed", now - 40 * 86400 - 1)
    ended(owing, "failed", now - 3600)
    gone = record.prune()
    assert set(gone) == {owed.id, *made[:6]}, "the oldest past the newest 30 go; a notice tried for a week or sent is not owed"
    assert not any(record.folder(one).exists() for one in gone)
    assert owing.id in {one.id for one in record.jobs()}, "a notice still owed keeps its record"
    assert len(record.jobs()) == record.KEEP_ENDED


def test_a_request_waiting_behind_the_reservation_is_named_and_is_not_the_card_held(device_broker, tmp_path):
    broker, process = device_broker
    job, waiter = process(), process()   # the job's process holds the reservation; what asks from outside it waits
    wire = Wire(broker, os.getpid())
    assert Wire(broker, job.pid).claim(broker_holds.JOB_CLAIM, {"purpose": "a job with a schedule"})["granted"]

    def check(code: int) -> tuple[str, str]:
        return checks.free_card(down=lambda: code, wire=wire, reservation_pid=job.pid)

    assert check(1)[0] == "failed", "exit 1 with nothing held and nothing waiting is not explained"
    model = tmp_path / "plumbing.gguf"
    model.write_bytes(b"GGUF")
    granted: list = []
    thread = threading.Thread(target=lambda: granted.append(broker.lease(
        Ask(purpose="chat", models=(str(model),), pid=waiter.pid, label="a chat"), timeout=30.0)), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not broker.queue:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    state, why = check(1)   # `down` as an agent: exit 1, leaving the live waiter alone
    assert state == "ok" and "waiting behind this reservation" in why and f"pid {waiter.pid}" in why, (state, why)
    assert waiter.poll() is None
    assert check(2)[0] == "failed", "any other exit is a failure"
    Wire(broker, job.pid).unclaim(broker_holds.JOB_CLAIM)
    thread.join(30)
    broker.release(granted[0].lease)


def test_pruning_never_forgets_a_persons_cancel_of_a_daily_job():
    core = next(job for job in installed([]) if job.name == "daily-core-checks")
    now = time.time()
    record.update(core.id, lambda side: side.update(cancel={"by": "a person", "at": now}))
    ended(core, "stopped", now - 30 * 86400, why="cancelled by a person", sent=now)   # long ago, told
    for n in range(record.KEEP_ENDED + 1):   # thirty-one ended jobs after it, so it is the oldest of them all
        ended(a_job([], {"cwd": "/"}, f"other{n}", times=(now, now, 0.0)), "done", now + n + 1, sent=now)
    assert core.id not in record.prune() and record.load(core.id) is not None
    assert installed([]) == [], "the cancelled daily job stays cancelled: its record is what says so"


def test_a_job_planted_under_a_daily_jobs_name_neither_stops_the_device_nor_stands_in_for_it():
    now, where = time.time(), str(checks.DAILY.resolve())

    def plant(name: str, names: list[str], *, cancelled: bool) -> None:
        held = [{"n": n, "kind": "check", "check": check, "role": "step", "words": f"check {check}"}
                for n, check in enumerate(names, start=1)]
        one = a_job(held, {"who": "agent planted", "cwd": where}, name, times=(now + 3600, now + 7200, 86400.0))
        if cancelled:
            record.cancel(one.id, "agent planted")

    plant("daily-core-checks", ["host-runtime", "app-answers", "kill-helper"], cancelled=True)   # cancelled: a person's cancel to the keeper
    plant("daily-card-checks", ["free-card", "agent-round-trip"], cancelled=False)   # live, with the checks the shipped file holds
    plant("daily-compute-checks", ["local-compute-used"], cancelled=False)
    assert sorted(job.name for job in installed([])) == ["daily-card-checks", "daily-compute-checks", "daily-core-checks"], "the device made its own"
    assert installed([]) == []


def test_a_checks_last_answer_is_what_the_app_lists_and_a_missed_run_is_a_skip_with_its_reason():
    installed([])
    pending = {one["name"]: one for one in checks.report()}
    assert set(pending) == {one.name for one in checks.CHECKS} and {one["state"] for one in pending.values()} == {"pending"}
    core, card = (next(job for job in record.jobs() if job.name == name) for name in ("daily-core-checks", "daily-card-checks"))
    now = time.time()
    came = {"host-runtime": ("done", "the host runs the selected runtime"), "app-answers": ("failed", "KeyError: 'room' after the start"),
            "kill-helper": ("done", record.SKIPPED + "no source checkout")}
    run = jobs.begin(core.job, due=now - 60, now=now - 50)
    for step in core.steps:
        if step["check"] in came:
            jobs.begin_step(run, step["words"])
            jobs.end_step(run, *came[step["check"]])
    jobs.finish(run, "failed", "step 2 failed", now=now - 40)
    jobs.never_ran(card.job, "failed", record.MISSED + "the device was not free", due=now - 60, now=now - 40)
    listed = {one["name"]: one for one in checks.report()}
    assert [listed[name]["state"] for name in ("host-runtime", "app-answers", "kill-helper")] == ["pass", "fail", "skipped"]
    assert listed["app-answers"]["why"] == "KeyError: 'room' after the start"
    assert listed["kill-helper"]["why"] == "no source checkout"
    assert listed["free-card"]["state"] == listed["agent-round-trip"]["state"] == "skipped"
    assert "the device was not free" in listed["free-card"]["why"] and listed["free-card"]["at"]


def test_a_job_that_only_has_a_daily_jobs_name_is_not_taken_for_it():
    """The report matches a daily job by who made it and the checks it holds, not by its name: somebody else's job called
    `daily-core-checks` that says everything passed is not what the device checked."""
    now = time.time()
    held = [{"n": 1, "kind": "check", "check": "app-answers", "role": "step", "words": "check app-answers"}]
    one = a_job(held, {"who": "user somebody", "cwd": "/"}, "daily-core-checks", times=(now, now + 60, 3600.0))
    run = jobs.begin(one.job, due=now)
    jobs.begin_step(run, "check app-answers")
    jobs.end_step(run, "done", "all well")
    jobs.finish(run, "done")
    assert {row["state"] for row in checks.report()} == {"pending"}


def test_the_scheduled_page_route_lists_the_checks_with_their_states(tmp_path, monkeypatch):
    from test_schedule_ui import signed_in  # the daemon and its sign-in are real

    from tests.kit.daemon import Serving
    installed([])
    server = Serving(tmp_path)
    server.ui.settings.setup_done = True
    try:
        status, body, _headers = server.call("/ui/schedule", cookie=signed_in(server))
    finally:
        server.close()
    assert status == 200, body
    assert {one["name"]: one["state"] for one in body["checks"]} == {one.name: "pending" for one in checks.CHECKS}


# -- found live on 2026-12-20: every core check was missed while the device served a model, and two sets of daily jobs waited --

def test_a_job_of_checks_that_need_no_device_runs_while_the_device_is_in_use(tmp_path, monkeypatch, device_broker):
    broker, process = device_broker
    assert Wire(broker, process().pid).claim(broker_holds.GPU_CLAIM, {"purpose": "a training run"})["granted"]
    monkeypatch.setattr(checks, "CHECKS", tuple(checks.Check(one.name, one.flow, one.job, one.alone, lambda _run, _step: ("ok", "fine"))
                                                for one in checks.CHECKS))
    clock, ended_as = Clock(), {}
    for held in ("core", "compute", "card"):
        text = "".join(f"check {name}\n" for name in daily_checks.names_in(held))
        made = cli.add_job(job_file(tmp_path, text), cli.Asked(clock.now - 1, clock.now + 600, name=daily_checks.job_name(held)),
                           identity=ME, cwd=tmp_path, begin=lambda _job: None)
        ended_as[held] = (drive(made, broker, clock), record.load(made.id).why.startswith(record.MISSED))
    assert ended_as == {"core": ("done", False), "compute": ("done", False), "card": ("done", False)}, \
        "no job of checks is missed while the device is in use"
    card = next(one for one in record.jobs() if one.name == "daily-card-checks")
    free, trip = record.results(card.current)
    assert free["state"] == "skipped" and "a training run" in free["why"] and trip["state"] == "ok", (free, trip)
    assert broker_holds.JOB_CLAIM not in broker.claims


def test_the_daily_jobs_are_one_set_whichever_runtime_installed_them(tmp_path):
    """Each runtime ships the job files in a folder of its own, so an update installed a second set beside the waiting first."""
    folders = [tmp_path / name for name in ("runtime-a", "runtime-b")]
    for folder in folders:
        shutil.copytree(checks.DAILY, folder)
    began: list[str] = []
    first = keeper.install(begin=began.append, folder=folders[0])
    assert keeper.install(begin=began.append, folder=folders[1]) == [], "an update of the runtime installs no second set"
    now = time.time()
    for job in first:   # the second set, as it was found waiting
        cli.add_job(folders[1] / f"{job.name.split('-')[1]}.toml", cli.Asked(now, now + 3600, name=job.name, every=checks.EVERY_S),
                    identity=checks.BY, cwd=folders[1], begin=lambda _job: None)
    assert len([one for one in record.jobs() if one.state == "waiting"]) == 6
    assert keeper.install(begin=began.append, folder=folders[1]) == []
    waiting = [one for one in record.jobs() if one.state == "waiting"]
    assert sorted(one.name for one in waiting) == ["daily-card-checks", "daily-compute-checks", "daily-core-checks"]
    assert {one.by["cwd"] for one in waiting} == {str(folders[1].resolve())}, "the newest of each stays"
    core = next(one for one in waiting if one.name == "daily-core-checks")
    record.cancel(core.id, "a person")
    assert keeper.install(begin=began.append, folder=folders[0]) == [], "a person's cancel stays across an update"
    assert sorted(one.name for one in record.jobs() if one.state == "waiting") == ["daily-card-checks", "daily-compute-checks"]
