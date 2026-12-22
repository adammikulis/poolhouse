"""Who the jobs answer to, on a real node: a release records the jobs, a job runs under the runner's own session on any computer, so no
lead has to stay live, no unattended agent grades, a lead's grade comes from its own session and any live main session may give it, an ended run is
settled by `backlog wait` or the grade, and facts are saved only with accepted work. Git is real; the runner's computer is `test_backlog_run.Computer`, which gives its own run of a check. No model is served or asked."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from agent_job_kit import agent_names, said
from backlog_kit import project as spec_project, spec
from test_backlog_run import Computer, ended, release

from poolhouse import (
    agent_job_memory,
    agent_job_record,
    agent_jobs,
    backlog,
    backlog_cli,
    backlog_keep,
    backlog_ledger,
    backlog_run,
    isolation,
    job_cli,
    jobs,
)
from poolhouse.lock import Busy

pytest_plugins = ["node_kit", "agent_job_kit"]
ACCEPTING = ["grade", "run-1", "correct", "--critique", "the file is gone", "--check", "test ! -e junk.txt => exit 0"]


@pytest.fixture
def backlogged(lead_node):
    node, lead, checkout = lead_node
    root = spec_project(checkout.resolve())
    spec(root, "junk-job")
    return node, lead, root


@pytest.fixture
def ran(backlogged, monkeypatch):
    """A job's agent_jobs that has ended with its work committed, which nothing has looked at since: the node, its lead, the project and the
    runner's computer, which `backlog wait` and `grade` are given too."""
    node, lead, root = backlogged
    computer = Computer()
    computer.board = node.board
    host = computer.host()
    monkeypatch.setattr(agent_job_record, "alive", lambda _name: True)
    release(root, lead.name)
    assert backlog_run.step(root, host)[0] == "launched"
    monkeypatch.setattr(backlog_run, "Host", lambda *_a, **_k: host)
    ended("run-1")
    return node, lead, root, computer


