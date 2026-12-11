"""A continued run's self-check reads the whole branch — the one fault, held five ways (HANDOFF tier 0).

PLUMBING ONLY: no model is served and no OpenCode runs. The folder, its held copy, the copies a round reads and git are real; the harness is a
marked stand-in and the model the kit's canned server, as every test of a run here has them. Every test here fails on code that gives a review
round the files as the *run found them*: `Folder.copy` taking an ignored name from the held copy, pinning each instruction and settings name to the
copy of the run's beginning, dropping a name for standing off the folder's listing, and leaving standing what a pass removed or came to hide after
the last copy — so a round reads none of what its passes left, or reads a file no pass left at all; `Reviewed` holding the sides of a change from
outside the folder the round reads, so what was carried onward was the state before the work and not the round's own reading; and the loop telling a
fix pass nothing of what its rejecting round's own reading saw. They pass once each round's copy, and each round's memory of it, come from the folder
as it stands when that round begins, every name as its passes left it.

Two of these start a run of the worker's pass and a review round — one of them (`test_a_later_round_reads...`, which shares its fixture with
`tests/test_agent_task_carried_review_run.py`) on the run's own path, `passes.converse`. The harness refuses a session to a process it finds under
the runner of an unattended agent (`ancestry.unattended`, which reads the process table and nothing else), so under such a runner those two skip and
the five that read the folder, its copies and `_read`/`_since` over real files settle the fault without starting a pass."""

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
GOOD = '["src/feature.py:return 2   # CARRIED", "src/carried.py:carried = 2"]'   # what every round's own reading says, once each round's copy is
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
    seen = f"own-reading={{json.dumps(reading(cfg['root']))!r}}"   # the folder this round reads is never named: a round of a self-check is given
    # a copy of the work's folder and reads nothing but it, so naming the folder it stands in proves nothing of what it read — its own reading does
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
    """A marked `agent_task_review.Bench` over the real `Folder` and the copy one round reads, which is all its reading reaches."""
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
    (root / "src" / "feature.py").unlink()   # and a later pass removes a file its round's copy held
    folder.copy(into)   # the round after reads a copy of the same folder, as `_once` takes one per round and attempt
    assert not (into / "src" / "feature.py").exists(), \
        "what the work took away stands nowhere in a later round's copy either, not even off an earlier round's — a round reads its copy and " \
        "nothing else, and a file left standing there answers to it for work its passes never did: " \
        + str(sorted(p.relative_to(into).as_posix() for p in into.rglob("*") if p.is_file()))


