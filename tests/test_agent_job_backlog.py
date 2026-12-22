"""A backlog job end to end: the lead releases the runner, the runner starts a real agent_jobs under its own session, the agent recalls and
proposes a fact, asks and runs the check, a lead answers through the runner (`backlog answer`), the runner runs the check again on the commit itself,
the lead reads the fact and grades, and only then is the fact saved.

PLUMBING ONLY: no model is served and no OpenCode runs. The board, the store, git, the hook and the lead server are real; a marked script
(`STAND_IN`, NOT A MODEL and NOT OPENCODE) stands in the harness's place.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from agent_job_kit import agent_names, said
from backlog_kit import committed, project as spec_project, spec, work

from poolhouse import (
    agent_job_memory,
    agent_job_passes,
    agent_job_record,
    agent_job_resume,
    agent_job_run,
    agent_jobs,
    backlog,
    backlog_check,
    backlog_keep,
    backlog_ledger,
    backlog_run,
    isolation,
    job_cli,
    lead_bridge,
    testentry,
)
from poolhouse.memory.project import detect
from poolhouse.memory.store import Setup, Store
from tests import isolation_kit as kit, memory_keys

pytest_plugins = ["node_kit", "agent_job_kit"]
ring = memory_keys.ring
CANNED = "[CANNED RESPONSE, NOT A MODEL]"
MODEL = f"{backlog_keep.JOB_SERVE['model']}.gguf"

STAND_IN = r'''#!{python}
# PLUMBING ONLY: not OpenCode, and no model: a backlog job's run, by fixed rules
import json, os, re, subprocess, sys

config = json.load(open(os.environ["OPENCODE_CONFIG"]))
plugin = open(os.path.join(config["plugins"][0], "index.js")).read()
cfg = json.loads(re.search(r"^const cfg = (.*);$", plugin, re.M).group(1))
task = sys.stdin.read()


def hook(event, payload):
    subprocess.run([*cfg["hook"], event], input=json.dumps(payload), capture_output=True, text=True, check=True)


def line(kind, **part):
    print(json.dumps({{"type": kind, "sessionID": "plumbing", "part": part}}), flush=True)


hook("post", {{"loaded": True}})
line("step_start")
talk = subprocess.Popen(config["mcp"]["lead"]["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def rpc(number, method, **params):
    talk.stdin.write(json.dumps({{"jsonrpc": "2.0", "id": number, "method": method, "params": params}}) + "\n")
    talk.stdin.flush()
    return json.loads(talk.stdout.readline())["result"]


def lead(number, name, **arguments):
    return rpc(number, "tools/call", name=name, arguments=arguments)["content"][0]["text"]


rpc(1, "initialize")
recalled = lead(2, "recall", query="junk")
proposed = lead(3, "remember", fact="the root module is at the top")
answer = lead(4, "ask", question="which junk is meant?")
lead(5, "note", text="removing junk.txt")
os.remove("junk.txt")
command = task.split("exactly as written, with no pipe after it:\n    ")[1].split("\n")[0]
hook("pre", {{"tool_name": "Bash", "tool_input": {{"command": command}}, "tool_use_id": "c"}})
status = subprocess.run(["/bin/sh", "-c", command], check=False).returncode
hook("post", {{"tool_use_id": "c"}})
line("tool_use", id="c", tool="shell", state={{"status": "completed", "input": {{"command": command}}, "metadata": {{"exit": status}}}})
line("text", text=f"{canned} offered={{','.join(cfg['tools'])}} | recalled={{recalled}} | proposed={{proposed}} | answer={{answer}} | ")
line("step_finish", reason="stop", tokens={{"input": 1, "output": 1}})
'''


@pytest.fixture
def backlogging(lead_node, detached, tmp_path, monkeypatch):
    """A lead, a git project and the marked script in OpenCode's place."""
    node, lead, checkout = lead_node
    script = tmp_path / "release" / "opencode"
    script.parent.mkdir()
    script.write_text(STAND_IN.replace("{canned}", CANNED).format(python=os.path.realpath(sys.executable)))
    script.chmod(0o755)

    @contextlib.contextmanager
    def leased(_model, _say, adopt_only=False):
        yield "http://127.0.0.1:9", SimpleNamespace(serving=SimpleNamespace(slot_context=8192)), "canned.gguf"

    monkeypatch.setattr(agent_job_passes, "leased", leased)
    monkeypatch.setattr(agent_job_passes.harnessing, "binary_for", lambda _name, **_: str(script))
    monkeypatch.setattr(agent_job_resume.claude, "alias_of", lambda _url, _model: kit.MODEL)
    monkeypatch.setattr(lead_bridge, "POLL_S", 0.05)
    monkeypatch.setenv("POOLHOUSE_HOME", str(node.state.parent))
    before = signal.getsignal(signal.SIGTERM)
    yield node, lead, checkout.resolve()
    signal.signal(signal.SIGTERM, before)
    lead_bridge.STOPPED.clear()


