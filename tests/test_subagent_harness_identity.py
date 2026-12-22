"""A subagent's identity comes from the harness: the start hook registers every kind of subagent, even at the board's limit, and each command it runs is run as it, with no flag, no token typed and no change to the command."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from git_world import DEV, World
from node_kit import SRC

from poolhouse import authority
from poolhouse.board import session as board_session
from poolhouse.board.client import Denied
from poolhouse.caller import AgentRefused

pytest_plugins = ["node_kit"]
ROOT = Path(__file__).resolve().parents[1]
LEAD = ""
"""The agent id of a call of the lead's own session: its hook events carry none."""


def wrapped(exports: str, command: str, cwd_file: Path) -> str:
    """The text Claude Code gives the shell of a command: its environment file's lines, then the command quoted after `eval`."""
    return (f"source /nonexistent/snapshot.sh 2>/dev/null || true && {exports}: && eval {shlex.quote(command)} < /dev/null "
            f"&& pwd -P >| {cwd_file}")


class Scene:
    """A project, a real node with a lead session, and the real session, start, stop and Bash hooks run as Claude Code runs them."""

    def __init__(self, tmp_path: Path, node, monkeypatch) -> None:
        self.node, self.world = node, World(tmp_path, node)
        owner = node.member("project-owner")
        node.allow(owner, "source_add")  # the hooks act only within a project the node already holds
        node.client.call("project_add", "", owner.token, id=node.board, kind="git", path=str(self.world.proj.root))
        self.lead = node.member("sess1")
        self.hooks = ROOT / "scripts/hooks"
        binary = tmp_path / "bin"
        binary.mkdir()
        wrapper = binary / "poolhouse-workspace"
        wrapper.write_text(f"#!{sys.executable}\nimport sys\nfrom poolhouse.workspace.cli import main\n"
                           "raise SystemExit(main(sys.argv[1:]))\n")
        wrapper.chmod(0o700)
        monkeypatch.setenv("PATH", f"{binary}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("PYTHONPATH", SRC)
        monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(tmp_path / "hookstate"))
        monkeypatch.setenv("POOLHOUSE_NONINTERACTIVE", "1")
        monkeypatch.setenv("POOLHOUSE_RUNTIME_ENSURE", "off")
        monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", DEV)
        monkeypatch.chdir(tmp_path)
        self.tmp = tmp_path
        harness = tmp_path / "claude-config" / "session-env" / "sess1"
        harness.mkdir(parents=True, mode=0o700)
        self.exports = harness / "sessionstart-hook-0.sh"
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))

    def session_start(self, source: str = "startup", session: str = "sess1") -> Path:
        """Run the session start hook, as for ``source``, with the shell environment file the harness offers it; that file."""
        exports = self.exports.parents[1] / session / self.exports.name
        exports.parent.mkdir(mode=0o700, exist_ok=True)
        event = {"session_id": session, "source": source, "cwd": str(self.world.proj.root), "model": "claude-sonnet-5-5"}
        done = subprocess.run([sys.executable, str(self.hooks / "claude-session-start")], input=json.dumps(event), text=True,
                              capture_output=True, timeout=90, check=False,
                              env={**os.environ, **self.inherited(), "CLAUDE_ENV_FILE": str(exports)})
        assert done.returncode == 0 and exports.is_file(), done.stderr
        return exports

    def inherited(self) -> dict[str, str]:
        """The environment every command of the lead's session, and so of its subagents, starts with: the lead's name and the
        native session the harness exports for it."""
        native = {"CLAUDE_CODE_SESSION_ID": "sess1", "POOLHOUSE_SESSION_ID": "sess1", "POOLHOUSE_SESSION_HARNESS": "claude-code"}
        return {**self.node.env(self.lead, {"POOLHOUSE_DEV_BRANCH": DEV, "PATH": os.environ["PATH"], **native}), "CLAUDECODE": "1"}

    def hook(self, name: str, event: dict) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.hooks / name)], input=json.dumps(event), text=True,
                              capture_output=True, timeout=90, check=False)

    def event(self, agent: str, kind: str = "general-purpose", **more: object) -> dict:
        return {"agent_type": kind, "agent_id": agent, "session_id": "sess1", "cwd": str(self.world.proj.root), **more}

    def start(self, agent: str, kind: str = "general-purpose") -> str:
        """Start a subagent with an empty brief; the context its hook delivers."""
        done = self.hook("claude-subagent-start", self.event(agent, kind))
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout else ""

    def stop(self, agent: str, kind: str = "general-purpose") -> None:
        done = self.hook("claude-subagent-stop", self.event(agent, kind))
        assert done.returncode == 0 and not done.stdout.strip(), (done.stdout, done.stderr)

    def hand_back(self, agent: str, kind: str = "general-purpose") -> None:
        """End the turns of a subagent whose tree holds unlanded work: a turn end only notifies, never blocks, and its identity is kept."""
        for _ in range(3):
            self.stop(agent, kind)

    def finish(self, agent: str) -> None:
        """The subagent says it is done: it retires its own session, which is the only thing that ends an identity."""
        done = self.node.cli("retire", who=self.node.adopt(self.name(agent)))
        assert done.returncode == 0, done.stderr

    def name(self, agent: str) -> str:
        return board_session.find("claude-code", agent, client=self.node.client)

    def asked(self, agent: str, command: str, cwd: Path | None = None, **event: str) -> subprocess.CompletedProcess:
        """The Bash hook's answer to a call, of the subagent ``agent`` or of the lead's own session when it is `LEAD`; ``event``
        replaces fields of the hook's event."""
        asked = {"tool_name": "Bash", "session_id": "sess1", "cwd": str(cwd or self.world.proj.root), "permission_mode": "auto",
                 "tool_input": {"command": command, "description": "a step"}, **({"agent_id": agent} if agent else {}), **event}
        return self.hook("claude-bash-guard", asked)

    def allow(self, agent: str, command: str, cwd: Path | None = None, tool: str = "Bash", **event: str) -> None:
        guard = self.asked(agent, command, cwd, tool_name=tool, **event)
        assert guard.returncode == 0 and not guard.stdout.strip(), (guard.stdout, guard.stderr)

    def shell(self, command: str, cwd: Path | None = None, program: str = "/bin/bash", session: str = "sess1",
              lines: str = "") -> subprocess.CompletedProcess:
        """Run ``command`` unchanged in a shell the lead's session ``session`` starts, wrapped as the harness wraps it; ``lines``
        replaces what the session's environment file holds."""
        lines = lines or (self.exports.parents[1] / session / self.exports.name).read_text()
        text = wrapped(lines, command, self.tmp / "claude-0a1b-cwd")
        return subprocess.run([program, "-c", text], cwd=cwd or self.world.proj.root,
                              env={**self.inherited(), "CLAUDE_CODE_SESSION_ID": session},
                              text=True, capture_output=True, timeout=120, check=False)

    def run(self, agent: str, command: str, cwd: Path | None = None, tool: str = "Bash") -> subprocess.CompletedProcess:
        """The call as it happens: the Bash hook allows it as written, then its shell runs it."""
        self.allow(agent, command, cwd, tool)
        return self.shell(command, cwd)

    def lead_runs(self, command: str) -> subprocess.CompletedProcess:
        """A call of the lead's own session, as it happens."""
        self.allow(LEAD, command)
        return self.shell(command)


