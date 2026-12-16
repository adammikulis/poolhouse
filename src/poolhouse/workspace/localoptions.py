"""The options of the ``poolhouse-workspace agent`` command, kept light so a parser can be built
without loading the command's own module.

``poolhouse.workspace.cli`` builds every command's parser at import, and a hook runs a workspace
command in a fresh process; the option list therefore sits here, with the two functions that parse
its numbers, and imports only what an option names. The command itself (`poolhouse.workspace.localcli`)
loads when the command runs.
"""

from __future__ import annotations

import argparse
import math

from poolhouse import roles
from poolhouse.command import flag
from poolhouse.workspace import localagent as la, localeffort as le, localmodel

__all__ = ["ACTIONS", "OPTIONS"]

ACTIONS = ("start", "stop", "list", "backlog", "schedule", "supersede-issue", "resume-issue")


def _limit(value: str) -> int | None:
    if value.lower() == "none":
        return None
    amount = int(value)
    if amount <= 0:
        raise argparse.ArgumentTypeError("a limit must be a positive integer or none")
    return amount


def _seconds(value: str) -> float | None:
    if value.lower() == "none":
        return None
    amount = float(value)
    if not math.isfinite(amount) or amount <= 0:
        raise argparse.ArgumentTypeError("task seconds must be positive and finite, or none")
    return amount


OPTIONS = [
    flag("action", choices=ACTIONS, help="start a local model as an agent, stop one, or list them"),
    flag("target", nargs="?", default="", metavar="NAME", help="stop: the agent to stop"),
    flag("--task", default="", help="existing assigned task authorizing worker management"),
    flag("--model", default=localmodel.AUTO, metavar="auto|ID",
         help="auto: the best downloaded Qwen model that fits this machine, or the id "
              "of a downloaded model"),
    flag("--name", default="", help="the agent's workspace name (default: local- and the model's short name)"),
    flag("--role", default="", choices=list(roles.ROLES),
         help="what it may do; coding defaults to plan-and-go, chat to the standard role"),
    flag("--project", default="", metavar="PATH", help="the project folder it works for"),
    flag("--repo", default="", metavar="OWNER/REPO", help="project issue source; defaults to the project's GitHub origin"),
    flag("--issue", type=int, default=0, help="supersede-issue: obsolete repository issue number"),
    flag("--reason", default="", help="supersede-issue: current owner decision superseding the issue"),
    flag("--effort", default=le.DEFAULT, choices=[*le.LEVELS, le.AUTO],
         help="how much the model thinks (off is fastest); auto picks per task; default: %(default)s"),
    flag("--max-effort", default=le.DEFAULT_MAX, choices=list(le.LEVELS),
         help="the most effort the model may give itself with set_effort; default: %(default)s"),
    flag("--max-output-tokens", type=_limit, default=None,
         help="maximum generated tokens per response; default none"),
    flag("--max-rounds", type=_limit, default=None, help="task turns; default none"),
    flag("--max-tool-calls", type=_limit, default=None, help="tool calls per task; default none"),
    flag("--max-model-calls", type=_limit, default=None, help="model calls per task; default none"),
    flag("--max-task-seconds", type=_seconds, default=None, help="task wall time in seconds; default none"),
    flag("--orders-from", default=",".join(la.DEFAULT_ORDERS_FROM), metavar="NAMES",
         help="sessions it takes tasks from besides the person, its starter and any lead (comma list of names)"),
    flag("--profile", default="coding", choices=["chat", "coding"],
         help="coding: durable project task queue; chat: interactive message loop"),
    flag("--harness", default="pi", choices=["pi", "codex", "claude"], help="native coding harness"),
    flag("--ctx", default="", metavar="TOKENS", help="context to serve (profile default), or such as 32k, 128k or 256k"),
    flag("--for", dest="lease_for", default="", metavar="TEXT",
         help="why the model is leased, one line, shown by `poolhouse-serve status|leases|history`"),
    flag("--no-wait", action="store_true", help="return as soon as the agent is started"),
]
