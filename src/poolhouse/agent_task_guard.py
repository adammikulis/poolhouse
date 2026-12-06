"""``python -m poolhouse.agent_task_guard OPTIONS EVENT``: an agent's hook, one event on standard input.

Before a tool call it applies the deterministic blocks (`poolhouse.guard.unboxed`) and, in every tier below `yolo`, the classifier under that tier;
the answer is allow or deny at once. After a call, a pass that reaches its lead is answered with what the lead sent since. Each event is appended to
the calls the agent's runner reads, and one of a command that runs tests with what names the folder's files before it runs. A failure to judge
exits 2, which the plugin that asks treats as a refusal; the lead's messages and the files' name stop nothing where they cannot be had.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import IO, Any

from poolhouse import (
    agent_task_candidate,
    agent_task_record,
    agent_task_testrun,
    coding_policy,
    harnesspolicy,
    home,
    lead_mcp,
    safetext,
)
from poolhouse.board.client import NodeError
from poolhouse.errors import Denied
from poolhouse.guard import unboxed
from poolhouse.interventions import Call

__all__ = ["judge", "run"]

KEPT = ("tool_name", "tool_input", "tool_use_id", "loaded")
FAILED = 2


def judge(tier: str, ground: unboxed.Ground, name: str, args: dict[str, Any]) -> str:
    """Why an agent of ``tier`` may not make this call, empty when it may."""
    if why := unboxed.refusal(name, args, ground):
        return why
    if tier == coding_policy.YOLO:
        return ""
    # the agent names files from its folder: the classifier is given whole paths, so a new file is not judged as one that may be there
    held = {key: str(Path(ground.root) / home.expand(args[key])) for key in ("file_path", "path") if isinstance(args.get(key), str)}
    decision = harnesspolicy.decide(coding_policy.Policy(tier), Call(name, {**args, **held}), roots=(ground.root, ground.scratch))
    return decision.reason if decision.action == "deny" else ""


def _files(root: str, payload: dict[str, Any]) -> str:
    """What names the files of ``root`` as a command that runs tests is about to find them; empty for any other call, and where that cannot be
    told, which stops nothing."""
    asked = payload.get("tool_input")
    command = str(asked.get("command") or "") if payload.get("tool_name") == "Bash" and isinstance(asked, dict) else ""
    if not agent_task_testrun.read(command, "", None):
        return ""
    try:
        return agent_task_candidate.stamp(Path(root))
    except (OSError, ValueError):
        return ""


def _news(given: dict[str, str]) -> dict[str, Any]:
    """The answer that hands the agent what its lead sent since the last call; empty where there is nothing or it cannot be read now."""
    try:
        said = lead_mcp.news(given["--board"], given["--lead"], given["--name"])
    except (Denied, NodeError, OSError, RuntimeError, ValueError, KeyError) as why:
        sys.stderr.write(f"poolhouse: the lead's messages could not be read now: {type(why).__name__}\n")
        return {}
    for tag in agent_task_record.SENT_TAG.findall(said):
        try:
            agent_task_record.append(given["--name"], "steered", id=tag)
        except OSError as why:
            sys.stderr.write(f"poolhouse: the delivery was not recorded: {type(why).__name__}\n")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": said}} if said else {}


def run(argv: Sequence[str] | None = None, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> int:
    """Answer one event; 0 when it was answered and recorded."""
    words = list(sys.argv[1:] if argv is None else argv)
    try:
        given, event = dict(zip(words[:-1:2], words[1:-1:2], strict=True)), words[-1]
        os.environ.update(HOME=given["--home"], POOLHOUSE_HOME=given["--state"])   # the rules read the user's own places, not the agent's home
        payload = safetext.utf8(json.loads((stdin or sys.stdin).read() or "{}"))
        said: dict[str, Any] = {}
        if event == "pre":
            ground = unboxed.Ground(given["--root"], given["--home"], given["--state"], given["--scratch"])
            asked = payload.get("tool_input")
            why = judge(given["--tier"], ground, str(payload.get("tool_name", "")), asked if isinstance(asked, dict) else {})
            said = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny" if why else "allow",
                                           "permissionDecisionReason": f"poolhouse: {why or 'no block applies'}"}}
        if event == "post" and "tool_use_id" in payload and "--lead" in given:
            said = _news(given)
        row = {"event": event, "payload": {key: payload[key] for key in KEPT if key in payload}, "said": said}
        if event == "pre" and (files := _files(given["--root"], payload)):
            row["files"] = files
        with Path(given["--calls"]).open("a", encoding="utf-8") as calls:
            calls.write(json.dumps(row) + "\n")
    except (Denied, OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError) as why:
        sys.stderr.write(f"poolhouse: the call could not be judged: {type(why).__name__}\n")
        return FAILED
    (stdout or sys.stdout).write(json.dumps(said) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run())
