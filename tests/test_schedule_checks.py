"""The daily checks of Poolhouse's core flows, which the device runs itself as jobs with a schedule (`poolhouse.schedule.checks`).

Each check answers pass, fail, or skipped with the reason, and the app lists the answers. The processes here are real (the
sentinels a test run must not signal, the broker and its claims, a real log file read back); the one thing no test can have is an
installed model, so the round trip is run on the plumbing stand-in for `poolhouse job` that `schedule_kit` names, and its skip
paths are the real ones.
"""

from __future__ import annotations

import os
import shutil
import signal
import threading
import time
from pathlib import Path

import psutil
import pytest
from reservation_kit import Wire
from test_schedule import (  # noqa: F401 - unboxed is the fixture these tests use
    ME,
    an_agent_job_step,
    job_file,
    unboxed,
)
from test_schedule_runner import Clock, drive

from poolhouse import agent_job_record, daily_checks, features, joblines, schedule_record as record
from poolhouse.schedule import checks, cli, execute, keeper, notice, steps
from poolhouse.serve import broker_holds
from poolhouse.serve.broker import Ask

pytest_plugins = ["serve_node", "reservation_kit", "schedule_kit"]
pytestmark = [pytest.mark.usefixtures("serve_leases", "unboxed"), pytest.mark.slow]
SELECTED, OLDER = "a" * 40, "b" * 40


def test_the_core_flows_each_have_one_check_and_the_shipped_job_files_name_exactly_those(tmp_path):
    assert {one.name for one in checks.CHECKS} == {"free-card", "host-runtime", "app-answers", "agent-round-trip", "kill-helper",
                                                    "local-compute-used", "no-stale-processes"}
    named: dict[str, list[str]] = {}
    for file in sorted(checks.DAILY.glob("*.job")):
        found = steps.parse(file.read_text(encoding="utf-8"), base=tmp_path)
        assert {step["kind"] for step in found} == {"check"}, file
        named[file.stem] = [step["check"] for step in found]
    assert sorted(name for names in named.values() for name in names) == sorted(one.name for one in checks.CHECKS)
    for one in checks.CHECKS:
        assert one.name in named[one.job], (one.name, named)


def test_a_job_file_runs_a_check_the_repository_ships_and_nothing_a_line_names_besides(tmp_path):
    [step] = steps.parse("check host-runtime\n", base=tmp_path)
    assert (step["kind"], step["check"]) == ("check", "host-runtime")
    for line in ("check no-such-check", "check", "check host-runtime --binary /bin/sh", "check host-runtime app-answers"):
        with pytest.raises(joblines.LineError, match="check"):
            steps.parse(line + "\n", base=tmp_path)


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

START = '  device {"name": "x"}\n'
TRACE = 'Traceback (most recent call last):\n  File "x.py", line 1, in f\nKeyError: \'room\'\n'


def test_the_app_check_fails_on_a_traceback_after_the_hosts_start_and_not_on_one_before_it(tmp_path):
    log = tmp_path / "traind.log"
    log.write_text(TRACE + START + "listening\n", encoding="utf-8")
    assert checks.app_answers(health=lambda: {"commit": SELECTED}, log=log)[0] == "ok"
    log.write_text(START + TRACE, encoding="utf-8")
    state, why = checks.app_answers(health=lambda: {"commit": SELECTED}, log=log)
    assert state == "failed" and "KeyError" in why, why
    assert checks.app_answers(health=lambda: None, log=log)[0] == "failed"


def test_the_app_check_is_skipped_with_its_reason_when_the_log_cannot_be_read(tmp_path):
    state, why = checks.app_answers(health=lambda: {"commit": SELECTED}, log=tmp_path / "none.log")
    assert state == "skipped" and "no daemon log" in why
    (tmp_path / "old.log").write_text("no start line here\n", encoding="utf-8")
    state, why = checks.app_answers(health=lambda: {"commit": SELECTED}, log=tmp_path / "old.log")
    assert state == "skipped" and "start line" in why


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
    state, why = checks.agent_round_trip(run, step, models=lambda: [], blockers=lambda: [])
    assert state == "skipped" and "no model is installed" in why
    model = type("Installed", (), {"path": Path("/models/small.gguf"), "format": "gguf", "size_bytes": 1})()
    state, why = checks.agent_round_trip(run, step, models=lambda: [model], blockers=lambda: ["the device is claimed: a bench"])
    assert state == "skipped" and "the card is not free" in why and "a bench" in why


