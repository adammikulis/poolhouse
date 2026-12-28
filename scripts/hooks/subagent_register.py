"""Give a subagent its own name on the board: the one registration both its start hook and the Bash hook make.

The start hook can fail to (the board's node is being replaced, the command line is slow on a loaded machine, the harness cancels
the hook), so the Bash hook runs this file at the subagent's next command that acts as a session, with that command's event on
standard input. The registration is made with the identity of whoever started the subagent and is idempotent: the board knows the
subagent by its agent id, so asking again answers the same name.
"""

from __future__ import annotations

from pathlib import Path

import child_watch
import find_python
import subagent_records
import workspace_hook

ALIASES = {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5", "haiku": "claude-haiku-5-5",
           "fable": "claude-fable-5-1"}

REGISTER_S = 180.0
"""How long `poolhouse-workspace spawn` may take: starting the command line alone has taken over 30 s on a loaded machine, and a
registration given up on leaves the subagent with no name. Claude Code gives a command hook 600 s."""


def definition_model(event: dict) -> str:
    """The model id an agent definition's `model:` names, or an empty string when it inherits."""
    kind = str(event.get("agent_type") or "")
    root = Path(event.get("cwd") or ".")
    for path in (root / ".claude" / "agents" / f"{kind}.md", Path.home() / ".claude" / "agents" / f"{kind}.md"):
        try:
            head = path.read_text().split("---")[1]
        except (OSError, IndexError):
            continue
        for line in head.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "model":
                value = value.strip()
                return ALIASES.get(value, value if value.startswith("claude-") else "")
    return ""


def asked(event: dict, parent: dict, stage: str) -> tuple[dict, str]:
    """Ask the board to register this subagent as a child of whoever started it; (answer, "") or ({}, why not)."""
    agent = str(event.get("agent_id") or "")
    if not agent:
        reason = "the event has no agent_id"
        workspace_hook.warning(stage, f"{reason}; the subagent cannot be given its own name")
        return {}, reason
    command = ["poolhouse-workspace", "spawn", "--session", subagent_records.native_key(agent), "--harness", "claude-code",
               "--json"]
    model = definition_model(event)
    if model:
        command += ["--model", model]
    done = workspace_hook.attempt(command, stage, environment=parent, timeout=REGISTER_S)
    if done is None:
        return {}, "the board did not answer"
    if done.returncode:
        reason = " ".join((done.stderr or done.stdout or "no reason given").split())[:300]
        workspace_hook.warning(stage, f"command exited {done.returncode}: {reason}")
        return {}, reason
    import json
    try:
        return json.loads(done.stdout), ""
    except ValueError:
        return {}, "the board's answer was not JSON"


def register(event: dict, parent: dict, stage: str) -> tuple[dict, str]:
    """Register the subagent, keep its name for its later hooks and subscribe the session that started it to it."""
    made, why = asked(event, parent, stage)
    if made:
        subagent_records.save(str(event["agent_id"]), name=made["id"], parent=made["parent"], board=made.get("board", ""),
                              model=made.get("model", ""))
        child_watch.follow(event, parent, made["id"])
    return made, why


def main() -> int:
    """Register the subagent of the tool call event on standard input, where this checkout's project has a board."""
    find_python.ensure("PreToolUse")
    event = workspace_hook.event("PreToolUse")
    if event is None:
        return 0
    parent = workspace_hook.parent_environment(event, "PreToolUse")
    if parent is not None:
        register(event, parent, "PreToolUse")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
