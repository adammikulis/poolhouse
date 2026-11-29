"""A session card end to end: the lead releases the runner, the runner starts a real delegate under its own session in the real confinement, the
delegate recalls and proposes a fact, asks and runs the check, a lead answers through the runner (`cards answer`), the runner runs the check again on
the commit in a confinement of its own, the lead reads the fact and grades, and only then is the fact saved. The model side is the kit's marked canned server and the harness a marked program
(`test_delegate_confined.HARNESS`, NOT A MODEL and NOT OPENCODE)."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import pytest
from cards_kit import card, project as card_project, work
from delegate_kit import agent_names, said
from test_delegate_confined import CANNED, answering, editing  # noqa: F401 - the fixture

from poolhouse import (
    cards,
    cards_check,
    cards_keep,
    cards_ledger,
    cards_run,
    delegate,
    delegate_memory,
    delegate_run,
    delegate_store as store,
    harnessing,
    isolation,
)
from poolhouse.memory.project import detect
from poolhouse.memory.store import Setup, Store
from tests import memory_keys
from tests.isolation_world import git

pytest_plugins = ["node_kit", "delegate_kit", "tests.confined_kit"]
ring = memory_keys.ring
MODEL = f"{harnessing.PREFERRED_MODEL}.gguf"


def host(**more) -> cards_run.Host:
    """The runner on a computer whose card model is served and unused; its delegates start with one pass and no self-check."""
    def start(words: list[str]) -> int:
        return delegate.main([*words, *(("--no-review", "--resumes", "0") if words[0] == "start" else ())])

    return cards_run.Host(start, status=lambda: {"claims": {}, "servers": []}, land=lambda _root: [], tell=lambda _root, _news: [],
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


def test_a_card_is_run_asked_about_reported_graded_and_only_then_remembered(editing, capsys):  # noqa: F811
    node, lead, checkout = editing
    root = card_project(checkout)
    card(root, "junk-card", task="mode:card Delete junk.txt.", closes=True)
    git(root, "add", "HANDOFF.md", "AGENTS.md", "docs", "junk.txt", "left.txt")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "cards")
    remembered(root, "junk.txt is listed by no other file")
    assert delegate.main(["cards", "release", "--why", "the speed changes are in", "--project", str(root)]) == 0, said(capsys)
    assert cards_ledger.read(root)["release"]["lead"] == lead.name
    runner = node.member("the-card-runner", model="", harness=cards_keep.HARNESS)
    kind, text = cards_run.step(root, host(session=lambda _release, _root: node.session(runner)))
    assert kind == "launched", (text, said(capsys))
    [name] = agent_names(node, runner)
    rec = store.load(name)
    assert (rec.lead, rec.card, rec.memory, rec.branch) == (runner.name, "junk-card", True, f"delegate/{name}")
    assert "junk.txt is listed by no other file" in rec.message() and rec.message().startswith(f"You are {name}.")
    assert "git commands that write are refused in your sandbox" in rec.message() and "the launcher commits the files" in rec.message()
    asked = answering(node, runner, name, lambda: delegate.main(["cards", "answer", "junk-card", "--why", "the root one", "--project", str(root)]))
    status = delegate_run.run(name)
    asked.join(30)
    asked.done.set()
    row = store.result(name)
    assert status == 0, row
    answer = row["text"]
    assert CANNED in answer and f"{runner.name} answered:" in answer and "the root one" in answer, "a lead's answer, sent by the runner's session"
    for tool in ("lead_ask", "lead_note", "lead_recall", "lead_remember"):
        assert tool in answer.split("offered=")[1].split(" | ")[0]
    assert "junk.txt is listed by no other file" in answer.split("recalled=")[1].split(" | proposed=")[0]
    assert "saved only if your lead's review accepts" in answer.split("proposed=")[1].split(" | ")[0]
    assert "the root module is at the top" not in remembered(root), "nothing is saved before the lead accepts"
    told = [(e.fields.get("type"), e.fields.get("subject", "")) for e in node.session(runner).read(inbox=True, limit=100).entries
            if e.sender == name]
    assert ("question", "question") in told and ("handoff", "delegate done (review waiting)") in told, told
    said(capsys)
    accepting = ["grade", name, "correct", "--critique", "the file is gone", "--check", "test ! -e junk.txt => exit 0"]
    assert delegate.main(accepting) == 1, "the grade settles the run, then shows what it would save"
    heard = said(capsys)
    digest = delegate_memory.proposals(name)[0]
    assert "the root module is at the top" in heard and f"--facts {digest}" in heard, heard
    entry = cards_ledger.read(root)["cards"]["junk-card"]
    assert entry["state"] == "review" and entry["commit"] == row["tree"]["commit"], entry
    assert name in cards_run.needs(root)[0] and store.graded(name)["grades"] == [], "nothing is graded before the facts are read"
    assert "the root module is at the top" not in remembered(root)
    assert delegate.main([*accepting, "--facts", digest]) == 0
    heard = said(capsys)
    assert "card junk-card accepted" in heard and "1 of 1 proposed fact(s) saved" in heard, heard
    assert "the root module is at the top" in remembered(root)
    assert cards_ledger.read(root)["cards"]["junk-card"]["state"] == "accepted"
    assert delegate_memory.held(name)["saved"] and (root / "junk.txt").exists(), "the work waits on its branch for the lead's pull request"
    assert not cards.problems(root)


def test_the_runner_runs_the_check_itself_on_the_committed_tree_in_a_confinement_of_its_own(editing, tmp_path):  # noqa: F811
    _node, _lead, checkout = editing
    root = card_project(checkout)
    card(root, "junk-card")
    git(root, "add", "HANDOFF.md", "AGENTS.md", "docs", "junk.txt", "left.txt")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "cards")
    done = work(root, "HEAD", {"junk.txt": None})
    [found] = cards.load(root)[0]
    log = tmp_path / "recheck.log"
    assert cards_check.rerun(root, found, done, "run-1", log) == ""
    assert "does not pass on the committed tree" in cards_check.rerun(root, found, "HEAD", "run-1", log)
    reaching = dataclasses.replace(found, check=f"touch '{root}/escaped'; test ! -e junk.txt")
    assert cards_check.rerun(root, reaching, done, "run-1", log) == ""
    assert not (root / "escaped").exists() and (root / "junk.txt").exists() and "poolhouse-card-check" not in str(
        cards_check.delegate_candidate.git(root, "worktree", "list"))


def test_a_check_that_looks_at_its_own_output_runs_as_in_a_delegates_shell_and_is_kept_in_the_log(editing, tmp_path):  # noqa: F811
    """`scripts/test` asks what its output is; the box refuses that of a file outside it, so the rerun reads the check through a pipe."""
    _node, _lead, checkout = editing
    root = card_project(checkout)
    card(root, "junk-card", check="test ! -e junk.txt")
    git(root, "add", "HANDOFF.md", "AGENTS.md", "docs", "junk.txt", "left.txt")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "cards")
    done = work(root, "HEAD", {"junk.txt": None})
    [found] = cards.load(root)[0]
    log = tmp_path / "recheck.log"
    looking = dataclasses.replace(found, check="python3 -c 'import os; os.fstat(1); os.fstat(2); print(\"CHECK SAID\")' && test ! -e junk.txt")
    assert cards_check.rerun(root, looking, done, "run-1", log) == ""
    assert "CHECK SAID" in log.read_text(encoding="utf-8")


RUNNER = """#!/usr/bin/env python3
# PLUMBING: a project's test runner, which in a box hands its command to the launcher as this repository's scripts/test does
import json, os, socket, subprocess, sys
if os.environ.get("POOLHOUSE_TESTS"):
    client = json.loads(os.environ["POOLHOUSE_TESTS"])
    os.execv(client[0], [*client, "scripts/test", *sys.argv[1:]])