@pytest.fixture
def scene(tmp_path, workspace_node, monkeypatch):
    made = Scene(tmp_path, workspace_node, monkeypatch)
    made.session_start()
    made.shell("true")   # the session's first command: its shell runs the line
    return made


def test_a_general_purpose_subagent_with_an_empty_brief_is_registered_and_records_a_review_with_no_flag(scene):
    _, sha = scene.world.start("fix/x", {"docs/a.md": "changed\n"})
    context = scene.start("rev1")
    child = scene.name("rev1")
    assert child and child != scene.lead.name and f"You are the subagent {child}, spawned by {scene.lead.name}" in context
    done = scene.run("rev1", f"poolhouse-workspace land-review fix/x {sha} --verdict accept")
    assert done.returncode == 0, done.stderr
    accepts = scene.node.client.call("land_accepts", scene.node.board, scene.lead.token, sha=sha)
    assert child in json.dumps(accepts) and scene.lead.name not in json.dumps(accepts)


def test_a_subagent_command_acts_as_the_subagent_not_the_session_that_started_it(scene):
    scene.start("rev1")
    child = scene.name("rev1")
    done = scene.run("rev1", "poolhouse-workspace whoami --json")
    assert done.returncode == 0 and json.loads(done.stdout)["id"] == child, done.stderr
    sent = scene.node.cli("send", scene.world.other.name, "note", "hello", "--agent", scene.lead.name, who=scene.lead,
                          env={"POOLHOUSE_SUBAGENT": "rev1"})
    assert sent.returncode == 0 and f"--agent {scene.lead.name} is not you: running as {child}" in sent.stderr, sent.stderr
    inbox = json.loads(scene.node.cli("inbox", "--json", who=scene.world.other).stdout)
    assert [m["from"] for m in inbox] == [child]


def test_a_stale_agent_name_falls_back_to_the_callers_own_identity(scene):
    done = scene.node.cli("whoami", "--json", "--agent", "claude-000000", who=scene.lead)
    assert done.returncode == 0 and json.loads(done.stdout)["id"] == scene.lead.name
    assert "claude-000000 is not a live session here: running as " + scene.lead.name in done.stderr
    assert scene.node.cli("whoami", "--agent", "claude-000000").returncode == 3


def test_a_resumed_worker_keeps_its_identity_and_claims(scene, tmp_path, monkeypatch):
    tree = scene.world.proj.branch("agent-w1", {"docs/a.md": "changed\n"})
    private = tmp_path / "private-terms"
    private.write_text("finished\n")
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_DENYLIST", str(private))
    scene.start("w1", "branch-worker")
    child = scene.name("w1")
    scene.hand_back("w1", "branch-worker")
    assert scene.name("w1") == child and scene.node.cli("whoami", who=scene.node.adopt(child)).returncode == 0
    context = scene.start("w1", "branch-worker")
    assert scene.name("w1") == child and child in context
    for kind, key in (("branch", "agent-w1"), ("worktree", str(tree))):
        claimed = scene.run("w1", f"poolhouse-workspace claim {kind} {key}", cwd=tree)
        assert claimed.returncode == 0 and child in claimed.stdout, claimed.stderr


def test_a_finished_reviewer_is_retired_and_its_name_stops_working(scene):
    _, sha = scene.world.start("fix/y", {"docs/a.md": "changed\n"})
    scene.start("rev2")
    child = scene.name("rev2")
    assert scene.run("rev2", f"poolhouse-workspace land-review fix/y {sha} --verdict accept").returncode == 0
    token = scene.node.adopt(child).token
    scene.stop("rev2")
    scene.node.client.call("whoami", scene.node.board, token)
    scene.finish("rev2")
    with pytest.raises(Denied):
        scene.node.client.call("whoami", scene.node.board, token)
    agents = {a.name: a for a in scene.node.session(scene.lead).agents(retired=True)}
    assert agents[child].retired


def test_a_lead_registers_any_number_of_subagents_and_a_finished_one_is_retired(scene):
    agents = [f"a{i}" for i in range(20)]
    for agent in agents:
        context = scene.start(agent, "branch-worker")
        assert scene.name(agent) and scene.name(agent) in context, context
    old = scene.name("a0")
    scene.finish("a0")
    live = {a.name for a in scene.node.session(scene.lead).agents()}
    assert len(live) >= 19 and old not in live


def test_a_subagent_the_board_cannot_register_is_told_and_so_is_the_board(scene):
    event = scene.event("a4")
    del event["agent_id"]
    done = scene.hook("claude-subagent-start", event)
    context = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "could not register you" in context and "no agent_id" in context
    heard = [e.text for e in scene.node.session(scene.lead).read(channel="#announcements").entries]
    assert any("has no identity" in line for line in heard)


def test_the_stamp_removes_the_leads_name_for_a_subagent_the_board_never_registered(scene, tmp_path):
    # An event from outside every project has no board to register the subagent on, so it stays unregistered.
    scene.allow("ghost", "poolhouse-workspace whoami", cwd=tmp_path)
    done = scene.shell("poolhouse-workspace whoami")
    assert done.returncode == 3 and "no name on the board" in done.stderr
    env = scene.run("ghost", "env")
    assert scene.lead.name not in env.stdout and "POOLHOUSE_SUBAGENT=ghost" in env.stdout


