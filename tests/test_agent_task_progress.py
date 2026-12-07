"""A delegate's work is cut off on evidence that it goes nowhere, never on a number of its own, and its shell takes what a model writes."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest
from test_opencode_harness import heard_by, node_runs

from poolhouse import (
    agent_task_passes,
    agent_task_resume,
    agent_task_review,
    agent_task_store as store,
    harness,
    opencode,
    runtime,
)
from poolhouse.activity import source_snapshot
from poolhouse.agent_task_resume import REPEATS, Circles
from poolhouse.isolation.environment import SHELL


def test_a_verdict_keeps_every_finding_and_every_character_of_it():
    long = "e" * 3000
    findings = [{"what": f"finding {number}", "evidence": long} for number in range(30)]
    said = f'{{"review": "t", "verdict": "reject", "findings": {findings!r}, "checks": []}}'.replace("'", '"')
    verdict, why = agent_task_review.verdict_of(said, "t")
    assert not why and len(verdict["findings"]) == 30 and verdict["findings"][-1]["evidence"] == long


def test_a_model_that_cannot_be_taken_is_waited_for_however_long_it_takes(monkeypatch):
    clock, tries = [0.0], []

    def again():
        tries.append(1)
        if len(tries) < 5:
            raise ValueError("PLUMBING: the model cannot be taken")

    def sleep(_seconds):
        clock[0] += 10_000.0

    monkeypatch.setattr(agent_task_resume.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agent_task_resume.time, "sleep", sleep)
    monkeypatch.setattr(agent_task_resume, "answers", lambda _url: len(tries) >= 5)
    said: list[str] = []
    assert agent_task_resume.waited(SimpleNamespace(url="http://127.0.0.1:1", again=again), said.append) == ""
    assert len(tries) == 5 and len(said) == 1, "the same reason is said once"


def test_the_same_findings_on_a_reworded_answer_end_the_rounds_for_want_of_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    rec = store.AgentTask("canned-delegate", "lead", "board", "task", str(tmp_path), "m", review_rounds=None)
    store.save(rec)
    ran: list[str] = []

    class Bench:
        """PLUMBING: canned passes in place of a model, to count the rounds the loop starts."""

        window = 8192

        def change(self):
            return ""

        def stamp(self):
            return ""

        def edits(self):
            return None

        def run_pass(self, ask):
            ran.append(ask.phase)
            assert len(ran) < 12, "the loop does not end"
            text = f"PLUMBING answer {len(ran)}"
            if ask.phase == "review":
                text = (f'{{"review": "{ask.token}", "verdict": "reject", '
                        '"findings": [{"what": "PLUMBING same finding", "evidence": "x"}], "checks": []}')
            return agent_task_review.Ran(harness.Answer(text, harness.Usage()), 1)

    _answer, outcome = agent_task_review.looped(rec, Bench(), agent_task_passes.work_pass(rec), harness.Answer("PLUMBING first", harness.Usage()))
    assert ran == ["review", "fix", "review"] and not outcome.accepted and "no progress" in outcome.why, (ran, outcome)


@pytest.mark.skipif(sys.platform == "win32", reason="a delegate's bounded shell is a POSIX one")
def test_a_delegates_shell_runs_a_separator_and_an_unmatched_pattern(tmp_path):
    command = "echo === && echo --include=*.none"
    argv = runtime.module_argv("poolhouse.agent_task_shell", tmp_path, "30", SHELL, command)
    done = subprocess.run(argv, cwd=tmp_path, capture_output=True, text=True, timeout=60,
                          check=False)
    assert done.returncode == 0 and done.stdout.split() == ["===", "--include=*.none"], (done.stdout, done.stderr)


def _shell_ran(tmp_path, seconds, command, wall=60):
    """``command`` under the delegate's shell program with ``seconds`` of silence allowed: its completed process and the seconds it took."""
    import time
    argv = runtime.module_argv("poolhouse.agent_task_shell", tmp_path, str(seconds), "/bin/sh", command)
    began = time.monotonic()
    done = subprocess.run(argv, cwd=tmp_path, capture_output=True, text=True, timeout=wall, check=False)
    return done, time.monotonic() - began


@pytest.mark.skipif(sys.platform == "win32", reason="a delegate's bounded shell is a POSIX one")
def test_a_delegates_shell_command_that_goes_on_printing_is_not_ended_for_its_length(tmp_path):
    done, took = _shell_ran(tmp_path, 2, "for i in 1 2 3 4 5 6 7; do echo line $i; sleep 0.5; done; echo end >&2")
    assert done.returncode == 0 and took > 3.0, (done, took)
    assert done.stdout.split() == [word for i in range(1, 8) for word in ("line", str(i))] and done.stderr == "end\n"