nested = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"]).returncode
server = socket.socket()
server.bind(("127.0.0.1", 0))
server.listen()
print("NESTED", nested, "BOUND", server.getsockname()[1] > 0, "ARGS", sys.argv[1:], "IN", os.getcwd(), "SECRET", "NOT_A_REAL_TOKEN" in os.environ)
print("1 passed in 0.01s")
sys.exit(nested)
"""


def test_this_repositorys_scripts_test_in_a_box_hands_its_whole_command_to_the_launcher():
    """`POOLHOUSE_TESTS` is the client's command the box has; `scripts/test` runs it with its own words and nothing of its own first."""
    script = Path(__file__).resolve().parent.parent / "scripts" / "test"
    env = {"PATH": "/usr/bin:/bin", "POOLHOUSE_TESTS": json.dumps(["/bin/echo", "CLIENT"])}
    ran = subprocess.run([sys.executable, str(script), "all", "tests/test_x.py::test_y", "--no-reuse"], env=env, capture_output=True, text=True,
                         timeout=60, check=False)
    assert (ran.returncode, ran.stdout.strip()) == (0, "CLIENT scripts/test all tests/test_x.py::test_y --no-reuse"), ran.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="the box that refuses a nested sandbox and every bind is macOS's")
def test_a_check_that_nests_a_sandbox_and_binds_a_port_is_run_by_the_launcher_outside_the_box_with_its_real_output(editing, tmp_path, monkeypatch):  # noqa: F811
    """A box cannot nest a sandbox or bind a loopback port, so a delegate's `scripts/test` is run by the launcher outside it, on a copy of the
    tree, and the check passes with that run's own output; the launcher's secrets are not in the run's environment."""
    _node, _lead, checkout = editing
    root = card_project(checkout)
    card(root, "junk-card", check="scripts/test all tests/test_x.py && test ! -e junk.txt")
    (root / "scripts").mkdir()
    (root / "scripts" / "test").write_text(RUNNER, encoding="utf-8")
    (root / "scripts" / "test").chmod(0o755)
    (root / "tests").mkdir(exist_ok=True)
    (root / "tests" / "seatbelt-modules.txt").write_text("test_x.py\n", encoding="utf-8")   # the module nests a sandbox, as the project declares
    git(root, "add", "HANDOFF.md", "AGENTS.md", "docs", "junk.txt", "left.txt", "scripts/test", "tests/seatbelt-modules.txt")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "cards")
    done = work(root, "HEAD", {"junk.txt": None})
    [found] = cards.load(root)[0]
    log = tmp_path / "recheck.log"
    monkeypatch.setenv("NOT_A_REAL_TOKEN", "not a secret")
    assert cards_check.rerun(root, found, done, "run-1", log) == "", log.read_text(encoding="utf-8")
    said = log.read_text(encoding="utf-8")
    assert "NESTED 0 BOUND True ARGS ['all', 'tests/test_x.py']" in said and "SECRET False" in said, said
    ran_in = said.split(" IN ")[1].split(" SECRET")[0]
    assert "poolhouse-tests-" in ran_in and not Path(ran_in).exists(), "a copy of the tree, removed when the box closed"


@pytest.mark.parametrize("words", [["release", "--why", "go"], ["hold", "--why", "stop"], ["retry", "junk-card"], ["run", "--once"], ["wait"]])
def test_a_delegate_and_what_it_starts_can_neither_release_hold_retry_run_nor_wait_on_the_cards(tmp_path, monkeypatch, capsys, words):
    root = card_project(tmp_path / "project")
    card(root, "junk-card")
    monkeypatch.setattr(isolation.ancestry, "unattended", lambda: True)
    assert delegate.main(["cards", *words, "--project", str(root)]) == 2
    assert cards_ledger.read(root)["release"] == {} and cards_ledger.read(root)["hold"] == "", said(capsys)