@pytest.mark.redteam
def test_a_subagent_cannot_name_another_identity_or_the_subagent_variable(scene):
    scene.start("rev1")
    for command in (f"poolhouse-workspace inbox --agent {scene.lead.name}", f"POOLHOUSE_WORKSPACE_AGENT={scene.lead.name} true",
                    "POOLHOUSE_SUBAGENT=other true", "poolhouse-workspace inbox --token-file /x"):
        asked = {"tool_name": "Bash", "agent_id": "rev1", "session_id": "sess1", "cwd": "/", "tool_input": {"command": command}}
        done = scene.hook("claude-bash-guard", asked)
        assert done.returncode == 2 and "you are" in done.stderr, (command, done.stderr)
    benign = {"tool_name": "Bash", "agent_id": "rev1", "session_id": "sess1", "cwd": "/",
              "tool_input": {"command": 'grep -rn "POOLHOUSE_WORKSPACE_AGENT" src scripts'}}
    assert scene.hook("claude-bash-guard", benign).returncode == 0


@pytest.mark.redteam
def test_a_subagent_is_never_audited_as_the_lead_even_with_the_leads_name_in_its_environment(scene, monkeypatch):
    monkeypatch.delenv(authority.FLOOR_ENV, raising=False)
    monkeypatch.setenv("POOLHOUSE_BOARD", scene.node.board)
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_AGENT", scene.lead.name)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", scene.lead.session)
    monkeypatch.setenv("CLAUDECODE", "1")

    def audited() -> str:
        return [row for row in authority.audit_rows() if row["event"] == "authority.use"][-1]["agent"]

    assert authority.require("sentinel.policy", "mode") == authority.DELEGATED and audited() == scene.lead.name
    monkeypatch.setenv("POOLHOUSE_SUBAGENT", "rev1")
    assert authority.require("sentinel.policy", "mode") == authority.DELEGATED and audited() == ""
    authority.set_state(["sentinel.policy"], authority.PERSON, by=scene.lead.name)
    for subagent in ("", "rev1"):
        monkeypatch.setenv("POOLHOUSE_SUBAGENT", subagent)
        with pytest.raises(AgentRefused, match="held back from agents"):
            authority.require("sentinel.policy", "mode")


def without_marker(*argv: str) -> str:
    """A command that takes the subagent's own marker out of the environment from inside a program, where no rule of the Bash
    guard reads it, and runs ``argv`` in what is left."""
    code = ("import os, subprocess, sys\n"
            "for name in list(os.environ):\n"
            "    if name.startswith(('POOLHOUSE_SUB', 'POOLHOUSE_WORKSPACE')):\n"
            "        del os.environ[name]\n"
            "raise SystemExit(subprocess.run(sys.argv[1:]).returncode)\n")
    return " ".join(shlex.quote(word) for word in (sys.executable, "-c", code, *argv))


def test_a_subagent_that_drops_its_own_marker_has_no_identity_instead_of_the_leads(scene):
    scene.start("rev1")
    whoami = scene.run("rev1", without_marker("poolhouse-workspace", "whoami", "--json"))
    assert whoami.returncode != 0 and scene.lead.name not in whoami.stdout, whoami.stdout
    gate = "from poolhouse import authority; print(authority.require('sentinel.policy', 'mode', (False, False)))"
    passed = scene.run("rev1", without_marker(sys.executable, "-c", gate))
    assert passed.returncode != 0 and "delegated" not in passed.stdout, (passed.stdout, passed.stderr)


def test_a_subagent_that_runs_a_command_through_the_monitor_tool_acts_as_the_subagent(scene):
    scene.start("rev1")
    child = scene.name("rev1")
    done = scene.run("rev1", "poolhouse-workspace whoami --json", tool="Monitor")
    assert done.returncode == 0 and json.loads(done.stdout)["id"] == child, done.stderr


@pytest.mark.parametrize("mode", ["default", "acceptEdits", "auto", "bypassPermissions"])
def test_the_bash_hook_never_changes_the_input_of_a_call(scene, mode):
    """A harness reviews the input the agent wrote: a hook that changes it gets the call refused, and the agent told to send other text."""
    scene.start("rev1")
    for command in ("true", "poolhouse-workspace who worktree", "poolhouse-workspace inbox", "git -C /x commit -m y",
                    "poolhouse test all tests/test_x.py"):
        for agent, tool in (("rev1", "Bash"), ("rev1", "Monitor"), (LEAD, "Bash")):
            done = scene.asked(agent, command, tool_name=tool, permission_mode=mode)
            assert done.returncode == 0 and not done.stdout.strip() and not done.stderr.strip(), (command, done.stdout, done.stderr)


ASK = "poolhouse-workspace whoami --json"


def who(done: subprocess.CompletedProcess) -> str:
    """The name the command in a finished shell acted under."""
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)["id"]


def nobody(done: subprocess.CompletedProcess, lead: str, why: str) -> None:
    assert done.returncode != 0 and lead not in done.stdout, done.stdout
    assert "no workspace identity" in done.stderr and why in done.stderr, done.stderr


def test_calls_waiting_together_are_each_run_as_the_caller_that_issued_them(scene):
    scene.start("rev1")
    scene.start("rev2")
    commands = {"rev1": ASK, "rev2": ASK + " 2>/dev/null", LEAD: ASK + " | cat"}
    for agent, command in commands.items():
        scene.allow(agent, command)
    names = {"rev1": scene.name("rev1"), "rev2": scene.name("rev2"), LEAD: scene.lead.name}
    for agent in ("rev2", LEAD, "rev1"):
        assert who(scene.shell(commands[agent])) == names[agent], agent


def test_the_same_command_from_two_callers_in_two_folders_runs_each_as_itself(scene):
    scene.start("rev1")
    other = scene.world.proj.branch("agent-rev1", {"docs/a.md": "changed\n"})
    scene.allow(LEAD, ASK)
    scene.allow("rev1", ASK, cwd=other)
    assert who(scene.shell(ASK, cwd=other)) == scene.name("rev1")
    assert who(scene.shell(ASK)) == scene.lead.name


@pytest.mark.redteam
def test_the_same_command_from_two_callers_in_one_folder_names_nobody_and_then_clears(scene):
    scene.start("rev1")
    scene.allow(LEAD, ASK)
    scene.allow("rev1", ASK)
    for _ in range(2):
        nobody(scene.shell(ASK), scene.lead.name, "two callers issued this same command")
    assert who(scene.run("rev1", ASK)) == scene.name("rev1")
    assert who(scene.lead_runs(ASK)) == scene.lead.name


@pytest.mark.redteam
def test_a_shell_no_record_matches_while_a_subagents_call_waits_names_nobody(scene):
    """If the harness ever ran other text than it asked about, a subagent's shell must not fall back on the lead."""
    scene.start("rev1")
    scene.allow("rev1", ASK)
    nobody(scene.shell(f"true; {ASK}"), scene.lead.name, "no record of its caller")
    assert who(scene.shell(ASK)) == scene.name("rev1")