def answering(node, lead, name, answer):
    """``answer`` is run once the agent has asked ``lead`` something, from another thread: the agent waits for it."""
    def answers():
        deadline = time.time() + 120
        while time.time() < deadline and not done.is_set():
            try:
                if [e for e in node.session(lead).read(inbox=True).entries if e.fields["type"] == "question" and e.sender == name]:
                    answer()
                    return
            except (OSError, RuntimeError):   # the node of the test is gone
                return
            time.sleep(0.05)

    done = threading.Event()
    thread = threading.Thread(target=answers, daemon=True)
    thread.start()
    thread.done = done
    return thread


def host(**more) -> backlog_run.Host:
    """The runner on a computer whose job model is served and unused; its agents start with one pass and no self-check."""
    def start(words: list[str]) -> int:
        return job_cli.main([*words, *(("--no-review", "--resumes", "0") if words[0] == "start" else ())])

    return backlog_run.Host(start, status=lambda: {"claims": {}, "servers": []}, land=lambda _root: [], tell=lambda _root, _news: [],
                          servers=lambda: {8080: {"model": MODEL, "context": 262_144, "parallel": 1}}, live=lambda _entry: True,
                          measuring=lambda: None, busy=lambda _url: False, queued=lambda _url: 0, takes=lambda _model: True, idle_s=0.0, **more)


def remembered(root, text: str = "") -> list[str]:
    mine = Store(setup=Setup(project=detect(explicit=root)))
    try:
        if text:
            mine.add(text, "note", "agent-observed")
        return [fact.text for fact in mine.facts()]
    finally:
        mine.close()


def test_a_job_is_run_asked_about_reported_graded_and_only_then_remembered(backlogging, capsys):
    node, lead, checkout = backlogging
    root = spec_project(checkout)
    spec(root, "junk-job", prompt="Delete junk.txt.", closes=True)
    committed(root)
    remembered(root, "junk.txt is listed by no other file")
    assert job_cli.main(["backlog", "release", "--why", "the speed changes are in", "--project", str(root)]) == 0, said(capsys)
    assert backlog_ledger.read(root)["release"]["lead"] == lead.name
    runner = node.member("the-backlog-runner", model="", harness=backlog_keep.HARNESS)
    kind, text = backlog_run.step(root, host(session=lambda _release, _root: node.session(runner)))
    assert kind == "launched", (text, said(capsys))
    [name] = agent_names(node, runner)
    rec = agent_job_record.load(name)
    assert (rec.lead, rec.spec, rec.memory, rec.branch) == (runner.name, "junk-job", True, f"agent/{name}")
    assert "junk.txt is listed by no other file" in rec.message() and rec.message().startswith(f"You are {name}.")
    assert "Do not commit or switch branches" in rec.message() and "committed for you" in rec.message()
    asked = answering(node, runner, name, lambda: job_cli.main(["backlog", "answer", "junk-job", "--why", "the root one", "--project", str(root)]))
    status = agent_job_run.run(name)
    asked.join(30)
    asked.done.set()
    row = agent_job_record.result(name)
    assert status == 0, (row, agent_job_record.log_file(name).read_text())
    answer = row["text"]
    assert CANNED in answer and f"{runner.name} answered:" in answer and "the root one" in answer, "a lead's answer, sent by the runner's session"
    for tool in ("lead_ask", "lead_note", "lead_recall", "lead_remember"):
        assert tool in answer.split("offered=")[1].split(" | ")[0]
    assert agent_job_memory.held(name)["recalls"] == 1, "the lead server answered its recall (the key is the test process's, not the server's)"
    assert "saved only if your lead's review accepts" in answer.split("proposed=")[1].split(" | ")[0]
    assert "the root module is at the top" not in remembered(root), "nothing is saved before the lead accepts"
    told = [(e.fields.get("type"), e.fields.get("subject", "")) for e in node.session(runner).read(inbox=True, limit=100).entries
            if e.sender == name]
    assert ("question", "question") in told and ("handoff", "agent done (review waiting)") in told, told
    said(capsys)
    accepting = ["grade", name, "correct", "--critique", "the file is gone", "--check", "test ! -e junk.txt => exit 0"]
    assert job_cli.main(accepting) == 1, "the grade settles the run, then shows what it would save"
    heard = said(capsys)
    digest = agent_job_memory.proposals(name)[0]
    assert "the root module is at the top" in heard and f"--facts {digest}" in heard, heard
    entry = backlog_ledger.read(root)["jobs"]["junk-job"]
    assert entry["state"] == "review" and entry["commit"] == row["tree"]["commit"], entry
    assert name in backlog_run.needs(root)[0] and agent_job_record.graded(name)["grades"] == [], "nothing is graded before the facts are read"
    assert "the root module is at the top" not in remembered(root)
    assert job_cli.main([*accepting, "--facts", digest]) == 0
    heard = said(capsys)
    assert "job junk-job accepted" in heard and "1 of 1 proposed fact(s) saved" in heard, heard
    assert "the root module is at the top" in remembered(root)
    assert backlog_ledger.read(root)["jobs"]["junk-job"]["state"] == "accepted"
    assert agent_job_memory.held(name)["saved"] and (root / "junk.txt").exists(), "the work waits on its branch for the lead's pull request"
    assert not backlog.problems(root)