@pytest.mark.skipif(sys.platform == "win32", reason="a delegate's bounded shell is a POSIX one")
def test_a_delegates_shell_command_that_prints_nothing_but_works_is_not_ended(tmp_path):
    spin = f"{sys.executable} -c 'import time; t = time.process_time()\nwhile time.process_time() - t < 4: pass\nprint(\"worked\")'"
    done, took = _shell_ran(tmp_path, 2, spin + " | cat")
    assert (done.returncode, done.stdout) == (0, "worked\n") and took > 3.5, (done, took)


@pytest.mark.skipif(sys.platform == "win32", reason="a delegate's bounded shell is a POSIX one")
def test_a_delegates_shell_command_that_goes_silent_is_ended_and_says_how_long_it_ran_and_what_it_did(tmp_path):
    done, took = _shell_ran(tmp_path, 2, "echo started; sleep 1; echo more; sleep 60")
    assert done.returncode == 124 and took < 15, (done, took)
    assert done.stdout.startswith("started\nmore\n")
    told = done.stdout.split("more\n", 1)[1]
    assert "ended after 3s" in told and "for the last 2s it printed no output and used no processor time" in told, told
    assert "its limit of 2s of silence (it printed output until 1s into the run)" in told, told
    done, _took = _shell_ran(tmp_path, 1, "sleep 60")
    assert "(it printed nothing)" in done.stdout


def _stand_in(tmp_path, monkeypatch, body):
    """``body`` in the place of the git program `git_output` runs."""
    program = tmp_path / "git"
    program.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body))
    program.chmod(0o755)
    monkeypatch.setattr(source_snapshot, "actual_git", lambda: program)


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for git is a script with a first line naming its interpreter")
def test_a_git_that_writes_nothing_while_it_works_is_waited_for(tmp_path, monkeypatch):
    _stand_in(tmp_path, monkeypatch, """
        import time
        began = time.process_time()
        while time.process_time() - began < 3.0:
            pass
        print("listed")
    """)
    assert source_snapshot.git_output(["ls-files"], cwd=tmp_path, seconds=1.0) == b"listed\n"


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for git is a script with a first line naming its interpreter")
def test_a_git_that_neither_writes_nor_works_is_ended(tmp_path, monkeypatch):
    _stand_in(tmp_path, monkeypatch, """
        import time
        time.sleep(60)
    """)
    with pytest.raises(TimeoutError, match="no output and no processor time"):
        source_snapshot.git_output(["ls-files"], cwd=tmp_path, seconds=1.0)


def test_a_pass_is_told_when_a_call_brings_back_what_it_already_brought_back(tmp_path):
    said, _record = heard_by(tmp_path, {})
    (tmp_path / "again.mjs").write_text(opencode.plugin({"hook": said, "root": str(tmp_path)}))
    seen = node_runs(tmp_path, """
const {hooks} = await load("./again.mjs"), before = hooks["tool.execute.before"], after = hooks["tool.execute.after"];
let n = 0;
const ran = (command, output) => {
  const id = "c" + (++n), event = {id, tool: "shell", input: {command}, status: "completed", result: {content: output}};
  before(event); after(event);
  return JSON.stringify(event.result.content);
};
console.log(JSON.stringify([
  ran("grep -A 55 x f.py | head -58", "the lines"), ran("grep -A 55 x f.py | head -58; echo END", "the lines\\nEND"),
  ran("cd /tmp/copy && grep -A 60 x f.py | head -64; echo ----", "the lines\\n----"), ran("grep -A 55 x f.py | head -58", "other lines"),
  ran("grep y f.py", "the lines")]));
""")
    told = ["came back" in each for each in seen]
    assert told == [False, True, True, False, False], seen
    assert "3 times" in json.loads(seen[2])[-1]["text"], seen


def test_looking_at_a_test_job_that_has_not_ended_is_never_called_nothing_new(tmp_path):
    said, _record = heard_by(tmp_path, {})
    (tmp_path / "polls.mjs").write_text(opencode.plugin({"hook": said, "root": str(tmp_path)}))
    seen = node_runs(tmp_path, """
const {hooks} = await load("./polls.mjs"), before = hooks["tool.execute.before"], after = hooks["tool.execute.after"];
let n = 0;
const ran = (command, content) => {
  const id = "c" + (++n), event = {id, tool: "shell", input: {command}, status: "completed", result: {content}};
  before(event); after(event);
  return JSON.stringify(event.result.content).includes("came back");
};
const job = "20261128-141024-d92b", running = job + "  running    all tests/test_a.py  owner -", queued = job + "  queued     all tests/test_a.py";
const ended = job + "  done  all tests/test_a.py  exit 1";
console.log(JSON.stringify([
  ran("scripts/test wait " + job + " --timeout 500", running), ran("scripts/test wait " + job + " --timeout 500", running),
  ran("scripts/test status " + job, queued), ran("scripts/test status " + job, queued),
  ran("sleep 60; scripts/test status", queued), ran("sleep 60; scripts/test status", queued),
  ran("cd /tmp/copy && scripts/test wait " + job, [{type: "text", text: "log\\n" + running}]),
  ran("cd /tmp/copy && scripts/test wait " + job, [{type: "text", text: "log\\n" + running}]),
  ran("scripts/test status " + job, ended), ran("scripts/test status " + job, ended),
  ran("grep running jobs.txt", running), ran("grep running jobs.txt", running)]));
""")
    assert seen == [False] * 9 + [True, False, True], seen