@pytest.mark.timeout(300)
def test_a_round_shows_the_next_round_only_its_own_reading(tmp_path):
    """What a round holds of the work — through the copy it reads, which is `Bench.read_in` of it — is what that copy held when the round began, and
    no other state of a name comes onward from it. A name the folder hides from its own listing stands in every round's copy, for a copy is made of
    what stands and not of what a listing answers — so the only state of such a name that comes onward is what the round read. A name no round's
    copy ever held — one a pass wrote after its round's copy was taken — was shown to that round in no state at all, and comes onward as pure added
    content, never from the state before the work. Shown the state before the work instead, a fix pass is told its own work is absent, writes it
    again, and the rounds end for want of progress. PLUMBING: real files, the real `Folder`, and `_read`/`_since` over a marked bench;
    no model or harness is asked."""
    root, held = project(tmp_path), tmp_path / HELD
    folder = cand.Folder(root, held)   # the state before the work
    read = tmp_path / READ
    (root / "src" / "feature.py").write_text("def feature():\n    return 1\n")   # what the work changed, in the folder at once
    (root / "src" / "wanted.py").write_text("wanted = 2   # before this round read\n")   # its other change, under a name no pass hid yet
    whole = cand.diff(folder.edits())   # the whole change, as a first round is shown it
    assert "-    return 0\n" in whole and "added src/wanted.py (+1 -0)" in whole, whole
    folder.copy(read)   # the copy this round reads, taken as its pass ran: the listed file as its passes left it
    bench = bench_of(folder, read)
    assert (read / "src" / "wanted.py").read_text() == "wanted = 2   # before this round read\n", \
        "a name no listing answers stands in the round's own copy, where its reading finds it"
    (root / ".gitignore").write_text("src/wanted.py\n")   # and a pass makes the folder hide that name, and take `.gitignore` off itself
    assert "src/wanted.py" not in cand.listed(root) and ".gitignore" not in cand.listed(read), \
        "from here no listing of the folder answers the hidden name, and the round's copy was taken before the folder held a `.gitignore` at all"
    mark = check._read(bench, folder.edits())   # what this round read, from its own copy
    assert mark.read_nothing == {".gitignore"}, \
        "the only name this round read nothing of is one its pass wrote after its copy was taken and made the folder hide from its listing itself — " \
        "and it is carried no state of it, for none of the state before the work was ever shown to the round: " + str(mark.read_nothing)
    assert "src/wanted.py" not in mark.read_nothing, \
        "and none of the name the round read whole in its own copy comes onward as what it read nothing of: " + str(mark.read_nothing)
    carried = check._since(bench, mark, whole)   # what a later round and the fix pass are carried
    assert carried == "added .gitignore (+1 -0)\n\n--- /dev/null\n+++ b/.gitignore\n@@ -0,0 +1 @@\n+src/wanted.py\n", \
        "the one thing since this round read is the very file its pass wrote to hide the work's name, and it comes as pure added content — none of " \
        "what the round read whole in its own copy, and none of the branch the run found, changes at all: " + carried
    assert "return 0" not in carried, \
        "and none of the branch as the run found it, which this run never changed, comes onward: " + carried
    (root / "src" / "feature.py").write_text("def feature():\n    return 3\n")   # what the fix pass writes after that round read
    again = tmp_path / "again"   # the next round reads a copy of its own, taken after the fix
    folder.copy(again)
    assert (again / "src" / "wanted.py").read_text() == "wanted = 2   # before this round read\n", \
        "a name no listing answers stands in the next round's copy, where its own reading finds it"
    bench.read_in = lambda: again
    after = check._read(bench, folder.edits())   # the round the fix pass is rejected by: it read both files whole, in its own copy
    assert after.read_nothing == set(), "and this round read the hidden name in its own copy: " + str(after.read_nothing)
    (root / "src" / "feature.py").write_text("def feature():\n    return 4\n")   # what the next fix pass writes, after this round read
    (root / "src" / "wanted.py").write_text("wanted = 7\n")   # and what it writes in the name a pass had made the folder hide
    carried = check._since(bench, after, cand.diff(folder.edits()))
    assert "+    return 4\n" in carried and "-    return 3\n" in carried and "+wanted = 7\n" in carried \
        and "-wanted = 2   # before this round read\n" in carried, \
        "the fix pass that follows is carried only what was written after its round read, the hidden name's change among it — and none of the " \
        "branch, which this run never changed: " + carried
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
    if ancestry.unattended():   # the harness asks the same of every pass, and refuses one that stands under such a runner
        pytest.skip("SKIPPED BY DESIGN: `ancestry.unattended` finds the runner of an unattended agent above this process, so no pass of the run "
                    "below can have a session and the run cannot start here. The plumbing tests of the same fault in this file — the folder copy, "
                    "the round's reading and the fix pass's message over the real `Folder` and real files — run and settle wherever pytest stands, "
                    "and do not skip.")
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