@pytest.fixture
def worked(tmp_path):
    """A job of a git project and the commit that does its work."""
    root = spec_project(tmp_path / "project")
    spec(root, "junk-job")
    committed(root)
    done = work(root, "HEAD", {"junk.txt": None})
    [found] = backlog.load(root)[0]
    return root, found, done, tmp_path / "recheck.log"


def test_the_runner_runs_the_check_itself_on_the_committed_tree(worked):
    root, found, done, log = worked
    assert backlog_check.rerun(root, found, done, "run-1", log) == ""
    assert "does not pass on the committed tree" in backlog_check.rerun(root, found, "HEAD", "run-1", log)
    assert (root / "junk.txt").exists() and "poolhouse-backlog-check" not in subprocess.run(["git", "-C", str(root), "worktree", "list"], capture_output=True, text=True, check=True).stdout


@pytest.mark.skipif(sys.platform == "win32", reason="the check is a POSIX shell line")
def test_the_jobs_check_runs_as_this_account_and_ends_only_the_processes_it_started(worked, tmp_path, monkeypatch):
    root, found, done, log = worked
    monkeypatch.setenv("NOT_A_REAL_TOKEN", "not a secret")
    outside, left = tmp_path / "written-outside", tmp_path / "left.pid"
    check = (f"echo \"$HOME ${{NOT_A_REAL_TOKEN-unset}}\" > '{outside}' && {{ sleep 120 > /dev/null 2>&1 & echo $! > '{left}'; }}")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])   # a process the check did not start
    try:
        assert backlog_check.rerun(root, dataclasses.replace(found, check=check), done, "run-1", log) == "", log.read_text(encoding="utf-8")
        assert outside.read_text() == f"{os.environ['HOME']} unset\n", "no box: the account's home, and no key of the runner's"
        deadline = time.monotonic() + 30
        while psutil.pid_exists(int(left.read_text())) and psutil.Process(int(left.read_text())).status() != psutil.STATUS_ZOMBIE:
            assert time.monotonic() < deadline, "what the check left running is ended with it"
            time.sleep(0.05)
        assert other.poll() is None, "a process the check did not start is never signalled"
    finally:
        other.kill()
        other.wait()


def test_a_check_that_looks_at_its_own_output_runs_and_is_kept_in_the_log(worked):
    root, found, done, log = worked
    looking = dataclasses.replace(found, check="python3 -c 'import os; os.fstat(1); os.fstat(2); print(\"CHECK SAID\")' && test ! -e junk.txt")
    assert backlog_check.rerun(root, looking, done, "run-1", log) == ""
    assert "CHECK SAID" in log.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="the check is a POSIX shell line")
def test_a_check_is_ended_for_silence_and_never_for_its_length(worked, monkeypatch):
    """A check waits on a test run as an agent's shell does: no length of time ends one that works, a silent one is ended."""
    root, found, done, log = worked
    busy = "python3 -c 'import time; t = time.process_time()\nwhile time.process_time() - t < 4: pass' && test ! -e junk.txt"
    monkeypatch.setattr(backlog_check, "SHELL_DEFAULT_S", 2.0)

    def rerun(check):
        return backlog_check.rerun(root, dataclasses.replace(found, check=check), done, "run-1", log)

    assert rerun(busy) == ""
    told = rerun("sleep 60")
    assert "its check was silent for 2s" in told, told


def test_this_repositorys_scripts_test_in_a_box_hands_its_whole_command_to_the_launcher():
    """`POOLHOUSE_TESTS` is the client's command a coding box has; `poolhouse test` runs it with its own words and nothing of its own first."""
    root = Path(__file__).resolve().parent.parent
    env = {"PATH": "/usr/bin:/bin", "POOLHOUSE_TESTS": json.dumps(["/bin/echo", "CLIENT"])}
    ran = subprocess.run(testentry.command("all", "tests/test_x.py::test_y", "--no-reuse"), cwd=root, env=testentry.environment(root, env),
                         capture_output=True, text=True, timeout=60, check=False)
    assert (ran.returncode, ran.stdout.strip()) == (0, "CLIENT poolhouse test all tests/test_x.py::test_y --no-reuse"), ran.stderr


@pytest.mark.parametrize("words", [["release", "--why", "go"], ["hold", "--why", "stop"], ["retry", "junk-job"], ["run", "--once"], ["wait"]])
def test_an_agent_job_and_what_it_starts_can_neither_release_hold_retry_run_nor_wait_on_the_jobs(tmp_path, monkeypatch, capsys, words):
    root = spec_project(tmp_path / "project")
    spec(root, "junk-job")
    monkeypatch.setattr(isolation.ancestry, "unattended", lambda: True)
    assert job_cli.main(["backlog", *words, "--project", str(root)]) == 2
    assert backlog_ledger.read(root)["release"] == {} and backlog_ledger.read(root)["hold"] == "", said(capsys)