def test_the_round_trip_asks_the_smallest_installed_model_and_passes_when_its_agent_job_is_done(tmp_path, agent_job_command,
                                                                                                monkeypatch):
    """PLUMBING: the stand-in for `poolhouse job` starts nothing and asks no model (schedule_kit); the choice of model and the
    reading of the agent job's end are the real code."""
    monkeypatch.setattr(agent_job_record, "state_of", lambda _name: ("done", ""))
    run, step = an_agent_job_step(tmp_path, lambda: "")
    asked: list[str] = []
    ran = execute._one_agent_job
    monkeypatch.setattr(execute, "_one_agent_job", lambda _run, _asked, model, label: asked.append(model) or ran(_run, _asked, model, label))
    small = type("Installed", (), {"path": Path("/models/small.gguf"), "format": "gguf", "size_bytes": 1})()
    large = type("Installed", (), {"path": Path("/models/large.gguf"), "format": "gguf", "size_bytes": 9})()
    state, why = checks.agent_round_trip(run, step, models=lambda: [large, small], blockers=lambda: [])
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
    kept = record.load(made["id"])
    assert seen == list(answers) and ended == "failed"
    assert [kept["results"][str(n)]["state"] for n in (1, 2, 3)] == ["ok", "skipped", "failed"]
    assert kept["results"]["2"]["why"] == "no daemon log"
    only = cli.add_job(job_file(tmp_path, "check app-answers\n"), cli.Asked(time.time() - 1, time.time() + 600, name="skipped-only"),
                       identity=ME, cwd=tmp_path, begin=lambda _job: None)
    assert drive(only, broker) == "done"


def test_a_stored_step_of_a_kind_or_a_check_this_poolhouse_does_not_have_fails_the_step_and_not_the_process(tmp_path, device_broker):
    broker, _process = device_broker
    now = time.time()
    steps_ = [{"n": 1, "line": 1, "kind": "weird", "role": "step", "words": "weird"},
              {"n": 2, "line": 2, "kind": "check", "check": "no-such-check", "role": "step", "words": "check no-such-check"}]
    made = record.create({"name": "stale", "at": now - 1, "latest": now + 600, "max_hours": 1.0, "created": now, "steps": steps_,
                          "by": {"who": "user tester", "board": "", "agent": "", "cwd": str(tmp_path)}, "code": {}, "pins": {},
                          "child": None})
    assert drive(made, broker) == "failed"
    results = record.load(made["id"])["results"]
    assert "does not run a step of kind" in results["1"]["why"] and "no check is named" in results["2"]["why"]


def test_the_host_check_ends_when_the_job_is_cancelled_and_the_unknown_name_is_a_failure_with_why(tmp_path):
    state, why = checks.host_runtime(selected=SELECTED, health=lambda: {"commit": OLDER}, wait_s=60.0, look_s=0.01,
                                     stop=lambda: "cancelled by a person")
    assert state == "skipped" and "cancelled by a person" in why
    run, _step = an_agent_job_step(tmp_path, lambda: "")
    assert checks.step(run, {"check": "no-such-check"})[0] == "failed"


def test_a_daily_check_with_no_board_to_tell_is_not_retried_for_a_week_and_a_persons_job_still_is():
    daily = {"id": "s-1", "state": "failed", "at": 1.0, "by": {"who": daily_checks.WHO, "board": ""}}
    assert notice.send(daily, client=object()) == ""
    assert "no board" in notice.send({**daily, "by": {"who": "user a", "board": ""}}, client=object())


# -- the daily jobs are installed by the device itself, and the app lists what each check came to ------------------------------

def installed(asked: list) -> list[dict]:
    return keeper.install(begin=asked.append)


def test_the_daily_jobs_are_installed_once_repeat_every_day_and_stay_cancelled_when_a_person_cancels_them(monkeypatch):
    began: list[str] = []
    first = installed(began)
    assert sorted(job["name"] for job in first) == ["daily-card-checks", "daily-compute-checks", "daily-core-checks"]
    assert all(job["every"] == 24 * 3600 and job["latest"] - job["at"] >= 20 * 3600 for job in first)
    assert installed(began) == [], "the second look finds both and adds nothing"
    record.cancel(first[0]["id"], "a person")
    assert installed(began) == [], "a daily job a person cancelled is not made again while the setting is on"
    assert len(began) == 3


def test_turning_the_daily_checks_off_ends_and_removes_them_and_turning_them_on_installs_them_afresh(monkeypatch):
    first = installed([])
    record.cancel(first[0]["id"], "a person")
    features.switch(daily_checks.FEATURE, False)
    assert installed([]) == [], "off: nothing is installed"
    ended = [one for one in record.jobs() if one["state"] in record.ENDED]
    live = [one for one in record.jobs() if one["state"] not in record.ENDED]
    assert not live or all(one["cancel"]["by"] == daily_checks.OFF for one in live)
    installed([])
    assert record.jobs() == [], f"off removed every daily job and record, {len(ended)} of them ended"
    features.switch(daily_checks.FEATURE, True)
    assert sorted(job["name"] for job in installed([])) == ["daily-card-checks", "daily-compute-checks", "daily-core-checks"], "on installs them afresh"