@pytest.mark.timeout(300)
def test_a_round_shown_the_work_as_its_passes_left_it_never_reads_the_line_the_run_found(tmp_path):
    """The fault the two real runs reported (agent-db428a and agent-28036b), in the two shapes that made it. A review round of a continued run named
    one file's old line as still standing — `serving.py` line 311, `dict[int, list[Any]]` — while the branch's final commit held the new one, and the
    run ended for want of progress. Its copy of the work was made from the folder as the *run* found it, and none of what its own passes had left
    there stood in it, so it read the file as the branch had it and named the old line as the work's. Two things made that, both of them the copy:
    for a name the folder hides from its own listing — a pass wrote a file and the folder took to ignoring it, which `listed` answers none of and the
    run found nowhere — it held nothing at all, so the work's file came to the round as absent; and what a round carries onward was measured from
    outside the copy, so the next round and the rejecting round's fix pass were shown the state before the work — an old line the round never read —
    and wrote it back, which is the second shape: progress made and undone, round after round, and the run ends for want of it. Here the folder is a
    git project holding one tracked line; its passes change that file, write a second file the run found nowhere, and make the folder ignore that
    name, all before the round's copy is taken. The copy holds both files as the passes left them and none of the line the run found; what the round
    carries onward finds nothing has changed since it read and names no line of the branch; the fix pass a rejection goes to is carried none of what
    its round read whole; and a line a later pass writes back stands in that pass's round's own copy, so it too comes onward as nothing changed —
    which is what stops a run from ever seeing its work undone. PLUMBING: real files and real git, the real
    `Folder` and `_read`/`_since` over a marked bench; no model or harness is asked."""
    root, held = project(tmp_path), tmp_path / HELD
    old, new = "    return 1   # the line the run found\n", "    return 2   # THE FIX\n"   # what the branch holds, and what the work writes over it
    (root / "src" / "serving.py").write_text(f"def serve(counts):\n{old}")   # what the branch holds when the run begins
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "the branch as the run finds it"], cwd=root, check=True, capture_output=True)
    folder = cand.Folder(root, held)   # the state before the work
    (root / "src" / "serving.py").write_text(f"def serve(counts):\n{new}")   # the work changes the tracked file, in the worker's folder at once
    (root / "src" / "helper.py").write_text("helper = 1\n")   # and writes a file under a name the run found nowhere
    (root / ".gitignore").write_text("src/helper.py\n")   # and makes the folder ignore that name: no listing of the folder answers it from here
    # on, and the copy of the run's beginning holds it nowhere either, so nothing but `edits` and `copy` seeing what stands off the listing can
    # tell a round the work's file is there at all
    read = tmp_path / READ
    folder.copy(read)   # the copy this round is given and reads nothing but
    bench = bench_of(folder, read)
    assert "src/helper.py" not in cand.listed(root), "the name must be off the folder's own listing for this to be the fault"
    assert (read / "src" / "serving.py").read_text() == f"def serve(counts):\n{new}", \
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
    assert old not in carried, \
        "and none of the branch's line, which this round never read in its copy, comes onward as the work's change: " + carried
    asked = check.fix(store.AgentTask(name="fix-shown", lead="lead", board="board", task="add the feature", workdir=str(root), model="m", edit=True),
                       check.Pass("work", 0, "", "", (), "yolo"),
                       (1, ({"what": "the fix is not in the files you read", "evidence": "serving.py holds a line this round never read"},), carried),
                       ("", cand.diff(folder.edits()), ""), 8192)   # the rejecting round's findings and what its own reading could not have seen
    before, _, after = asked.message.partition("The change as it stands")   # what its round could not have read, then the work as it stands
    assert "What changed since the review that rejected this read the work:" in before, before[:200]
    assert new not in before and old not in before, \
        "nothing of what its round read whole in its own copy is carried to the fix pass — least of all the line the run found, which is what a fix " \
        "pass shown the state before the work wrote back again, round after round, until the run ended for want of progress: " + before[-400:]
    assert "THE FIX" in after, \
        "and the change as it stands, which is where a fix pass begins, holds the line its round did read: " + after[:400]
    (root / "src" / "helper.py").write_text("helper = 2   # the next pass\n")   # what the round's fix pass writes after this round read
    again = tmp_path / "again"   # the next round reads a copy of its own, taken after that pass
    folder.copy(again)
    bench.read_in = lambda: again
    since = check._since(bench, mark, cand.diff(folder.edits()))   # what the next round is shown, and its fix pass
    assert "changed src/helper.py (+1 -1)" in since and "+helper = 2   # the next pass\n" in since and "-helper = 1\n" in since, \
        "a later round is carried only what a pass wrote after the one before it read: " + since
    assert new not in since and "def serve" not in since, \
        "and none of what the first round read whole in its own copy comes to it again, least of all the line the run found: " + since
    (root / "src" / "serving.py").write_text(f"def serve(counts):\n{old}")   # a pass writes the branch's line back, after that round read
    again2 = tmp_path / "again2"   # the round after reads a copy of its own, taken after that pass, as `_once` takes one per round
    folder.copy(again2)
    bench.read_in = lambda: again2
    later = check._read(bench, folder.edits())   # what that round read, in the copy it was given
    carried = check._since(bench, later, cand.diff(folder.edits()))   # what the round after it, and its fix pass, are then told
    assert carried == "no file was changed", \
        "the line written back stands in this round's own copy, so it carries nothing of it onward: a round is told its own work is absent only " \
        "when its reading comes from outside its copy, which is where a real run's fix wrote the branch's line back round after round: " + carried