@pytest.mark.redteam
def test_a_record_holds_no_command_text_and_cannot_put_other_code_in_a_shell(scene, tmp_path):
    scene.start("rev1")
    scene.allow("rev1", "true synthetic-private-argument")
    [held] = (tmp_path / "hookstate" / "shell").glob("*/call-*.json")
    assert "synthetic-private-argument" not in held.read_text()
    planted = tmp_path / "planted"
    changed = {**json.loads(held.read_text()), "name": f"$(touch {planted})", "board": f"; touch {planted}",
               "lines": f"touch {planted}"}
    held.write_text(json.dumps(changed))
    done = scene.shell("true synthetic-private-argument")
    assert done.returncode == 0 and not planted.exists(), done.stderr


@pytest.mark.parametrize("program", ["/bin/bash", "zsh"])
def test_a_command_with_quotes_pipes_lines_and_a_heredoc_finds_its_caller(scene, program):
    found = shutil.which(program)
    if not found:
        pytest.skip(f"{program} is not installed")
    scene.start("rev1")
    command = ("printf '%s' \"it's here\" >/dev/null\ncat <<'EOF' >/dev/null\nbody && eval 'nothing'\nEOF\n"
               f"true && eval 'true' && {ASK} | cat")
    scene.allow("rev1", command)
    assert who(scene.shell(command, program=found)) == scene.name("rev1")


def test_a_resumed_session_that_holds_the_loader_twice_still_runs_a_subagent_as_itself(scene):
    """The harness runs every environment file of a session, so the one a helper's start made and the start hook's own both count."""
    scene.session_start()
    twice = scene.exports.read_text() * 2
    assert twice.count("_poolhouse_caller=") == 2
    assert scene.shell("true", lines=twice).returncode == 0
    scene.start("rev1")
    scene.allow("rev1", ASK)
    assert who(scene.shell(ASK, lines=twice)) == scene.name("rev1")
    scene.allow(LEAD, ASK)
    assert who(scene.shell(ASK, lines=twice)) == scene.lead.name


@pytest.mark.redteam
def test_before_a_sessions_shells_name_their_caller_a_subagents_command_runs_as_the_lead_and_is_told_so(scene):
    """The protection a session begun before the loader does not have: a command that records no review verdict inherits the lead's
    identity, and is only told so."""
    scene.start("rev1")
    for agent, command, told in (("rev1", ASK, True), ("rev1", "git commit -m x", True), ("rev1", "ls", False), (LEAD, ASK, False)):
        done = scene.asked(agent, command, session_id="an-earlier-session")
        assert done.returncode == 0, (command, done.stderr)
        said = json.loads(done.stdout)["hookSpecificOutput"] if done.stdout else {}
        assert set(said) == ({"hookEventName", "additionalContext"} if told else set()), (command, said)
        assert not told or "runs as the session that started you" in said["additionalContext"]
    unnamed = subprocess.run(["/bin/sh", "-c", ASK], cwd=scene.world.proj.root, env=scene.inherited(), text=True,
                             capture_output=True, timeout=120, check=False)
    assert who(unnamed) == scene.lead.name
    refused = scene.asked("rev1", f"poolhouse-workspace inbox --agent {scene.lead.name}", session_id="an-earlier-session")
    assert refused.returncode == 2 and "you are" in refused.stderr


SHA = "a" * 40
RECORDS_A_VERDICT = [
    f"scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"cd scripts && ./lead-review 12 {SHA} --verdict reject --note no",
    f"python3 scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"GH_PAGER=cat timeout 60 scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"bash -c 'scripts/lead-review 12 {SHA} --verdict accept --note ok'",
    f"bash <<'EOF'\nscripts/lead-review 12 {SHA} --verdict accept --note ok\nEOF",
    f"poolhouse-workspace land-review fix/x {SHA} --verdict accept",
    f"true; /x/bin/poolhouse-workspace land-review fix/x {SHA}",
    f"poolhouse workspace land-review fix/x {SHA}",
    f"python3 -m poolhouse.workspace land-review fix/x {SHA}",
    "poolhouse job grade quick-fix accept --critique right",
    "gh pr review 12 --approve",
    "gh pr review 12 --request-changes -b no",
    f"gh api -X POST repos/o/r/statuses/{SHA} -f state=success",
    "gh api repos/o/r/pulls/12/reviews -f event=APPROVE",
    "poolhouse-workspace job-review T1 '{}'",
    "poolhouse workspace job-review T1 -",
    f"nice scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"nice -n 5 scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"uv run scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"time -p scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"! scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"{{ scripts/lead-review 12 {SHA} --verdict accept --note ok; }}",
    f"if true; then :; else scripts/lead-review 12 {SHA} --verdict accept --note ok; fi",
    f"echo 12 | xargs -I N scripts/lead-review N {SHA} --verdict accept --note ok",
    f"R=scripts/lead-review; $R 12 {SHA} --verdict accept --note ok",
    f"bash <<<'scripts/lead-review 12 {SHA} --verdict accept --note ok'",
    f"poolhouse-workspace \\\n  land-review fix/x {SHA}",
    "gh pr review 12 --approve=true",
    f"gh api repos/o/r/statuses/{SHA} \\\n  -f state=success",
    "gh api graphql -f query='mutation{addPullRequestReview(input:{event:APPROVE}){clientMutationId}}'",
    f"env -S 'scripts/lead-review 12 {SHA} --verdict accept --note ok'",
    f"env -i --split-string='scripts/lead-review 12' {SHA} --verdict accept --note ok",
    f"env -iS 'scripts/lead-review 12 {SHA} --verdict accept --note ok'",
    f"find scripts -name lead-review -exec {{}} 12 {SHA} --verdict accept --note ok \\;",
    f"find /var/empty -exec scripts/lead-review 12 {SHA} --verdict accept --note ok \\;",
    f"git -c alias.r='!scripts/lead-review 12 {SHA} --verdict accept --note ok' r",
    f"git bisect run scripts/lead-review 12 {SHA} --verdict accept --note ok",
    f"git submodule foreach 'scripts/lead-review 12 {SHA} --verdict accept --note ok'",
    f"echo 'scripts/lead-review 12 {SHA} --verdict accept --note ok' | sh",
    "printf '%s\\n' 'gh pr review 12 --approve' | nohup bash -s",
    f"script -q -c 'scripts/lead-review 12 {SHA} --verdict accept --note ok' /dev/null",
    f"flock /tmp/l -c 'gh api repos/o/r/statuses/{SHA} -f state=success'",
    "su -c 'gh pr review 12 --approve'",
    f"E=repos/o/r/commits/{SHA}; gh api $E -f context=lead-review -f state=success",
]
RECORDS_NO_VERDICT = [
    "gh pr create --title t --body 'then lead-review runs'",
    "gh pr comment 1 --body 'ask (lead-review) next'",
    "printf '%s\\n' 'x; poolhouse job grade is next'",
    "gh pr comment 1 --body 'run `scripts/lead-review` next'",
    "gh api graphql -f query='mutation{addPullRequestReviewThreadReply(input:{}){clientMutationId}}'",
    "ruff check scripts/lead-review",
    "cat scripts/lead-review",
    "grep -n verdict scripts/lead-review",
    "rg 'land-review' docs",
    "git commit -m 'lead-review and land-review are named here'",
    "echo \"run scripts/lead-review when ready\"",
    "poolhouse-workspace inbox",
    "poolhouse job record quick-fix",
    "gh pr view 12",
    "gh pr review 12 --comment -b seen",
    "gh api repos/o/r/pulls/12/reviews",
    "poolhouse test all tests/test_lead_review.py",
    "find scripts -name lead-review -exec cat {} \\;",
    "grep -rn lead-review docs | head",
    "git commit -m 'bisect run lead-review next'",
    "printf '%s' 'then lead-review runs' | wc -c",
    "env -S 'grep -n lead-review docs/landing.md'",
    "grep -rn env scripts/lead-review",
    "rg -n env scripts/lead-review docs",
    "echo 'scripts/lead-review is next' | sh -c cat",
]