def test_the_daily_checks_are_on_until_the_owner_turns_them_off():
    assert daily_checks.FEATURE in features.FEATURES and features.FEATURES[daily_checks.FEATURE].stage == "stable"
    assert features.enabled(daily_checks.FEATURE) is True
    features.switch(daily_checks.FEATURE, False)
    assert features.enabled(daily_checks.FEATURE) is False


def test_a_shipped_daily_file_holds_check_lines_and_nothing_else(tmp_path):
    for line in ("bench quants report --set qwen3.8-27b", "agent-job --model m --task x", "remove-model hf:a/b/c.gguf"):
        (tmp_path / "bad.job").write_text(f"check host-runtime\n{line}\n", encoding="utf-8")
        with pytest.raises(ValueError, match=r"holds .*nothing else"):
            keeper.install(begin=lambda _job: None, folder=tmp_path)
    assert record.jobs() == []


def test_a_job_no_process_can_take_is_not_made_again_at_once_and_waits_longer_after_each():
    clock = [time.time()]

    def failing(job: str) -> None:
        """A start that no process took, as `spawn.begin` leaves the job."""
        record.update(job, lambda kept: kept.update(state="failed", why="no process took it within 90s: none", ended=clock[0],
                                                    notice={"sent": clock[0], "error": ""}))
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
    made = []
    for n in range(record.KEEP_ENDED + 5):
        job = record.create({"name": f"n{n}", "at": now, "latest": now, "max_hours": 1.0, "created": now + n, "steps": [], "by": {"cwd": "/"},
                             "code": {}, "pins": {}, "child": None})
        record.update(job["id"], lambda kept, n=n: kept.update(state="done", ended=now - 40 * 86400 + n, notice={"sent": now, "error": ""}))
        made.append(job["id"])
    owed = record.create({"name": "owed", "at": now, "latest": now, "max_hours": 1.0, "created": now - 1, "steps": [], "by": {"cwd": "/"},
                          "code": {}, "pins": {}, "child": None})
    record.update(owed["id"], lambda kept: kept.update(state="failed", ended=now - 40 * 86400 - 1, notice={"sent": 0.0, "error": "no board"}))
    owing = record.create({"name": "owing", "at": now, "latest": now, "max_hours": 1.0, "created": now - 2, "steps": [], "by": {"cwd": "/"},
                           "code": {}, "pins": {}, "child": None})
    record.update(owing["id"], lambda kept: kept.update(state="failed", ended=now - 3600, notice={"sent": 0.0, "error": "no board"}))
    gone = record.prune()
    assert set(gone) == {owed["id"], *made[:6]}, "the oldest past the newest 30 go; a notice tried for a week or sent is not owed"
    assert not any(record.folder(one).exists() for one in gone)
    assert owing["id"] in {one["id"] for one in record.jobs()}, "a notice still owed keeps its record"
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
    core = next(job for job in installed([]) if job["name"] == "daily-core-checks")
    record.cancel(core["id"], "a person")
    now = time.time()
    record.update(core["id"], lambda kept: kept.update(ended=now - 30 * 86400, notice={"sent": now, "error": ""}))   # long ago, told
    for n in range(record.KEEP_ENDED + 1):   # thirty-one ended jobs after it, so it is the oldest of them all
        other = record.create({"name": f"other{n}", "at": now, "latest": now, "max_hours": 1.0, "created": now + n + 1, "steps": [],
                               "by": {"cwd": "/"}, "code": {}, "pins": {}, "child": None})
        record.update(other["id"], lambda kept, n=n: kept.update(state="done", ended=now + n + 1, notice={"sent": now, "error": ""}))
    assert core["id"] not in record.prune() and record.load(core["id"]) is not None
    assert installed([]) == [], "the cancelled daily job stays cancelled: its record is what says so"


def test_a_job_planted_under_a_daily_jobs_name_neither_stops_the_device_nor_stands_in_for_it():
    now, where = time.time(), str(checks.DAILY.resolve())

    def plant(name: str, names: list[str], *, cancelled: bool) -> None:
        one = record.create({"name": name, "at": now + 3600, "latest": now + 7200, "every": 86400.0, "max_hours": 1.0, "created": now - 5,
                             "steps": [{"n": n, "line": n, "kind": "check", "check": check, "role": "step", "words": f"check {check}"}
                                       for n, check in enumerate(names, start=1)],
                             "by": {"who": "agent planted", "cwd": where}, "code": {}, "pins": {}, "child": None})
        if cancelled:
            record.cancel(one["id"], "agent planted")

    plant("daily-core-checks", ["host-runtime", "app-answers", "kill-helper"], cancelled=True)   # cancelled: a person's cancel to the keeper
    plant("daily-card-checks", ["free-card", "agent-round-trip"], cancelled=False)   # live, with the checks the shipped file holds
    plant("daily-compute-checks", ["local-compute-used"], cancelled=False)
    assert sorted(job["name"] for job in installed([])) == ["daily-card-checks", "daily-compute-checks", "daily-core-checks"], "the device made its own"
    assert installed([]) == []