DETACHED = """
import sys
sys.path[:0] = %(paths)r
import pytest  # a test run: the state root may be moved to the node of the test
import json, os, time
from pathlib import Path
from poolhouse import agent_job_record, agent_jobs, backlog_run, job_cli, jobs, node_launch
from poolhouse.isolation import ancestry
deadline = time.monotonic() + 30
while os.getppid() == int(sys.argv[1]) and time.monotonic() < deadline:   # the command that started it has not ended yet
    time.sleep(0.02)
node_launch.default_state = lambda: Path(%(state)r)


agent_jobs.runner_argv = lambda _name: (sys.executable, "-c", "import time; time.sleep(300)")   # a stand-in, not a model: nothing leases one
host = backlog_run.Host(job_cli.main, status=lambda: {"claims": {}, "servers": []}, land=lambda _root: [], tell=lambda _root, _news: [],
                      servers=lambda: {8080: {"model": %(model)r, "context": 262144, "parallel": 1}}, live=lambda _entry: True,
                      measuring=lambda: None, busy=lambda _url: False, queued=lambda _url: 0, takes=lambda _model: True, idle_s=0.0)
placed = ancestry.attest().agent   # asked, as the widening is, before a start registers the job agent's session from this process
step = backlog_run.step(Path(%(root)r), host)
made = [agent_job_record.load(name) for name in agent_job_record.names()]
for job in jobs.of_kind("agent"):   # the stand-ins end with this script
    if run := agent_job_record.runner(job.id):
        jobs.stop_run(run, grace_s=0.0)
runner = host.session({"board": %(board)r}, Path(%(root)r)).whoami()
print("RESULT " + json.dumps({"placed": placed, "step": step, "runner": [runner.name, runner.parent, runner.harness],
                              "made": [[each.lead, each.source, each.spec] for each in made]}), flush=True)
"""
STARTS = """
import os, subprocess, sys
subprocess.Popen([sys.executable, "-c", sys.argv[1], str(os.getpid())], start_new_session=True, stdin=subprocess.DEVNULL,
                 stdout=open(sys.argv[2], "w"), stderr=subprocess.STDOUT)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the node places no process on Windows")
def test_a_detached_runner_the_node_places_nowhere_starts_the_job_under_its_own_session(backlogged, tmp_path, capsys):
    """`backlog run --detach`: the command ends, and the runner, left to the system's first process, is a marked agent's with no session above it."""
    node, lead, root = backlogged
    spec(root, "junk-job", memory=False)   # a recall may lease an embedding model
    assert job_cli.main(["backlog", "release", "--why", "go", "--project", str(root)]) == 0, said(capsys)
    here = Path(__file__).resolve().parent
    code = DETACHED % {"paths": [str(here.parent / "src"), str(here), str(here.parent)], "state": str(node.state), "root": str(root),
                       "lead": lead.name, "model": f"{backlog_keep.JOB_SERVE['model']}.gguf", "board": node.board}
    out = tmp_path / "runner.log"
    env = node.env(None, {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": lead.session})
    subprocess.run([sys.executable, "-c", STARTS, code, str(out)], env=env, cwd=root, check=True, timeout=60)
    deadline = time.monotonic() + 120
    while not (found := [line for line in out.read_text().splitlines() if line.startswith("RESULT ")]) and time.monotonic() < deadline:
        time.sleep(0.2)
    heard = out.read_text()
    assert found, heard
    result = json.loads(found[0][len("RESULT "):])
    assert result["placed"] is False, "the control: the node finds no session above the runner"
    assert result["step"][0] == "launched", heard
    name, parent, harness = result["runner"]
    assert (parent, harness) == ("", backlog_keep.HARNESS) and name != lead.name, "a main session of the runner's own, which outlives the lead's"
    assert result["made"] == [[name, str(root), "junk-job"]], "in the project itself, under the runner's session"


def test_a_detached_runner_starts_in_its_project_so_the_folder_it_was_started_from_may_go(backlogged, tmp_path, monkeypatch, capsys):
    _node, _lead, root = backlogged
    asked: list[tuple[list[str], Path]] = []

    def run_detached(job: jobs.Job, *, cwd: Path, log: Path, **_more) -> jobs.Run:   # no process: the watcher would start the real runner
        asked.append((list(job.argv), Path(cwd)))
        return jobs.begin(job, log=str(log))

    monkeypatch.setattr(jobs, "run_detached", run_detached)
    monkeypatch.chdir(tmp_path)
    assert job_cli.main(["backlog", "run", "--detach", "--project", str(root)]) == 0, said(capsys)
    [(argv, folder)] = asked
    assert argv[argv.index("backlog"):][:2] == ["backlog", "run"] and folder == root and Path.cwd() == tmp_path.resolve()
    assert backlog_ledger.runner_running(), "the runner is a run of a job of the store"
    assert jobs.load(backlog_ledger.RUNNER).argv == tuple(argv)
    with pytest.raises(Busy, match="already running"):
        backlog_ledger.start_runner(root, [], log=tmp_path / "again.log", same_interpreter=True)


def state(root) -> str:
    return backlog_ledger.read(root)["jobs"]["junk-job"]["state"]


def test_a_release_records_each_job_as_it_stands(backlogged, capsys):
    _node, _lead, root = backlogged
    assert job_cli.main(["backlog", "release", "--why", "go", "--project", str(root)]) == 0, said(capsys)
    [found] = backlog.load(root)[0]
    assert backlog_ledger.read(root)["release"]["jobs"] == {"junk-job": backlog_run.spec_digest(root, found)}


def test_a_jobs_agent_job_starts_where_there_is_no_sandbox(backlogged, detached, monkeypatch, capsys):
    node, lead, root = backlogged
    monkeypatch.setattr(sys.modules["poolhouse.isolation.capability"], "_family", lambda: "win32")   # a platform with none
    assert job_cli.main(["start", "--task", "work it", "--edit", "--project", str(root), "--spec", "junk-job", "--model", "canned.gguf"]) == 0, \
        said(capsys)
    [name] = agent_names(node, lead)
    assert agent_job_record.load(name).spec == "junk-job" and len(detached) == 1


def test_a_live_main_session_that_did_not_release_the_runner_grades_and_accepts_a_job_and_a_subagent_does_not(ran, monkeypatch, capsys):
    """The releasing lead may have ended long since: whichever lead comes judges the work that waits for one."""
    node, lead, root, _computer = ran
    helper = node.member("a-helper", parent=lead)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", lead.session)
    monkeypatch.setenv("POOLHOUSE_SUBAGENT", helper.session)
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_AGENT", helper.name)
    job_cli.main([*ACCEPTING, "--as", helper.name])
    assert state(root) == "review", said(capsys)
    for name in ("POOLHOUSE_SUBAGENT", "POOLHOUSE_WORKSPACE_AGENT"):
        monkeypatch.delenv(name)
    local = node.member("a-local-lead", model=f"{backlog_keep.JOB_SERVE['model']}.gguf")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", local.session)
    job_cli.main(ACCEPTING)
    assert state(root) == "review", "a main session on the job model's family judges no job"
    later = node.member("a-later-lead")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", later.session)
    assert job_cli.main(ACCEPTING) == 0, said(capsys)
    assert state(root) == "accepted", "a main session's checked grade decides"


def test_only_an_agent_job_of_the_runners_own_session_is_answered_through_it(ran, monkeypatch, capsys):
    node, lead, root, _computer = ran
    rec = agent_job_record.load("run-1")
    agent_job_record.save(dataclasses.replace(rec, lead=lead.name))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", lead.session)
    assert job_cli.main(["backlog", "answer", "junk-job", "--why", "the root one", "--project", str(root)]) != 0
    assert "no backlog runner's session" in said(capsys)
    assert not [e for e in node.session(lead).read(inbox=False, limit=100).entries if e.fields.get("type") == "answer"]


def test_jobs_wait_settles_an_ended_run_that_no_runner_polls(ran, capsys):
    _node, _lead, root, computer = ran
    assert job_cli.main(["backlog", "wait", "--project", str(root)]) == 0
    assert "review branch agent/run-1" in said(capsys) and state(root) == "review" and computer.rechecked


def test_a_grade_settles_the_ended_run_it_grades(ran, capsys):
    _node, _lead, root, computer = ran
    assert job_cli.main(ACCEPTING) == 0, said(capsys)
    assert state(root) == "accepted" and computer.rechecked


def test_no_unattended_agent_grades(ran, monkeypatch, capsys):
    _node, lead, root, _computer = ran
    monkeypatch.setattr(isolation.ancestry, "unattended", lambda: True)
    assert job_cli.main([*ACCEPTING, "--as", lead.name]) == 2, said(capsys)
    assert agent_job_record.graded("run-1")["grades"] == [] and state(root) == "running"


def test_a_leads_grade_comes_from_its_own_session_and_from_no_other_that_names_it(ran, monkeypatch, capsys):
    node, lead, root, _computer = ran
    other = node.member("another-session")
    for native in (other.session, ""):   # another session, and a process that dropped its identity
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", native)
        assert job_cli.main([*ACCEPTING, "--as", lead.name]) == 2
        assert "its own live session" in said(capsys) and agent_job_record.graded("run-1")["grades"] == [] and state(root) == "running"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", lead.session)
    assert job_cli.main(ACCEPTING) == 0, said(capsys)
    assert state(root) == "accepted"


def as_runner(node, monkeypatch, *, running: bool = True):
    """The runner's own session on the node, made the agent's lead as the runner is, and with ``running`` the one the commands run in."""
    runner = node.member("the-runners-session", harness=backlog_keep.HARNESS)
    agent_job_record.save(dataclasses.replace(agent_job_record.load("run-1"), lead=runner.name))
    if running:
        monkeypatch.setenv("POOLHOUSE_SESSION_HARNESS", backlog_keep.HARNESS)
        monkeypatch.setenv("POOLHOUSE_SESSION_ID", runner.session)
    return runner


@pytest.mark.parametrize("named", [False, True], ids=["run in it", "named by another"])
def test_the_runners_own_session_grades_no_work(ran, monkeypatch, capsys, named):
    node, _lead, root, _computer = ran
    runner = as_runner(node, monkeypatch, running=not named)
    assert job_cli.main([*ACCEPTING, *(["--as", runner.name] if named else [])]) == 2
    assert "grades nothing" in said(capsys) and agent_job_record.graded("run-1")["grades"] == [] and state(root) == "running"


def test_the_runners_own_session_lands_nothing(ran, monkeypatch, capsys):
    node, _lead, root, _computer = ran
    assert job_cli.main(ACCEPTING) == 0, said(capsys)
    as_runner(node, monkeypatch)
    said(capsys)
    assert job_cli.main(["backlog", "land", "junk-job", "--project", str(root)]) == 2
    assert "lands nothing" in said(capsys) and not backlog_ledger.read(root)["jobs"]["junk-job"].get("landing")


@pytest.mark.parametrize("lower", [["correct", "--critique", "the file is gone"], ["wrong", "--critique", "it broke", "--check", "x => y"],
                                   ["partly", "--critique", "half of it"]], ids=["correct with no check", "wrong", "partly"])
def test_only_a_checked_correct_lands_with_its_grade(ran, monkeypatch, capsys, lower):
    landed: list[str] = []
    monkeypatch.setattr(backlog_cli, "land", lambda _root, ident, **_more: landed.append(ident) or 0)
    assert job_cli.main([*ACCEPTING, "--land"]) == 0 and landed == ["junk-job"], said(capsys)
    said(capsys)
    status = job_cli.main(["grade", "run-1", *lower, "--land"])
    heard = said(capsys)
    assert status == 1 and landed == ["junk-job"] and "nothing to land" in heard, heard


def test_the_accept_stays_with_the_lead_that_gave_it_until_that_lead_ends(ran, monkeypatch, capsys):
    node, lead, root, _computer = ran
    assert job_cli.main(ACCEPTING) == 0, said(capsys)
    later = node.member("a-later-lead")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", later.session)
    said(capsys)
    assert job_cli.main(ACCEPTING) == 0
    heard = said(capsys)
    assert f"accepted by {lead.name}" in heard, heard
    assert job_cli.main(["backlog", "land", "junk-job", "--project", str(root)]) == 2
    assert "the lead that accepted the work lands it" in said(capsys)
    node.session(lead).retire()
    assert job_cli.main(ACCEPTING) == 0, said(capsys)
    assert backlog_ledger.read(root)["jobs"]["junk-job"]["accepted_by"] == later.name


def test_work_that_was_sent_back_saves_no_fact_whatever_its_grade(ran, capsys):
    _node, _lead, root, computer = ran
    computer.fails = "its check does not pass"
    agent_job_memory.propose("run-1", "the parser lives in one module")
    digest = agent_job_memory.proposals("run-1")[0]
    assert job_cli.main([*ACCEPTING, "--facts", digest]) == 0
    heard = said(capsys)
    assert "has not accepted" in heard and state(root) == "returned" and agent_job_memory.held("run-1")["saved"] is None, heard


def test_the_result_and_the_record_show_every_proposed_fact(ran, capsys):
    agent_job_memory.propose("run-1", "the parser lives in one module")
    for words in (["result", "run-1"], ["record", "run-1"]):
        assert job_cli.main(words) == 0
        assert "the parser lives in one module" in said(capsys), words