@pytest.mark.timeout(300)
def test_a_file_the_run_found_and_a_pass_made_be_ignored_stands_in_every_later_rounds_copy(tmp_path):
    """The live symptom of agent-db428a and agent-28036b, in its plainest shape, and the one the other tests of this fault miss. A continued run's
    reviewer said a file still held the branch's old line — `serving.py` line 311, `dict[int, list[Any]]` — while the branch's final commit held the
    new one, and the run was rejected for no progress. The file was *not* new to the run: it stood there when the run began, git listed it, and the
    held copy of the run's beginning holds the old line. What made it read as absent from every later round's copy was the *sequence*: a pass
    changed the file, then wrote `.gitignore` making the folder take no note of that name. From that pass on, the folder's own listing answers none
    of it, and a copy built off the listing — or off the names the listing hid *relative to the run's beginning* — drops the file the work changed,
    so it comes to the next round as absent. It is the file the work fixed, and it must stand in every later round's copy as the pass left it.
    `Folder._seen` compares what stands now against what the listing answers *now* — a name that stands and no listing answers now is carried to
    every round, whichever state the run found it in. PLUMBING: real files and real git, the real `Folder`; no model, harness or bench is asked."""
    root, held, into = tmp_path / WORK, tmp_path / HELD, tmp_path / READ
    (root / "src").mkdir(parents=True)
    for words in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", *words], cwd=root, check=True, capture_output=True)
    (root / "source.py").write_text("source = 1\n")   # the one file the branch holds, as the run finds it
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "the branch before the run"], cwd=root, check=True, capture_output=True)
    old, new = "    return 0\n", "    return 1   # THE FIX\n"   # the file's line as the run found it, and what the work writes over it
    (root / "src" / "serving.py").write_text(f"def serve(counts):\n{old}")   # a file the run finds there, untracked, which its listing answers
    folder = cand.Folder(root, held)   # the state before the work; the run's listing answers src/serving.py
    assert "src/serving.py" in folder.names, "the file the run changed must be one the run found and listed, or this is not the symptom"
    (root / "src" / "serving.py").write_text(f"def serve(counts):\n{new}")   # a pass changes the file, in the folder at once
    (root / ".gitignore").write_text("src/serving.py\n")   # and a later pass makes the folder take no note of that very name
    assert "src/serving.py" not in cand.listed(root), \
        "from this pass on, no listing of the folder answers the file the work changed — which is what a reviewer's copy must not lose: " \
        + str(cand.listed(root))
    now, hidden = folder._seen()
    assert "src/serving.py" in now | hidden, \
        "the file the run found, changed by a pass and then made to be ignored, is among the names a round's copy must carry: " \
        f"listed={sorted(now)} hidden={sorted(hidden)}"
    found = {each.path for each in folder.edits()}
    assert "src/serving.py" in found, \
        "and it is of the change the run reports, not a name no listing answers and so no edit sees: " + str(found)
    folder.copy(into)   # the copy a later round is given and reads nothing but
    assert (into / "src" / "serving.py").read_text() == f"def serve(counts):\n{new}", \
        "a later round reads the file as the pass that changed it left it — the fix, not the line the run found, and not absent — which is exactly " \
        "what the two real runs' reviewers could not read and called no progress: " \
        + (repr((into / "src" / "serving.py").read_text()) if (into / "src" / "serving.py").exists() else "ABSENT from the round's copy")
    # and none of the branch's old line, which no round is shown, comes onward as the work's change: the round reads its own copy
    whole = cand.diff(folder.edits())
    mark = check._read(bench_of(folder, into), folder.edits())
    carried = check._since(bench_of(folder, into), mark, whole)   # what the loop carries to the next round and to its fix pass
    assert old not in carried, \
        "the branch's line the run found, which a round that reads its own copy never saw, does not come onward as the work's change and get " \
        "written back by its fix pass: " + carried