def test_a_checks_last_answer_is_what_the_app_lists_and_a_missed_run_is_a_skip_with_its_reason():
    installed([])
    pending = {one["name"]: one for one in checks.report()}
    assert set(pending) == {one.name for one in checks.CHECKS} and {one["state"] for one in pending.values()} == {"pending"}
    core, card = (next(job for job in record.jobs() if job["name"] == name) for name in ("daily-core-checks", "daily-card-checks"))
    n = {step["check"]: step["n"] for step in core["steps"]}
    now = time.time()
    record.update(core["id"], lambda kept: kept.update(runs=[{
        "at": now - 60, "started": now - 50, "ended": now - 40, "state": "failed", "why": "step 2 failed",
        "results": {str(n["host-runtime"]): {"state": "ok", "why": "the host runs the selected runtime"},
                    str(n["app-answers"]): {"state": "failed", "why": "KeyError: 'room' after the start"},
                    str(n["kill-helper"]): {"state": "skipped", "why": "no source checkout"}}}]))
    record.update(card["id"], lambda kept: kept.update(runs=[{"at": now - 60, "started": 0, "ended": now - 40, "state": "missed",
                                                             "why": "the device was not free", "results": {}}]))
    listed = {one["name"]: one for one in checks.report()}
    assert [listed[name]["state"] for name in ("host-runtime", "app-answers", "kill-helper")] == ["pass", "fail", "skipped"]
    assert listed["app-answers"]["why"] == "KeyError: 'room' after the start"
    assert listed["free-card"]["state"] == listed["agent-round-trip"]["state"] == "skipped"
    assert "the device was not free" in listed["free-card"]["why"] and listed["free-card"]["at"]


def test_a_job_that_only_has_a_daily_jobs_name_is_not_taken_for_it():
    """The report matches a daily job by who made it and the checks it holds, not by its name: somebody else's job called
    `daily-core-checks` that says everything passed is not what the device checked."""
    now = time.time()
    one = record.create({"name": "daily-core-checks", "at": now, "latest": now + 60, "every": 3600.0, "max_hours": 1.0, "created": now,
                         "steps": [{"n": 1, "line": 1, "kind": "check", "check": "app-answers", "role": "step", "words": "check app-answers"}],
                         "by": {"who": "user somebody", "cwd": "/"}, "code": {}, "pins": {}, "child": None})
    record.update(one["id"], lambda kept: kept.update(runs=[{"at": now, "started": now, "ended": now, "state": "done", "why": "",
                                                            "results": {"1": {"state": "ok", "why": "all well"}}}]))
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
    clock, ended = Clock(), {}
    for held in ("core", "compute", "card"):
        text = "".join(f"check {name}\n" for name in daily_checks.names_in(held))
        made = cli.add_job(job_file(tmp_path, text), cli.Asked(clock.now - 1, clock.now + 600, name=daily_checks.job_name(held)),
                           identity=ME, cwd=tmp_path, begin=lambda _job: None)
        ended[held] = drive(made, broker, clock)
    assert ended == {"core": "done", "compute": "done", "card": "missed"}, "only the card's checks wait for the device"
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
        cli.add_job(folders[1] / f"{job['name'].split('-')[1]}.job", cli.Asked(now, now + 3600, name=job["name"], every=checks.EVERY_S),
                    identity=checks.BY, cwd=folders[1], begin=lambda _job: None)
    assert len([one for one in record.jobs() if one["state"] == "waiting"]) == 6
    assert keeper.install(begin=began.append, folder=folders[1]) == []
    waiting = [one for one in record.jobs() if one["state"] == "waiting"]
    assert sorted(one["name"] for one in waiting) == ["daily-card-checks", "daily-compute-checks", "daily-core-checks"]
    assert {one["by"]["cwd"] for one in waiting} == {str(folders[1].resolve())}, "the newest of each stays"
    core = next(one for one in waiting if one["name"] == "daily-core-checks")
    record.cancel(core["id"], "a person")
    assert keeper.install(begin=began.append, folder=folders[0]) == [], "a person's cancel stays across an update"
    assert sorted(one["name"] for one in record.jobs() if one["state"] == "waiting") == ["daily-card-checks", "daily-compute-checks"]
