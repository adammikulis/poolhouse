"""A project, a real node with a lead session, and the session, start, stop and Bash hooks run as Claude Code runs them."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from git_world import DEV, World
from node_kit import SRC

from poolhouse.board import session as board_session

ROOT = Path(__file__).resolve().parents[2]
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
