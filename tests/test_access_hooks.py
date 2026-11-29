"""The hooks the settings wire: the tool guard is wired, the hard forms hold
when POOLHOUSE_GUARD=off and a subagent acts only as itself."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "scripts" / "hooks"
BASH, EDIT = HOOKS / "claude-bash-guard", HOOKS / "claude-edit-guard"
CLEAN = {k: v for k, v in os.environ.items() if k not in ("POOLHOUSE_GUARD", "POOLHOUSE_HOME")}


def hook(script: Path, event: dict, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(script)], input=json.dumps(event), text=True, capture_output=True,
                          env={**CLEAN, **env}, check=False)


def bash(command: str, **env: str) -> subprocess.CompletedProcess:
    return hook(BASH, {"tool_name": "Bash", "cwd": str(ROOT), "tool_input": {"command": command}}, **env)


def guards_of(tool: str) -> set[str]:
    """The guard scripts the settings run before ``tool``."""
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    return {Path(h["command"]).name for entry in settings["hooks"]["PreToolUse"] if re.fullmatch(entry["matcher"], tool)
            for h in entry["hooks"]}


SHELLS = ("Bash", "Monitor")
EDITORS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
OTHERS = ("Read", "Glob", "Grep", "Agent", "Task", "TaskStop", "LSP", "WebFetch", "WebSearch", "SendMessage", "EnterWorktree",
          "ExitWorktree", "Skill", "BashOutput", "mcp__files__write_file", "mcp__claude-in-chrome__navigate",
          "mcp__ide__executeCode", "A_Tool_Added_Next_Year")


def test_every_tool_reaches_a_guard_and_a_tool_that_runs_a_command_reaches_the_shell_guard():
    for tool in SHELLS:
        assert "claude-bash-guard" in guards_of(tool), tool
    for tool in EDITORS:
        assert "claude-edit-guard" in guards_of(tool), tool
    for tool in (*SHELLS, *EDITORS, *OTHERS):
        assert guards_of(tool), f"no guard runs before {tool}"
    for tool in OTHERS:
        assert "claude-tool-guard" in guards_of(tool), tool


HARD = (
    "sed -i s/a/b/ .git/hooks/pre-push",
    "echo x > .git/config",
    "git -c core.hooksPath=/dev/null push origin dev",
    "gh pr merge 12",
    "cat ~/.poolhouse/person/harness-sessions.json",
    "python3 - <<'EOF'\nopen('.git/hooks/pre-push', 'w')\nEOF",
)


def test_the_hard_forms_hold_when_the_guard_is_off():
    for command in HARD:
        assert bash(command, POOLHOUSE_GUARD="off").returncode == 2, command
        assert bash(command).returncode == 2, command


def test_an_ordinary_command_passes_with_the_guard_on_or_off():
    assert bash("git status --short").returncode == 0
    assert bash("git status --short", POOLHOUSE_GUARD="off").returncode == 0


def test_the_edit_guard_keeps_the_hard_paths_when_the_guard_is_off():
    for path in (".git/config", ".git/hooks/pre-push", "scripts/hooks/harness-ancestry"):
        event = {"tool_name": "Write", "cwd": str(ROOT), "tool_input": {"file_path": str(ROOT / path), "content": "x\n"}}
        assert hook(EDIT, event, POOLHOUSE_GUARD="off").returncode == 2, path
    event = {"tool_name": "Write", "cwd": str(ROOT), "tool_input": {"file_path": str(ROOT / "docs" / "x.md"), "content": "x\n"}}
    assert hook(EDIT, event, POOLHOUSE_GUARD="off").returncode == 0


def load_bash_guard():
    loader = importlib.machinery.SourceFileLoader("claude_bash_guard_under_test", str(BASH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


AS_ANOTHER = ("poolhouse-workspace inbox --agent agent-lead01", "POOLHOUSE_WORKSPACE_AGENT=agent-lead01 poolhouse runtime ensure",
              "poolhouse-workspace inbox --token-file /tmp/lead.token")
AS_ITSELF = ("poolhouse-workspace inbox --agent claude-aaaaaa", "poolhouse runtime status")


def test_a_subagent_acts_only_as_itself(monkeypatch, capsys):
    guard = load_bash_guard()
    import subagent_records
    monkeypatch.setattr(subagent_records, "load", lambda *_args, **_kwargs: {"name": "claude-aaaaaa"})
    for command in (*AS_ANOTHER, *AS_ITSELF):
        event = {"tool_name": "Bash", "cwd": str(ROOT), "agent_id": "a1", "tool_input": {"command": command}}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
        blocked = command in AS_ANOTHER
        assert guard.main() == (2 if blocked else 0), command
        assert ("claude-aaaaaa" in capsys.readouterr().err) is blocked, command


TOOLS = HOOKS / "claude-tool-guard"
UNKNOWN = "A_Tool_Added_Next_Year"


def test_a_command_run_by_the_monitor_tool_meets_the_shell_rules():
    for command in HARD:
        asked = {"tool_name": "Monitor", "cwd": str(ROOT), "tool_input": {"command": command, "description": "x", "timeout_ms": 1000}}
        assert hook(BASH, asked).returncode == 2, command
        assert hook(BASH, asked, POOLHOUSE_GUARD="off").returncode == 2, command
    ok = {"tool_name": "Monitor", "cwd": str(ROOT), "tool_input": {"command": "git status --short", "description": "x", "timeout_ms": 1000}}
    assert hook(BASH, ok).returncode == 0
    over_a_socket = {"tool_name": "Monitor", "cwd": str(ROOT), "tool_input": {"ws": {"url": "wss://example.invalid/s"}, "description": "x"}}
    assert hook(BASH, over_a_socket).returncode == 0


def test_a_command_in_a_tool_no_guard_knows_meets_the_shell_rules():
    for command in HARD:
        asked = {"tool_name": UNKNOWN, "cwd": str(ROOT), "tool_input": {"command": command}}
        assert hook(TOOLS, asked).returncode == 2, command
    assert hook(TOOLS, {"tool_name": UNKNOWN, "cwd": str(ROOT), "tool_input": {"command": "git status"}}).returncode == 0
    subagent = {"tool_name": UNKNOWN, "agent_id": "a1", "cwd": str(ROOT), "tool_input": {"command": "git status"}}
    assert hook(TOOLS, subagent).returncode == 2, "a subagent's command in an unknown tool cannot be run as the subagent"


def test_a_subagent_records_no_review_verdict_through_the_workspaces_mcp_tool():
    call = {"tool_name": "mcp__workspace__workspace_task_review", "cwd": str(ROOT), "tool_input": {"id": "T1", "decision": {}}}
    refused = hook(TOOLS, {**call, "agent_id": "a1"})
    assert refused.returncode == 2 and "records a review verdict" in refused.stderr, refused.stderr
    assert hook(TOOLS, call).returncode == 0
    reading = {**call, "tool_name": "mcp__workspace__workspace_task", "agent_id": "a1"}
    assert hook(TOOLS, reading).returncode == 0


def test_a_named_helper_whose_shells_name_it_is_pointed_to_its_own_route_to_a_verdict(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(HOOKS))
    import shell_identity
    import subagent_records

    state = tmp_path / "hooks"
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(state))
    call = {"tool_name": "mcp__workspace__workspace_task_review", "cwd": str(ROOT), "agent_id": "a1", "session_id": "s1",
            "tool_input": {"id": "T1", "decision": {}}}

    def refusal() -> str:
        done = hook(TOOLS, call, POOLHOUSE_HOOK_STATE=str(state))
        assert done.returncode == 2 and "records a review verdict" in done.stderr, done.stderr
        return done.stderr

    subagent_records.save("a1", name="claude-aaaaaa")
    before = refusal()   # its shells would run the command as the session
    assert "Hand the review to the session" in before and "poolhouse-workspace" not in before, before
    shell_identity.mark_installed(state, "s1")
    said = refusal()
    assert "as claude-aaaaaa" in said and "`poolhouse-workspace task-review ID -`" in said and "Hand the review" not in said, said
    subagent_records.save("a1", name="")
    unnamed = refusal()
    assert "Hand the review to the session" in unnamed and "poolhouse-workspace" not in unnamed, unnamed


def test_a_path_in_a_tool_no_guard_knows_is_checked_like_the_read_tool():
    for key in ("filePath", "file_path", "path", "notebook_path"):
        asked = {"tool_name": "LSP", "cwd": str(ROOT), "tool_input": {key: "~/.poolhouse/person/harness-sessions.json", "line": 1}}
        assert hook(TOOLS, asked).returncode == 2, key
    ordinary = {"tool_name": "LSP", "cwd": str(ROOT), "tool_input": {"filePath": str(ROOT / "src" / "poolhouse" / "authority.py")}}
    assert hook(TOOLS, ordinary).returncode == 0


SED = "sed -i s/a/b/ .git/hooks/pre-push"
SHAPES = {
    "cmd": {"cmd": SED},
    "script": {"script": f"set -e\n{SED}\n"},
    "argv": {"argv": ["sed", "-i", "s/a/b/", ".git/hooks/pre-push"]},
    "nested command": {"exec": {"command": SED}},
    "commands": {"commands": ["git status", SED]},
    "a list for command": {"command": ["sed", "-i", "s/a/b/", ".git/hooks/pre-push"]},
    "a list of commands in a list": {"steps": [{"run": SED}]},
}


def test_a_command_in_any_shape_of_input_meets_the_shell_rules():
    for label, given in SHAPES.items():
        assert hook(TOOLS, {"tool_name": UNKNOWN, "cwd": str(ROOT), "tool_input": given}).returncode == 2, label
    assert hook(TOOLS, {"tool_name": UNKNOWN, "cwd": str(ROOT), "tool_input": {"argv": ["git", "status"]}}).returncode == 0


PERSON_RECORD = "~/.poolhouse/person/harness-sessions.json"
PATH_SHAPES = {
    "file-path": {"file-path": PERSON_RECORD},
    "targetPath": {"targetPath": PERSON_RECORD},
    "file_paths": {"file_paths": [PERSON_RECORD]},
    "a list of lists": {"locations": {"paths": [["a.py"], [PERSON_RECORD]]}},
    "source": {"source": PERSON_RECORD},
    "cwd": {"cwd": PERSON_RECORD},
}


def test_a_path_in_any_shape_of_input_is_checked_like_the_read_tool():
    for label, given in PATH_SHAPES.items():
        assert hook(TOOLS, {"tool_name": UNKNOWN, "cwd": str(ROOT), "tool_input": given}).returncode == 2, label
    assert hook(TOOLS, {"tool_name": UNKNOWN, "cwd": str(ROOT), "tool_input": {"file-path": "src/poolhouse/x.py"}}).returncode == 0


def deep(depth: int) -> str:
    return '{"a":' * depth + "1" + "}" * depth


def test_an_input_too_nested_to_read_is_refused_and_not_passed():
    for script, name in ((TOOLS, UNKNOWN), (BASH, "Bash")):
        for depth in (100, 1500):
            text = f'{{"tool_name": "{name}", "cwd": "/", "tool_input": {{"command": "git status", "more": {deep(depth)}}}}}'
            done = subprocess.run([sys.executable, str(script)], input=text, text=True, capture_output=True, env=CLEAN, check=False)
            assert done.returncode == 2 and "nested" in done.stderr, (script.name, depth, done.stderr[-200:])


def test_a_command_the_rules_cannot_read_in_bounded_work_is_refused_and_not_expanded():
    import time
    bomb = 'echo "' + "{a,b}" * 40 + '"'
    began = time.monotonic()
    done = bash(bomb)
    assert done.returncode == 2 and "too" in done.stderr, done.stderr[-300:]
    assert time.monotonic() - began < 10
    assert bash("echo " + "x" * 300_000).returncode == 2


def lines_for(call: tuple[str, str], record: dict, tmp_path: Path, monkeypatch, capsys) -> list[str]:
    """Run the guard on a subagent's ``call`` (tool and command) in a session whose shells name their caller; the lines that call's
    shell then runs. The guard allows the call and prints nothing, so the input stays as written."""
    tool, command = call
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(tmp_path))
    guard = load_bash_guard()
    import shell_identity
    import subagent_records
    monkeypatch.setattr(subagent_records, "load", lambda *_args, **_kwargs: record)
    shell_identity.mark_installed(tmp_path, "s1")
    event = {"tool_name": tool, "cwd": str(ROOT), "agent_id": "a1", "session_id": "s1",
             "tool_input": {"command": command, "description": "x", "timeout_ms": 1000}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert guard.main() == 0
    assert capsys.readouterr().out == ""
    wrapped = f"true && eval '{command}' < /dev/null && pwd -P >| /tmp/claude-0a1b-cwd"
    return shell_identity.resolve(tmp_path, "s1", wrapped, str(ROOT)).split("; ")


def test_a_subagent_command_in_the_monitor_tool_is_given_the_subagent_without_being_changed(tmp_path, monkeypatch, capsys):
    record = {"name": "claude-aaaaaa", "board": "demo"}
    lines = lines_for(("Monitor", "tail -f x"), record, tmp_path, monkeypatch, capsys)
    assert "export POOLHOUSE_WORKSPACE_AGENT=claude-aaaaaa" in lines and "export POOLHOUSE_BOARD=demo" in lines


def test_the_stamp_takes_the_leads_native_session_out_of_a_subagent_s_shell(tmp_path, monkeypatch, capsys):
    lines = lines_for(("Bash", "env"), {"name": "claude-aaaaaa"}, tmp_path, monkeypatch, capsys)
    for name in ("CLAUDE_CODE_SESSION_ID", "POOLHOUSE_SESSION_ID", "POOLHOUSE_SESSION_HARNESS", "CODEX_THREAD_ID"):
        assert f"unset {name}" in lines, name