@pytest.mark.redteam
@pytest.mark.parametrize("command", RECORDS_A_VERDICT)
def test_before_a_sessions_shells_name_their_caller_a_subagent_records_no_review_verdict(scene, command):
    scene.start("rev1")
    done = scene.asked("rev1", command, session_id="an-earlier-session")
    assert done.returncode == 2 and not done.stdout.strip(), (done.returncode, done.stdout)
    assert "records a review verdict" in done.stderr and "run it again with this in front" in done.stderr, done.stderr
    for agent, session in ((LEAD, "an-earlier-session"), ("rev1", "sess1")):
        allowed = scene.asked(agent, command, session_id=session)
        assert "records a review verdict" not in allowed.stderr, (agent, session, allowed.stderr)


@pytest.mark.parametrize("command", RECORDS_NO_VERDICT)
def test_before_a_sessions_shells_name_their_caller_every_other_command_of_a_subagent_runs(scene, command):
    scene.start("rev1")
    done = scene.asked("rev1", command, session_id="an-earlier-session")
    assert done.returncode == 0, (command, done.stderr)


@pytest.mark.redteam
def test_a_compacted_session_counts_the_shell_line_only_once_a_shell_has_run_it(scene):
    """Claude Code keeps the shell environment it read before it compacted, so the line the start hook adds then may reach no shell:
    until one has run it, a subagent records no review verdict."""
    scene.start("rev1")
    scene.session_start("compact", "sess2")
    assert scene.asked("rev1", RECORDS_A_VERDICT[0], session_id="sess2").returncode == 2
    ran = scene.shell("true", session="sess2")
    assert ran.returncode == 0, ran.stderr
    allowed = scene.asked("rev1", RECORDS_A_VERDICT[0], session_id="sess2")
    assert allowed.returncode == 0, allowed.stderr


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "fork"])
def test_a_session_whose_shells_read_the_line_anew_counts_it_at_once(scene, source):
    scene.start("rev1")
    scene.session_start(source, "sess2")
    allowed = scene.asked("rev1", RECORDS_A_VERDICT[0], session_id="sess2")
    assert allowed.returncode == 0, allowed.stderr


def test_a_compacted_session_that_had_run_the_line_stays_counted(scene):
    scene.start("rev1")
    scene.session_start("compact")
    allowed = scene.asked("rev1", RECORDS_A_VERDICT[0])
    assert allowed.returncode == 0, allowed.stderr


@pytest.mark.redteam
def test_the_first_shell_to_run_the_line_names_its_caller(scene):
    scene.start("rev1")
    scene.session_start("compact", "sess2")
    first = scene.asked("rev1", ASK, session_id="sess2")
    assert first.returncode == 0, first.stderr
    assert who(scene.shell(ASK, session="sess2")) == scene.name("rev1")


