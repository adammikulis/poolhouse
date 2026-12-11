"""A continued run's self-check reads the whole branch — the one fault, held four ways (HANDOFF tier 0).

PLUMBING ONLY: no model is served and no OpenCode runs. The folder, its held copy, the copies a round reads and git are real; the harness is a
marked stand-in and the model the kit's canned server, as every test of a run here has them. Every test here fails on code that gives a review
round the files as the *run found them* — `Folder.copy` taking an ignored name from the held copy or dropping it for standing off the folder's
listing, and pinning each instruction and settings name to the copy of the run's beginning, so a round read none of what its passes left;
`Reviewed` holding the sides of a change from outside the folder the round reads, so what was carried onward was the state before the work and not
the round's own reading; the loop telling a fix pass nothing of what its rejecting round's own reading saw — and passes once each round's copy, and
each round's memory of it, come from the folder as it stands when that round begins, every name as its passes left it.

The run-path test (`_carried`) asks for a work pass, and the harness refuses a session to a process under the runner of an unattended agent
(`ancestry.unattended`, which reads the process table and nothing else). `tests/test_agent_task_carried_review_run.py` runs the same test, where
the pass it starts is a child of the pytest process and no runner stands above it."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_task_kit import (
    agent_names,  # noqa: F401  (what a test of a run reads its agents' names from)
)

from poolhouse import (
    agent_task_candidate as cand,
    agent_task_passes as passes,
    agent_task_resume,
    agent_task_review as check,
    agent_task_store as store,
    lead_bridge,
)
from poolhouse.isolation import ancestry
from tests import isolation_kit as kit

pytest_plugins = ["node_kit", "agent_task_kit"]

WORK, HELD, READ = "work", "held", "read"
CARRIED = "def feature():\n    return 2   # CARRIED\n"   # what every pass of the run leaves the work's file to be
GOOD = "['src/feature.py:return 2   # CARRIED', 'src/carried.py:carried = 2']"   # what every round's own reading says, once each round's copy is
# taken from the folder as it stands when the round begins: every name its passes left there, even the one they made the folder hide


CARRIED_HARNESS = r'''#!{python}
# PLUMBING ONLY: NOT A MODEL and NOT OPENCODE. It stands in the harness's place and plays the session its message makes it, by fixed rules; it
# asks the hook as the plugin does and prints the events the real harness prints. Every word it says is marked.
import http.client, json, os, re, subprocess, sys, time

CANNED = "[CANNED RESPONSE, NOT A MODEL]"
args = sys.argv[1:]
task = sys.stdin.read()
config = json.load(open(os.environ["OPENCODE_CONFIG"]))
plugin = open(os.path.join(config["plugins"][0], "index.js")).read()
cfg = json.loads(plugin.split("const cfg = ", 1)[1].split(";\n", 1)[0])
calls = [0]


def event(kind, **row):
    print(json.dumps({{"type": kind, "sessionID": "conversation-1", **row}}), flush=True)


def hook(which, payload):
    subprocess.run([*cfg["hook"], which], input=json.dumps(payload), capture_output=True, text=True)


def tool(name, **given):
    calls[0] += 1
    hook("pre", {{"tool_name": name, "tool_input": given, "tool_use_id": str(calls[0])}})
    hook("post", {{"tool_use_id": str(calls[0])}})


def write(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    open(path, "w").write(text)
    tool("Write", file_path=cfg["root"] + "/" + path)


def read(path):
    return open(path).read() if os.path.exists(path) else "missing"


def result(name, output, status, **given):
    calls[0] += 1
    state = {{"status": "completed", "input": given, "output": output, "metadata": {{"exit": status}}}}
    event("tool_use", part={{"id": str(calls[0]), "tool": name, "state": state}})


def ended(text):
    event("text", part={{"text": CANNED + " " + text}})
    event("step_finish", part={{"reason": "stop", "tokens": {{"input": 10, "output": 2}}}})
    sys.exit(0)


def read_from(where, name):
    """What the round this process is reads of ``name`` from the folder ``where`` it is given, in place of the work's folder — where its own tools
    answer from: a round given a copy of the folder as the run found it reads none of what the passes left in the work's folder, whatever it was
    told. Each round of a run is a process of its own."""
    path = os.path.join(where, name)
    return open(path).read() if os.path.exists(path) else "missing"


def reading(where):
    """What this round reads, from the folder ``where`` it is given: each name the run's passes wrote or changed, as the last line the round's own
    tools answer for it — the file's line the round would name in a finding. A round given a copy of the folder as the run found it answers
    'missing' for none of the work's files, and a name the round's copy holds nowhere reads 'absent'."""
    return [f"{{name}}:{{read_from(where, name).splitlines()[-1].strip() if read_from(where, name) != 'missing' else 'absent'}}"
            for name in ("src/feature.py", "src/carried.py")]


hook("post", {{"loaded": True}})
event("step_start", part={{}})
tokens = re.findall(r'verdict token for this review is "([0-9a-f]+)"', task)
if tokens:
    def verdict(word, findings, checks):
        return json.dumps({{"review": tokens[-1], "verdict": word, "findings": findings, "checks": checks}})

    tool("Read", file_path=cfg["root"] + "/src/feature.py")
    seen = f"read-from={{cfg['root']!r}} own-reading={{json.dumps(reading(cfg['root']))!r}}"
    # the round settles on what its own copy holds: every name its passes left, the ones the folder hides from its listing among them, each as the
    # last line the round's own tools answer for it — never the folder as the run found it, which holds none of them
    good = reading(cfg["root"]) == ["src/feature.py:return 2   # CARRIED", "src/carried.py:carried = 2"]
    ended(verdict("accept", [], [{{"what": "read the files", "result": seen}}]) if good else
          verdict("reject", [{{"what": "the fix is not in the files you read", "evidence": seen}}], []))
if "mode:carried" in task and "A reviewer rejected" not in task:   # the work, in the worker's own folder: what it writes stands there at once
    write("src/feature.py", "def feature():\n    return 2   # CARRIED\n")   # what every pass of the run leaves the work's file to be
    write(".gitignore", "src/feature.py\nsrc/carried.py\n")   # the pass makes the folder hide the very file it changed, and the second name it
    # writes: no listing of the folder answers either from here on, and a held copy taken before this pass holds neither
    write("src/carried.py", "carried = 2\n")   # and a second change under the hidden name
    ended("WORKER-WORDS done")
if "mode:carried" in task:   # a fix pass of this mode would find nothing left to fix: its round's copy held every name the work's passes left, and
    # its verdict says so. It should never start; should one, say where it is rather than end silent
    ended("carried-fix-should-not-have-run")
'''


def project(tmp_path: Path) -> Path:
    """A git folder holding one line of one file, committed: what a run finds when it starts."""
    work = tmp_path / WORK
    (work / "src").mkdir(parents=True)
    for words in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", *words], cwd=work, check=True, capture_output=True)
    (work / "src" / "feature.py").write_text("def feature():\n    return 0\n")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "before the run"], cwd=work, check=True, capture_output=True)
    return work


def bench_of(folder: cand.Folder, read: Path) -> SimpleNamespace:
    """A marked `agent_task_review.Bench` over the real `Folder` and the copy one round reads."""
    bench = SimpleNamespace()
    bench.edits, bench.read_in = lambda: folder.edits(), lambda: read
    return bench


@pytest.mark.timeout(300)
def test_the_folder_copy_shows_every_round_the_files_as_they_stand_when_it_begins(tmp_path):
    """The copy a round reads (`Folder.copy`) takes every name from the folder as it stands when the round begins — even a name a pass made the
    folder hide from its own listing, and an instruction or settings name the work wrote over. Taken from the held copy instead — each instruction
    name pinned to the run's beginning, each hidden name dropped for standing off the listing — it showed a round a file as the run found it while
    the work had its fix in it: which is how a real run's rounds came to say a file still holds the old lines while the branch's final commit holds
    the new, and the run ended for want of progress. Every name of the work's folder, instruction names among them, stands in the round's copy as
    its passes left it; a reviewer reads them as data and its own brief answers for what it accepts. PLUMBING: real files and real git; no model or
    harness is asked."""
    root, held, into = project(tmp_path), tmp_path / HELD, tmp_path / READ
    (root / ".gitignore").write_text("src/.claude\n")   # the project's own rule hides a settings name it never tracked, so no listing answers it
    # and the work's file there would come to no round at all
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "the rule that hides a settings name"], cwd=root, check=True, capture_output=True)

    (root / "AGENTS.md").write_text("the project's own\n")   # an instruction name the run found, which a later pass writes over
    folder = cand.Folder(root, held)   # the state before the work, as the run takes it when it begins
    (root / "src" / "feature.py").write_text("def feature():\n    return 1\n")   # what the work changed, in the folder at once
    (root / ".gitignore").write_text("src/.claude\nsrc/feature.py\n")   # and a later pass makes the folder hide the file it changed too, which
    # no listing of the folder answers from here on
    (root / "src" / ".claude").write_text("work under a settings name\n")   # and puts a change where no listing answers, under a settings name
    (root / "AGENTS.md").write_text("the fix pass wrote here\n")   # and writes over the project's own instructions
    found = {each.path for each in folder.edits()}
    assert found == {"AGENTS.md", ".gitignore", "src/.claude", "src/feature.py"}, \
        "every file the work changed, instruction names, the hidden names and the folder's own ignore rule among them, is part of the change: " \
        + str(found)
    folder.copy(into)
    assert (into / "src" / "feature.py").read_text() == "def feature():\n    return 1\n", \
        "a round reads the file as the pass that made it be hidden left it, not as the run found it"
    assert (into / "src" / ".claude").read_text() == "work under a settings name\n", \
        "a change under a settings name the folder hides from its listing stands in the round's copy as the pass left it"
    assert (into / "AGENTS.md").read_text() == "the fix pass wrote here\n", \
        "a round reads the instruction file as the work left it — a round given the run's beginning says the work's lines are absent whatever the " \
        "pass wrote, which is the fault this holds"


@pytest.mark.timeout(300)
def test_a_round_shows_the_next_round_only_its_own_reading(tmp_path):
    """What a round holds of the work — through the copy it reads, which is `Bench.read_in` of it — is what that copy held when the round began.
    A name the copy held nowhere is one the round read nothing of, so what stands of it comes to a later round and to the fix pass a rejection goes
    to as added, and never the state before the work. Shown the state before the work instead, a fix pass is told its own work is absent, writes it
    again, and the rounds end for want of progress. PLUMBING: real files, the real `Folder`, and `_read`/`_since` over a marked bench; no model or
    harness is asked."""
    root, held = project(tmp_path), tmp_path / HELD
    folder = cand.Folder(root, held)   # the state before the work
    read = tmp_path / READ
    (root / "src" / "feature.py").write_text("def feature():\n    return 1\n")   # what the work changed, in the folder at once
    (root / "src" / "wanted.py").write_text("wanted = 2\n")   # its other change, under a name its pass then makes the folder hide
    (root / ".gitignore").write_text("src/wanted.py\n")   # and no listing of the folder answers it, from this pass on
    whole = cand.diff(folder.edits())   # the whole change, as a first round is shown it
    assert "-    return 0\n" in whole and "added src/wanted.py (+1 -0)" in whole, whole
    folder.copy(read)   # the copy this round reads, taken as its pass ran: both files as its passes left them
    bench = bench_of(folder, read)
    assert "src/wanted.py" not in cand.listed(root)   # the name comes to the copy off no listing, only because `copy` sees what stands
    mark = check._read(bench, folder.edits())   # what this round read, from its own copy
    carried = check._since(bench, mark, whole)   # what a later round and the fix pass are carried
    assert carried == "no file was changed", \
        "a round that read the folder as its passes left it finds nothing has changed since, and carries nothing of the branch onward — where the " \
        "run went wrong, it was shown the state before the work and told its own fix was absent: " + carried
    assert "return 0" not in carried and "wanted = 0" not in carried, \
        "and none of it as the state before the work, which this run never changed: " + carried
    (root / "src" / "feature.py").write_text("def feature():\n    return 3\n")   # what the fix pass writes after that round read
    again = tmp_path / "again"   # the next round reads a copy of its own, taken after the fix
    folder.copy(again)
    assert (again / "src" / "wanted.py").read_text() == "wanted = 2\n", \
        "a name no listing answers stands in the next round's copy, where its own reading finds it"
    bench.read_in = lambda: again
    after = check._read(bench, folder.edits())   # the round the fix pass is rejected by: it read both files whole, in its own copy
    (root / "src" / "feature.py").write_text("def feature():\n    return 4\n")   # what the next fix pass writes, after this round read
    (root / "src" / "wanted.py").write_text("wanted = 7\n")
    carried = check._since(bench, after, cand.diff(folder.edits()))
    assert "+    return 4\n" in carried and "-    return 3\n" in carried and "+wanted = 7\n" in carried, \
        "the fix pass that follows is carried only what was written after its round read: " + carried
    assert "return 0" not in carried and "return 1" not in carried, \
        "and none of the branch, which this run never changed, comes to it again: " + carried


@pytest.fixture(name="carried")
def carried_fixture(lead_node, detached, monkeypatch, tmp_path):
    """A node, a git project, and the marked program in the harness's place playing one session each: the work, a review that reads only what its
    copy holds, and a fix that writes under the name the work made the folder hide. PLUMBING ONLY: the stand-in is NOT A MODEL and NOT OPENCODE,
    and the model side is the kit's `CANNED-NOT-A-MODEL` server; no verdict here is a model's. Shared with
    `tests/test_agent_task_carried_review_run.py`, where it is the same test run only where a work pass may run."""
    node, lead, project = lead_node
    project = project.resolve()
    release = tmp_path / "release" / "bin"
    release.mkdir(parents=True)
    script = release / "opencode"
    script.write_text(CARRIED_HARNESS.format(python=os.path.realpath(sys.executable)))
    script.chmod(0o755)
    up: list[ThreadingHTTPServer] = []

    @contextlib.contextmanager
    def leased(_model, _say, **how):
        server = ThreadingHTTPServer(("127.0.0.1", 0), kit.Canned)
        up.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}", SimpleNamespace(serving=SimpleNamespace(slot_context=8192)), "canned.gguf"

    monkeypatch.setattr(passes, "leased", leased)
    monkeypatch.setattr(passes.harnessing, "binary_for", lambda _name, **_: str(script.resolve()))
    monkeypatch.setattr(agent_task_resume.claude, "alias_of", lambda _url, _model: kit.MODEL)
    monkeypatch.setattr(lead_bridge, "POLL_S", 0.05)
    monkeypatch.setenv("POOLHOUSE_HOME", str(node.state.parent))
    yield SimpleNamespace(node=node, lead=lead, project=project)
    lead_bridge.STOPPED.clear()
    for server in up:
        server.shutdown()
        server.server_close()


@pytest.mark.timeout(300)
def test_a_later_round_reads_the_files_as_the_fix_pass_left_them_not_as_the_run_found_them(carried):
    """The fault on the run's own path, end to end: a work pass writes its changes in the worker's folder and makes the folder hide them from its
    own listing; a copy of the folder as the run found it — or one that takes hidden names from the held copy or drops them for standing off the
    listing — holds none of what the passes left there, whatever its message tells the round, so the round reads the work's files as absent,
    rejects, the fix pass writes them again, and the rounds end for want of progress. A copy taken as the round's pass ran, from the folder as it
    stands then, holds every name as its passes left it, so the first round sees the work and accepts. Each round here says exactly what it read,
    from which folder and what that folder holds of what the passes made, and settles on what it read. PLUMBING: the run's own path (`converse` of
    `passes`), with the marked stand-in in the harness's place and the kit's canned server in the model's, as every test of a run here has them.
    The harness refuses a session to a pass under an unattended runner, so this skips there and runs in
    `tests/test_agent_task_carried_review_run.py`, where one may."""
    if ancestry.unattended():   # the harness refuses a session to a pass under an unattended runner, and no pass starts
        pytest.skip("no work pass runs under an unattended runner")
    _carried(carried)


def _carried(carried):
    """The fault on the run's own path, end to end; see the test naming this one. The work pass writes its fix in the worker's folder and makes
    the folder hide both names it wrote, so no listing answers them; a round's copy must be taken from the folder as it stands when the round
    begins for the round to read any of that at all."""
    node, lead, project = carried.node, carried.lead, carried.project

    (project / "src").mkdir(parents=True, exist_ok=True)
    (project / "src" / "feature.py").write_text("def feature():\n    return 0\n")   # what the run finds when it starts
    name = "carried"
    rec = store.AgentTask(name=name, lead=lead.name, board=node.board, task="mode:carried add the feature", workdir=str(project), model=kit.MODEL,
                          source=str(project), edit=True, review_rounds=None)   # the self-check runs until a round accepts
    store.save(rec)
    answer = passes.converse(   # the run's own path, what `run` of the runner takes from the board
        rec, SimpleNamespace(name=name), SimpleNamespace(record_model=lambda *_: None), lambda _said: None)
    rounds = [each for each in store.graded(name)["grades"] if each["kind"] == "self-check"]
    assert len(rounds) == 1 and rounds[0]["verdict"] == "accept", (rounds, answer.text)
    seen = rounds[0]["checks"][0]["result"]
    assert GOOD in seen, \
        "the first round reads both files as the work's passes left them, each where its own copy holds it: a name the folder hides from its " \
        "listing is not hidden from a round's copy, which is what made a real round say the fix was never applied though the branch's final " \
        "commit holds it: " + seen
    assert "absent" not in seen, "and the round's own reading says nothing of the work's files is absent from its copy: " + seen
    assert not answer.is_error and answer.review is not None and answer.review.accepted, (answer.text, rounds)
    assert (project / "src" / "carried.py").read_text() == "carried = 2\n", "the work's change stands in the folder the rounds read through"


def test_a_fix_pass_is_told_what_changed_since_the_round_that_rejected_read(tmp_path):
    """The other half of the same fault, in the one message: what a rejecting round sends to its fix pass carries what changed since that round
    read the work, before the change as it stands. A fix pass shown only the folder as the run found it, with the rejecting round's change nowhere
    in it, is told its own work is absent and writes it again. PLUMBING: `fix` over real files and the real `Folder`; no model or harness is
    asked."""
    root, held = project(tmp_path), tmp_path / HELD
    folder, read = cand.Folder(root, held), tmp_path / READ
    folder.copy(read)   # the copy the first round reads: none of the work's change stands in it yet
    (root / "src" / "feature.py").write_text("def feature():\n    return 1\n")   # what the work changed after that round's copy was taken
    whole = cand.diff(folder.edits())
    bench = bench_of(folder, read)
    since = check._since(bench, check._read(bench, folder.edits()), whole)   # what changed since that round read the work
    asked = check.fix(store.AgentTask(name="fix-shown", lead="lead", board="board", task="add the feature", workdir=str(root), model="m", edit=True),
                       check.Pass("work", 0, "", "", (), "yolo"),
                       (1, ({"what": "w", "evidence": "e"},), since),   # the round, its findings, and what changed since its round read the work
                       ("", whole, ""), 8192)   # its window, and the work as `review` takes it
    assert "What changed since the review that rejected this read the work:" in asked.message, asked.message[:400]
    assert "+    return 1\n" in asked.message and "changed src/feature.py (+1 -1)" in asked.message, \
        "the fix pass is carried the change its round's reading cannot have seen: " + asked.message[-400:]


def test_the_folder_hides_none_of_the_work_from_edits(tmp_path):
    """`Folder.edits` compares the folder with the copy of it, of every name that stands there — the ones a listing answers and the ones the folder
    hides, which no listing shows any more because a pass made them be ignored. PLUMBING: real files and the real `Folder`; no model, harness or git
    is asked."""
    root, held = tmp_path / WORK, tmp_path / HELD
    (root / "src").mkdir(parents=True)
    (root / "src" / "feature.py").write_text("def feature():\n    return 0\n")
    folder = cand.Folder(root, held)   # no `.gitignore` stood when the run began: the folder is not a git project here
    (root / ".gitignore").write_text("src/out.py\n")
    (root / "src" / "out.py").write_text("carried = 2\n")   # the work's change, under a name the folder now hides from its own listing
    (root / "src" / "feature.py").write_text("def feature():\n    return 1\n")
    found = {each.path for each in folder.edits()}
    assert found == {".gitignore", "src/feature.py", "src/out.py"}, \
        "the ignored name and the file the pass wrote first are both of the change, beside the rule that hides one: " + str(found)


OLD, NEW = "    return 1   # the line the run found\n", "    return 2   # THE FIX\n"


@pytest.mark.timeout(300)
def test_a_round_is_shown_the_work_as_its_passes_left_it_and_carries_no_line_it_never_read(tmp_path):
    """The fault as the real runs reported it (agent-db428a and agent-28036b): a review round of a continued run named a file's OLD line as still
    standing — `serving.py` line 311 `dict[int, list[Any]]` — while the branch's final commit held the new one, and the run ended for want of
    progress. Two things made that, and both are the reviewer's copy, `Folder.copy`: for a name the folder hides from its own listing — a pass
    wrote a file and the folder took to ignoring it, which `listed` answers none of, and the run found none of it standing — the copy held nothing
    at all, so the round read the work's file as absent whatever its passes had left in it; and what a round carries onward (`_read` and `_since`)
    was measured from outside that copy, so the next round and the fix pass were shown the state before the work, an OLD line the round never read,
    and wrote it back. Here the run's folder is a git project holding one tracked line of one file; the work changes that file, writes a second
    file the run found nowhere, and makes the folder ignore that name, before the round's copy is taken. The copy holds both files as the work left
    them, and none of the line the run found; what the round carries onward finds nothing has changed since it read, and names no line of the
    branch the round could not have read. PLUMBING: real files and real git, the real `Folder` and `_read`/`_since` over a marked bench; no model
    or harness is asked."""
    root, held = project(tmp_path), tmp_path / HELD
    (root / "src" / "serving.py").write_text(f"def serve(counts):\n{OLD}")   # what the branch holds when the run begins
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "the branch as the run finds it"], cwd=root, check=True, capture_output=True)
    folder = cand.Folder(root, held)   # the state before the work
    (root / "src" / "serving.py").write_text(f"def serve(counts):\n{NEW}")   # the work changes the tracked file, in the worker's folder at once
    (root / "src" / "helper.py").write_text("helper = 1\n")   # and writes a file under a name the run found nowhere
    (root / ".gitignore").write_text("src/helper.py\n")   # and makes the folder ignore that name: no listing of the folder answers it from here
    # on, and the copy of the run's beginning holds it nowhere either, so nothing but `edits` and `copy` seeing what stands off the listing can
    # tell a round the work's file is there at all
    read = tmp_path / READ
    folder.copy(read)   # the copy this round is given and reads nothing but
    bench = bench_of(folder, read)
    assert "src/helper.py" not in cand.listed(root), "the name must be off the folder's own listing for this to be the fault"
    assert (read / "src" / "serving.py").read_text() == f"def serve(counts):\n{NEW}", \
        "a round's copy holds the file as the pass that changed it left it, and none of the line the run found: " \
        + (read / "src" / "serving.py").read_text()
    assert (read / "src" / "helper.py").read_text() == "helper = 1\n", \
        "the name the folder hides from its listing and the run found nowhere stands in the round's copy only because `copy` sees what no listing " \
        "answers: " + str(sorted(p.relative_to(read).as_posix() for p in read.rglob("*") if p.is_file()))
    whole = cand.diff(folder.edits())
    assert "changed src/serving.py (+1 -1)" in whole and "added src/helper.py (+1 -0)" in whole, whole   # the whole change, as the loop reads it
    mark = check._read(bench, folder.edits())   # what this round read, in the copy it was given as it began
    carried = check._since(bench, mark, whole)   # what the loop carries from this round to the next and to its fix pass
    assert carried == "no file was changed", \
        "a round that read the folder as its passes left it finds nothing has changed since, and carries nothing of the branch onward — where the " \
        "run went wrong, it was shown the state before the work and told its own fix was absent: " + carried
    assert OLD not in carried, \
        "and none of the branch's line, which this round never read in its copy, comes onward as the work's change: " + carried
    (root / "src" / "helper.py").write_text("helper = 2   # the next pass\n")   # what the round's fix pass writes after this round read
    again = tmp_path / "again"   # the next round reads a copy of its own, taken after that pass
    folder.copy(again)
    bench.read_in = lambda: again
    since = check._since(bench, mark, cand.diff(folder.edits()))   # what the next round is shown, and its fix pass
    assert "changed src/helper.py (+1 -1)" in since and "+helper = 2   # the next pass\n" in since and "-helper = 1\n" in since, \
        "a later round is carried only what a pass wrote after the one before it read: " + since
    assert OLD not in since and NEW not in since, \
        "and none of what the first round read whole in its own copy comes to it again, least of all the line the run found: " + since
