"""The daily checks of Poolhouse's core flows, which the device runs itself as scheduled jobs (`poolhouse.schedule.checks`).

Each check answers pass, fail, or skipped with the reason, and the app lists the answers. The processes here are real (the
sentinels a test run must not signal, the broker and its claims, a real log file read back); the one thing no test can have is an
installed model, so the round trip is run on the plumbing stand-in for `poolhouse-agent` that `schedule_kit` names, and its skip
paths are the real ones.
"""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

import psutil
import pytest
from reservation_kit import Wire
from test_schedule import (  # noqa: F401 - unboxed is the fixture these tests use
    ME,
    an_agent_task_step,
    job_file,
    unboxed,
)
from test_schedule_runner import drive

from poolhouse import agent_task_record, joblines, schedule_record as record
from poolhouse.schedule import checks, cli, execute, keeper, steps
from poolhouse.serve import broker_holds

pytest_plugins = ["serve_node", "reservation_kit", "schedule_kit"]
pytestmark = [pytest.mark.usefixtures("serve_leases", "unboxed"), pytest.mark.slow]
SELECTED, OLDER = "a" * 40, "b" * 40


def test_the_five_core_flows_each_have_one_check_and_the_shipped_job_files_name_exactly_those(tmp_path):
    assert {one.name for one in checks.CHECKS} == {"free-card", "host-runtime", "app-answers", "agent-round-trip", "test-hygiene"}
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
    return [one for one in psutil.process_iter(["cmdline"]) if checks.SENTINEL in " ".join(one.info["cmdline"] or [])]


def test_a_test_run_that_signals_a_process_outside_itself_fails_the_check_and_one_that_does_not_passes(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "test").write_text("", encoding="utf-8")

    def innocent(_where: Path) -> int:
        return 0

    def sweeping(_where: Path) -> int:
        for one in sentinels():   # what a run-ending sweep by name did to 216 of 570 processes
            os.kill(one.pid, signal.SIGTERM)
        time.sleep(0.5)
        return 0

    assert checks.test_hygiene(root=tmp_path, tests=innocent)[0] == "ok"
    assert sentinels() == [], "the check removes the processes it started"
    state, why = checks.test_hygiene(root=tmp_path, tests=sweeping)
    assert state == "failed" and "outside" in why, why
    assert sentinels() == []
    state, why = checks.test_hygiene(root=None, tests=innocent)
    assert state == "skipped" and "source checkout" in why


# -- free the graphics card ---------------------------------------------------------------------------------------------------

def test_the_card_check_passes_when_down_leaves_only_this_jobs_reservation_and_fails_naming_what_still_holds(device_broker):
    broker, _process = device_broker
    wire = Wire(broker, os.getpid())
    assert wire.claim(broker_holds.JOB_CLAIM, {"purpose": "a scheduled job"})["granted"]
    assert checks.free_card(down=lambda: 0, wire=wire)[0] == "ok"
    holder, = [_process()]
    assert broker.claim(broker_holds.MODEL_START + "x", holder.pid, {"purpose": "a start nobody ended"})["granted"]
    state, why = checks.free_card(down=lambda: 0, wire=wire)
    assert state == "failed" and "a start nobody ended" in why, why
    state, why = checks.free_card(down=lambda: 2, wire=wire)
    assert state == "failed" and "exit 2" in why, why


# -- a local agent task round trip --------------------------------------------------------------------------------------------

def test_the_round_trip_is_skipped_with_its_reason_when_no_model_is_installed_or_the_card_is_busy(tmp_path):
    run, step = an_agent_task_step(tmp_path, lambda: "")
    state, why = checks.agent_round_trip(run, step, models=lambda: [], blockers=lambda: [])
    assert state == "skipped" and "no model is installed" in why
    model = type("Installed", (), {"path": Path("/models/small.gguf"), "format": "gguf", "size_bytes": 1})()
    state, why = checks.agent_round_trip(run, step, models=lambda: [model], blockers=lambda: ["the device is claimed: a bench"])
    assert state == "skipped" and "the card is not free" in why and "a bench" in why


def test_the_round_trip_asks_the_smallest_installed_model_and_passes_when_its_agent_task_is_done(tmp_path, agent_task_command,
                                                                                                monkeypatch):
    """PLUMBING: the stand-in for `poolhouse-agent` starts nothing and asks no model (schedule_kit); the choice of model and the
    reading of the agent task's end are the real code."""
    monkeypatch.setattr(agent_task_record, "state_of", lambda _name: ("done", ""))
    run, step = an_agent_task_step(tmp_path, lambda: "")
    asked: list[str] = []
    ran = execute._one_agent_task
    monkeypatch.setattr(execute, "_one_agent_task", lambda _run, _asked, model, label: asked.append(model) or ran(_run, _asked, model, label))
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
               "test-hygiene": ("failed", "a process outside the run was signalled")}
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


# -- the daily jobs are installed by the device itself, and the app lists what each check came to ------------------------------

def installed(asked: list) -> list[dict]:
    return keeper.install(begin=asked.append)


def test_the_daily_jobs_are_installed_once_repeat_every_day_and_are_put_back_when_cancelled(monkeypatch):
    began: list[str] = []
    first = installed(began)
    assert sorted(job["name"] for job in first) == ["daily-card-checks", "daily-core-checks"]
    assert all(job["every"] == 24 * 3600 and job["latest"] - job["at"] >= 20 * 3600 for job in first)
    assert installed(began) == [], "the second look finds both and adds nothing"
    record.cancel(first[0]["id"], "a person")
    [again] = installed(began)
    assert again["name"] == first[0]["name"] and len(began) == 3


def test_a_checks_last_answer_is_what_the_app_lists_and_a_missed_run_is_a_skip_with_its_reason(monkeypatch):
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
                    str(n["test-hygiene"]): {"state": "skipped", "why": "no source checkout"}}}]))
    record.update(card["id"], lambda kept: kept.update(runs=[{"at": now - 60, "started": 0, "ended": now - 40, "state": "missed",
                                                             "why": "the device was not free", "results": {}}]))
    listed = {one["name"]: one for one in checks.report()}
    assert [listed[name]["state"] for name in ("host-runtime", "app-answers", "test-hygiene")] == ["pass", "fail", "skipped"]
    assert listed["app-answers"]["why"] == "KeyError: 'room' after the start"
    assert listed["free-card"]["state"] == listed["agent-round-trip"]["state"] == "skipped"
    assert "the device was not free" in listed["free-card"]["why"] and listed["free-card"]["at"]


def test_the_scheduled_page_route_lists_the_checks_with_their_states(tmp_path, monkeypatch):
    from test_schedule_ui import Serving, signed_in  # the daemon and its sign-in are real
    installed([])
    server = Serving(tmp_path)
    server.ui.settings.setup_done = True
    try:
        status, body, _headers = server.call("/ui/schedule", cookie=signed_in(server))
    finally:
        server.close()
    assert status == 200, body
    assert {one["name"]: one["state"] for one in body["checks"]} == {one.name: "pending" for one in checks.CHECKS}