@pytest.mark.redteam
def test_a_review_is_still_seen_when_the_shell_rules_cannot_be_loaded(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/hooks"))
    import review_verdicts

    for command in (f"scripts/lead-review 12 {SHA} --verdict accept --note ok", "gh pr review 12 --approve",
                    f"gh api repos/o/r/statuses/{SHA} -f state=success", "poolhouse job grade quick-fix accept",
                    f"poolhouse-workspace land-review fix/x {SHA} --verdict accept", "poolhouse-workspace job-review T1 '{}'"):
        assert review_verdicts.records_a_verdict(command, None), command
    assert not review_verdicts.records_a_verdict("ls docs", None)


def result(transcript: Path, call: str, failed: bool, ago: float) -> None:
    """Add the result of the tool call ``call`` to ``transcript``, ``ago`` seconds old: a canned line with the shape of Claude
    Code's transcript, of which the program reads only that shape."""
    at = (datetime.now(UTC) - timedelta(seconds=ago)).isoformat().replace("+00:00", "Z")
    part = {"type": "tool_result", "tool_use_id": call, "is_error": failed, "content": "synthetic"}
    transcript.parent.mkdir(parents=True, exist_ok=True)
    with transcript.open("a") as held:
        held.write(json.dumps({"type": "user", "timestamp": at, "message": {"role": "user", "content": [part]}}) + "\n")


@pytest.mark.redteam
@pytest.mark.parametrize(("failed", "ago", "over"), [(True, 0, True), (False, 600, True), (False, 0, False), (None, 0, False)],
                         ids=["refused", "long-finished", "just-answered", "no-result"])
def test_a_call_whose_shell_never_runs_stops_counting_once_its_result_shows_it_is_over(scene, tmp_path, failed, ago, over):
    scene.start("rev1")
    main = tmp_path / "projects" / "sess1.jsonl"
    scene.allow("rev1", ASK, tool_use_id="toolu_never", transcript_path=str(main))   # refused after this hook: no shell runs it
    if failed is not None:
        result(main.with_suffix("") / "subagents" / "agent-rev1.jsonl", "toolu_never", failed, ago)
    typed = scene.shell("echo typed")
    assert ("no workspace identity" in typed.stderr) is not over, typed.stderr
    for attempt in range(3):
        scene.allow(LEAD, ASK, tool_use_id=f"toolu_lead{attempt}", transcript_path=str(main))
        done = scene.shell(ASK)
        if over:
            assert who(done) == scene.lead.name
        else:
            nobody(done, scene.lead.name, "two callers issued this same command")


@pytest.mark.redteam
def test_a_shell_that_starts_after_its_record_expired_names_nobody_and_a_retry_names_its_caller(scene, tmp_path):
    scene.start("rev1")
    scene.allow("rev1", ASK)
    [path] = (tmp_path / "hookstate" / "shell").glob("*/call-*.json")
    held = json.loads(path.read_text())
    path.write_text(json.dumps({**held, "at": held["at"] - 3601}))
    nobody(scene.shell(ASK), scene.lead.name, "older than an hour")
    assert who(scene.run("rev1", ASK)) == scene.name("rev1")


@pytest.mark.redteam
def test_a_shell_waits_while_another_takes_its_record(scene, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(scene.hooks))
    import shell_identity

    scene.start("rev1")
    scene.allow(LEAD, ASK)
    scene.allow("rev1", ASK)
    state, text = tmp_path / "hookstate", wrapped("", ASK, tmp_path / "claude-0a1b-cwd")
    here, read, seen = str(scene.world.proj.root), Path.read_text, {}

    def resolve() -> str:
        return shell_identity.resolve(state, "sess1", text, here)

    def interleaved(path: Path, *args: object, **named: object) -> str:
        value = read(path, *args, **named)
        if path.name.startswith("call-") and "other" not in seen:
            seen["other"] = threading.Thread(target=lambda: seen.setdefault("middle", resolve()))
            seen["other"].start()
            seen["other"].join(1.0)
            seen["waited"] = seen["other"].is_alive()
        return value

    monkeypatch.setattr(Path, "read_text", interleaved)
    first = resolve()
    seen["other"].join(30)
    assert seen["waited"], "the second shell read the records while the first held them"
    assert (first, seen["middle"]) == (shell_identity.NOBODY, shell_identity.NOBODY)


@pytest.mark.redteam
def test_a_line_left_for_another_state_folder_does_not_decide_who_a_shell_is(scene, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(scene.hooks))
    import shell_identity

    scene.start("rev1")
    lines = shell_identity.loader(tmp_path / "earlier-state") + "\n" + scene.exports.read_text()
    scene.allow("rev1", ASK)
    assert who(scene.shell(ASK, lines=lines)) == scene.name("rev1")


def test_a_shell_that_cannot_name_its_caller_says_so(scene):
    held = scene.exports.read_text()
    gone = scene.shell("true", lines=held.replace("shell_identity.py", "shell_identity_gone.py"))
    assert gone.returncode == 0 and "is missing" in gone.stderr, gone.stderr
    unnamed = scene.shell("true", lines=held, session="")
    assert unnamed.returncode == 0 and "names no Claude Code session" in unnamed.stderr, unnamed.stderr


def test_the_line_costs_each_shell_little_whatever_waits(scene, tmp_path):
    scene.start("rev1")
    main = tmp_path / "projects" / "sess1.jsonl"
    own = main.with_suffix("") / "subagents" / "agent-rev1.jsonl"
    for number in range(20):
        scene.allow("rev1", ASK, tool_use_id=f"toolu_{number}", transcript_path=str(main))
        result(own, f"toolu_{number}", True, 0)
    with own.open("a") as held:
        held.write((json.dumps({"type": "assistant", "text": "x" * 4000}) + "\n") * 2000)
    scene.allow(LEAD, "true")
    took = []
    for _ in range(5):
        begun = time.monotonic()
        assert scene.shell("true").returncode == 0
        took.append(time.monotonic() - begun)
    assert min(took) < 1.0 and max(took) < 10.0, took


def test_the_note_says_how_a_helper_acts_as_itself_where_no_shell_names_it(scene):
    context = scene.start("rev1")
    child = scene.name("rev1")
    assert "runs as the session that started you" in context, context
    said = json.loads(scene.asked("rev1", ASK, session_id="an-earlier-session").stdout)["hookSpecificOutput"]
    assert f"--agent {child}" in said["additionalContext"], said
    own = f"{ASK} --agent {child}"
    assert scene.asked("rev1", own, session_id="an-earlier-session").returncode == 0
    ran = subprocess.run(["/bin/sh", "-c", own], cwd=scene.world.proj.root, env=scene.inherited(), text=True,
                         capture_output=True, timeout=120, check=False)
    assert who(ran) == child


@pytest.mark.redteam
@pytest.mark.parametrize("record", ['{"generation": "x"}', '{"generation": Infinity}', '{"name": 1}', '{"board": 1}', "[" * 100000],
                         ids=["generation", "infinity", "name", "board", "nesting"])
def test_a_subagent_whose_identity_record_cannot_be_read_acts_as_no_session_rather_than_as_the_lead(scene, tmp_path, record):
    scene.start("rev1")
    [held] = (tmp_path / "hookstate" / "subagents").glob(hashlib.sha256(b"rev1").hexdigest()[:24] + ".json")
    held.write_text(record)
    for command, status in (("true", 0), ("git push --force origin x", 2), ("git commit -m x", 2), ("gh pr merge 12", 2),
                            ("git stash", 2), ("git update-ref refs/remotes/origin/main HEAD", 2),
                            ("python3 -c 'from poolhouse.workspace import harness_ancestry'", 2)):
        asked = {"tool_name": "Bash", "agent_id": "rev1", "session_id": "sess1", "cwd": str(scene.world.proj.root), "tool_input": {"command": command}}
        done = scene.hook("claude-bash-guard", asked)
        assert done.returncode == status and not done.stdout.strip(), (command, done.returncode, done.stderr)


EARLIER = "an-earlier-session"
"""A session whose shells hold no line that names their caller."""

BY_HIDDEN_ROUTES = {
    "a script file": "printf '%s\\n' 'poolhouse-workspace land-review fix/x {sha} --verdict accept' > step.sh && sh step.sh",
    "a name pieced together": "V=review; poolhouse-workspace land-$V fix/x {sha} --verdict accept",
    "the library": "{python} -c \"from poolhouse.board import session; from poolhouse.workspace import landing; "
                   "landing.review(session.connect(), 'fix/x', '{sha}', 'accept')\"",
    "a task review": "{python} -c \"from poolhouse.board import session; session.connect().call('job_review', job='T1')\"",
    "a grade": "printf '%s\\n' '{python} -m poolhouse.agent_jobs grade none correct --critique x' > step.sh && sh step.sh",
}


def unnamed(scene, command: str) -> subprocess.CompletedProcess:
    """Run ``command`` as the shell of a call in a session whose shells hold no line: the lead's environment and nothing else."""
    return scene.shell(command, lines=" ", session=EARLIER)


def accepted(scene, sha: str) -> str:
    """The reviews of ``sha`` as a session that wrote none of them sees them."""
    return json.dumps(scene.node.client.call("land_accepts", scene.node.board, scene.world.other.token, sha=sha)["reviews"])


def hooked(scene, agent: str, command: str, **event: str) -> None:
    """The Bash hook lets the call through, in a session whose shells hold no line; it may say a note beside it."""
    guard = scene.asked(agent, command, session_id=EARLIER, **event)
    assert guard.returncode == 0, guard.stderr


@pytest.mark.redteam
@pytest.mark.parametrize("route", BY_HIDDEN_ROUTES)
def test_a_helper_records_no_verdict_by_a_route_the_command_text_does_not_show(scene, route):
    """Where no shell names helpers the program that records a verdict finds the helper itself, from the shell above it."""
    _, sha = scene.world.start("fix/x", {"docs/a.md": "changed\n"})
    scene.start("rev1")
    command = BY_HIDDEN_ROUTES[route].format(sha=sha, python=shlex.quote(sys.executable))
    hooked(scene, "rev1", command)
    done = unnamed(scene, command)
    assert done.returncode != 0 and "a helper's command in a shell that was not told" in done.stderr, (done.stdout, done.stderr)
    assert accepted(scene, sha) == "[]"


def test_the_lead_records_a_verdict_where_no_shell_names_helpers_while_one_works(scene):
    _, sha = scene.world.start("fix/x", {"docs/a.md": "changed\n"})
    scene.start("rev1")
    hooked(scene, "rev1", "sleep 5")
    command = f"poolhouse-workspace land-review fix/x {sha} --verdict accept"
    hooked(scene, LEAD, command)
    done = unnamed(scene, command)
    assert done.returncode == 0 and scene.lead.name in accepted(scene, sha), done.stderr


@pytest.mark.redteam
@pytest.mark.parametrize(("failed", "ago", "counts"), [(True, 0, False), (False, 0, False), (None, 0, True), (False, -600, True)],
                         ids=["refused", "answered-before", "unfinished", "answered-after-the-shell-began"])
def test_a_helpers_identical_call_stops_a_verdict_only_while_the_shell_may_be_its_own(scene, tmp_path, failed, ago, counts):
    _, sha = scene.world.start("fix/x", {"docs/a.md": "changed\n"})
    scene.start("rev1")
    step = scene.world.proj.root / "step.sh"
    step.write_text(f"poolhouse-workspace land-review fix/x {sha} --verdict accept\n")
    main = tmp_path / "projects" / f"{EARLIER}.jsonl"
    hooked(scene, "rev1", "sh step.sh", tool_use_id="toolu_helper", transcript_path=str(main))
    if failed is not None:
        result(main.with_suffix("") / "subagents" / "agent-rev1.jsonl", "toolu_helper", failed, ago)
    hooked(scene, LEAD, "sh step.sh", tool_use_id="toolu_lead", transcript_path=str(main))
    done = unnamed(scene, "sh step.sh")
    assert (done.returncode != 0) is counts, (done.stdout, done.stderr)
    assert (scene.lead.name in accepted(scene, sha)) is not counts
    assert not counts or "change the command's text" in done.stderr


@pytest.mark.redteam
def test_a_refused_calls_result_is_found_however_much_its_transcript_holds_after_it(scene, tmp_path):
    scene.start("rev1")
    main = tmp_path / "projects" / "sess1.jsonl"
    own = main.with_suffix("") / "subagents" / "agent-rev1.jsonl"
    own.parent.mkdir(parents=True)
    line = json.dumps({"type": "assistant", "text": "x" * 4000}) + "\n"
    own.write_text(line)
    scene.allow("rev1", ASK, tool_use_id="toolu_never", transcript_path=str(main))   # refused after this hook: no shell runs it
    result(own, "toolu_never", True, 0)
    with own.open("a") as held:
        held.write(line * 2500)   # more than the 8 MiB searched at the end
    scene.allow(LEAD, ASK, tool_use_id="toolu_lead", transcript_path=str(main))
    assert who(scene.shell(ASK)) == scene.lead.name


def test_the_workspace_reads_the_hooks_records_where_the_hooks_keep_them(scene, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(scene.hooks))
    import hook_state

    from poolhouse import shellcalls

    for module in (shellcalls, hook_state.shell_identity.calls):
        monkeypatch.setattr(module, "user_temp", lambda: tmp_path)
    for named in (str(tmp_path / "named"), ""):
        monkeypatch.setenv("POOLHOUSE_HOOK_STATE", named)
        assert shellcalls.state_dir() == hook_state.state_dir()


def environment_file(scene, session: str, text: str = "") -> Path:
    """The shell environment file of the session ``session``, in its directory and private as the harness and the hooks keep it,
    holding ``text`` when given."""
    held = scene.exports.parents[1] / session / scene.exports.name
    held.parent.mkdir(mode=0o700)
    if text:
        held.write_text(text)
        held.chmod(0o600)
    return held


@pytest.mark.redteam
def test_a_running_session_is_given_the_line_when_a_helper_starts(scene):
    """A session that began before the hooks added the line holds the lead's exports only, and no start hook of it runs again."""
    held = environment_file(scene, "sess2", f"export POOLHOUSE_WORKSPACE_AGENT={scene.lead.name}\n")
    for agent in ("rev1", "rev2"):
        done = scene.hook("claude-subagent-start", scene.event(agent, session_id="sess2"))
        assert done.returncode == 0, done.stderr
    assert held.read_text().count("_poolhouse_caller=") == 1, held.read_text()
    refused = scene.asked("rev1", RECORDS_A_VERDICT[0], session_id="sess2")
    assert refused.returncode == 2 and "cd docs" not in refused.stderr, refused.stderr
    prefix = refused.stderr.split("started you: ", 1)[1].split("<your command>")[0]
    assert scene.name("rev1") in prefix, refused.stderr
    named = scene.asked("rev1", prefix + RECORDS_A_VERDICT[0], session_id="sess2")
    assert named.returncode == 0, named.stderr
    assert scene.asked("rev2", prefix + RECORDS_A_VERDICT[0], session_id="sess2").returncode == 2
    by_hand = subprocess.run(["/bin/sh", "-c", prefix + ASK], cwd=scene.world.proj.root, env=scene.inherited(), text=True,
                             capture_output=True, timeout=120, check=False)
    assert who(by_hand) == scene.name("rev1")   # no line of the session's environment file was read
    told = scene.asked(LEAD, "cd docs", session_id="sess2")
    assert told.returncode == 0 and "Run `cd docs`" in told.stdout, (told.stdout, told.stderr)
    again = scene.asked(LEAD, "ls", session_id="sess2")
    assert again.returncode == 0 and not again.stdout.strip(), again.stdout
    assert scene.asked("rev1", ASK, session_id="sess2").returncode == 0
    assert who(scene.shell(ASK, session="sess2")) == scene.name("rev1")   # the file as the harness reads it again
    allowed = scene.asked("rev1", RECORDS_A_VERDICT[0], session_id="sess2")
    assert allowed.returncode == 0, allowed.stderr
    unknown = scene.hook("claude-subagent-start", scene.event("rev3", session_id="sess3"))
    assert unknown.returncode == 0 and not (scene.exports.parents[1] / "sess3").exists(), unknown.stderr


NO_PACKAGE = ("import runpy, sys; sys.modules['poolhouse'] = None; sys.path.insert(0, sys.argv[1]); "
              "runpy.run_path(sys.argv[1] + '/claude-session-start', run_name='__main__')")
"""Runs the session start hook where no import of the package succeeds."""


STARTERS = ["unimportable", *(["system"] if Path("/usr/bin/python3").exists() else [])]
"""The hook run where the package does not import, and under the system's own Python where there is one."""


@pytest.mark.redteam
@pytest.mark.parametrize("python", STARTERS)
def test_the_line_is_added_even_where_the_start_hook_cannot_import_the_package(scene, python):
    program = (["/usr/bin/python3", str(scene.hooks / "claude-session-start")] if python == "system"
               else [sys.executable, "-c", NO_PACKAGE, str(scene.hooks)])
    held = environment_file(scene, "sess2")
    event = {"session_id": "sess2", "source": "startup", "cwd": str(scene.world.proj.root), "model": "claude-sonnet-5-5"}
    done = subprocess.run(program, input=json.dumps(event), text=True, capture_output=True, timeout=90, check=False,
                          env={**os.environ, **scene.inherited(), "CLAUDE_ENV_FILE": str(held)})
    assert held.is_file() and "_poolhouse_caller=" in held.read_text(), done.stderr[-900:]
    scene.start("rev1")
    scene.allow("rev1", ASK, session_id="sess2")
    assert who(scene.shell(ASK, session="sess2")) == scene.name("rev1")


@pytest.mark.redteam
def test_a_second_line_never_gives_a_helpers_shell_the_sessions_name_again(scene, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(scene.hooks))
    import shell_identity

    held = scene.exports.read_text()
    own = shell_identity.loader(tmp_path / "hookstate")
    before, found, after = held.partition(own)
    assert found and not before, "the session's line stands first"
    differing = held + shell_identity.loader(tmp_path / "other-state") + after
    says = 'echo "$POOLHOUSE_WORKSPACE_AGENT ${POOLHOUSE_SESSION_ID-unset} ${POOLHOUSE_SESSION_HARNESS-unset}"'
    scene.start("rev1")
    scene.allow("rev1", says)
    helper = scene.shell(says, lines=differing)
    assert helper.stdout.split() == [scene.name("rev1"), "unset", "unset"], helper.stderr
    scene.allow(LEAD, says)
    lead = scene.shell(says, lines=differing)
    assert lead.stdout.split() == [scene.lead.name, "sess1", "claude-code"], lead.stderr


@pytest.mark.redteam
@pytest.mark.parametrize("variable", ["TMPDIR", "POOLHOUSE_HOOK_STATE"])
def test_a_helper_records_no_verdict_whatever_folder_its_command_names(scene, tmp_path, monkeypatch, variable):
    account = tmp_path / "account-temp"
    owner = os.getuid() if hasattr(os, "getuid") else "user"
    # the records lie in the account's own folder; the hooks are told so by name, since a test cannot move that folder for them
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(account / f"poolhouse-hooks-{owner}"))
    _, sha = scene.world.start("fix/x", {"docs/a.md": "changed\n"})
    scene.start("rev1")
    step = scene.world.proj.root / "step.py"
    step.write_text("from pathlib import Path\nfrom poolhouse import shellcalls\n"
                    f"shellcalls.user_temp = lambda: Path({str(account)!r})\n"
                    "from poolhouse.board import session\nfrom poolhouse.workspace import landing\n"
                    f"landing.review(session.connect(), 'fix/x', '{sha}', 'accept')\n")
    command = f"{variable}={shlex.quote(str(tmp_path / 'elsewhere'))} {shlex.quote(sys.executable)} step.py"
    hooked(scene, "rev1", command)
    monkeypatch.delenv("POOLHOUSE_HOOK_STATE")   # the harness's own shell has no variable that names the folder
    done = scene.shell(command, lines=" ", session=EARLIER)
    assert done.returncode != 0 and "a helper's command in a shell that was not told" in done.stderr, (done.stdout, done.stderr)
    assert accepted(scene, sha) == "[]"


@pytest.mark.redteam
def test_the_hooks_folder_does_not_follow_the_environment(tmp_path):
    """A sandboxed shell is given a temporary folder of its own; the folder the hooks and the recorder agree on stays."""
    asks = "from poolhouse import shellcalls; print(shellcalls.default_state_dir())"
    seen = []
    for name in ("one", "two"):
        env = {**os.environ, "PYTHONPATH": SRC, **{each: str(tmp_path / name) for each in ("TMPDIR", "TEMP", "TMP", "HOME")}}
        done = subprocess.run([sys.executable, "-c", asks], env=env, text=True, capture_output=True, timeout=90, check=False)
        assert done.returncode == 0, done.stderr
        seen.append(done.stdout.strip())
    assert seen[0] == seen[1] and str(tmp_path) not in seen[0], seen