@pytest.mark.skipif(sys.platform == "win32", reason="the test uses a POSIX shell command")
def test_the_shell_of_a_run_stops_its_background_child_and_preserves_an_unrelated_process(tmp_path):
    import time

    import psutil

    marker = tmp_path / "child"
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        command = f"sleep 120 & echo $! > {marker}; exit 0"
        argv = runtime.module_argv("poolhouse.agent_task_shell", tmp_path, "30", "/bin/sh", command)
        done = subprocess.run(argv, cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False)
        assert done.returncode == 0, done.stderr
        child = int(marker.read_text())
        deadline = time.monotonic() + 5
        while True:
            try:
                if psutil.Process(child).status() == psutil.STATUS_ZOMBIE:
                    break
            except psutil.NoSuchProcess:
                break
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert bystander.poll() is None
    finally:
        bystander.terminate()
        bystander.wait()


def through_the_plugin(tmp_path, calls):
    """What the plugin of a run (`opencode.plugin`) makes of each ``(tool, input, output)`` in one session, as OpenCode's event for it holds it:
    the text of the result and of what the plugin added to it, joined. PLUMBING ONLY: the calls and their results are written here, no model made
    them; the plugin that judges them is the real one, run by node."""
    (tmp_path / "circling.mjs").write_text(opencode.plugin({"hook": ["/bin/sh", "-c", "cat > /dev/null; echo '{}'", "sh"], "root": str(tmp_path)}))
    seen = node_runs(tmp_path, f"""
const {{hooks}} = await load("./circling.mjs"), before = hooks["tool.execute.before"], after = hooks["tool.execute.after"];
let n = 0;
console.log(JSON.stringify({json.dumps(calls)}.map(([tool, input, output]) => {{
  const event = {{id: "c" + (++n), tool, input, status: "completed", result: {{content: output}}}};
  before(event); after(event);
  const held = event.result.content;
  return Array.isArray(held) ? held.map((part) => part.text).join("\\n") : held;
}})));
""")
    return [{"tool": tool, "state": {"status": "completed", "input": input, "output": told}} for (tool, input, _), told in zip(calls, seen, strict=True)]


def first_cut(parts):
    """The number of the call at which a run that made ``parts`` is ended for going in circles, or 0 if it never is."""
    circles = Circles()
    for number, each in enumerate(parts, 1):
        circles.take(each)
        if circles.why:
            return number
    return 0


def test_a_run_that_repeats_one_call_is_ended_within_the_allowed_window_though_the_plugin_counts_each_repeat(tmp_path):
    parts = through_the_plugin(tmp_path, [["glob", {"pattern": "src/a.py"}, "/work/src/a.py"]] * 200)
    assert "that makes 2 times" in parts[1]["state"]["output"] and "that makes 200 times" in parts[-1]["state"]["output"], "the note counts"
    assert 0 < first_cut(parts) <= REPEATS + 1, first_cut(parts)


def test_a_run_that_cycles_through_a_few_calls_it_has_all_seen_is_ended_after_its_first_lap_of_repeats(tmp_path):
    calls = [["glob", {"pattern": f"src/{each}.py"}, f"/work/src/{each}.py"] for each in "abcde"] * 100
    assert 0 < first_cut(through_the_plugin(tmp_path, calls)) <= 5 + 5 * REPEATS


def test_a_call_repeated_while_a_file_changes_or_a_test_result_differs_is_never_ended(tmp_path):
    calls = []
    for number in range(100):
        calls.append(["read", {"path": "src/a.py"}, "the same lines"])
        calls.append(["edit", {"path": "src/a.py", "oldString": f"v{number}", "newString": f"v{number + 1}"}, "Edited src/a.py (1 replacement)"])
        calls.append(["shell", {"command": "scripts/test all tests/test_a.py"}, f"== {number} failed in 0.1s =="])
    parts = through_the_plugin(tmp_path, calls)
    assert sum("came back" in each["state"]["output"] for each in parts) >= 99, "the plugin did say the reads came back"
    assert first_cut(parts) == 0


def test_a_long_run_of_varied_calls_is_never_ended_however_many_it_makes(tmp_path):
    calls = [["grep", {"pattern": f"word{number}"}, f"match {number}"] for number in range(300)]
    calls += [["grep", {"pattern": f"word{number}"}, f"match {number}"] for number in range(0, 300, 7)]   # some read again, once
    assert first_cut(through_the_plugin(tmp_path, calls)) == 0
