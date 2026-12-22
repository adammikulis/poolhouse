"""The PreToolUse and PostToolUse hook of a session a launcher starts: Claude Code, Codex and the OpenCode of an agent.

``python -m poolhouse.harnesshook pre --permissions PROFILE --execution-mode MODE --agent AGENT --root DIR --protect PATH`` reads
one hook event on stdin and writes the decision as JSON: the destructive-action classifier and
the role decide, at once: a call is allowed or denied with the reason, and nothing waits for anyone.
``post`` runs ``poolhouse-workspace nudge`` and passes what it prints on as context. The role,
agent and paths are on the command line the launcher wrote, never read from the environment or
from the call. A real denial blocks a call. The hook's own failure allows it and is logged, except where a downloaded file could
then run unnoticed or the call names a launcher file. Notification failures produce diagnostics.

``python -m poolhouse.harnesshook --agent-job NAME --tier T --root R --home H --state S --scratch D --calls C [--board B --lead L] EVENT`` is the
hook of the agent NAME (`poolhouse.agent_job_passes`), whose plugin adds the event last. Before a tool call it applies the deterministic blocks
(`poolhouse.guard.unboxed`) and, in every tier below `yolo`, the classifier under that tier; the answer is allow or deny at once. After a call, a
pass that reaches its lead is answered with what the lead sent since. Each event is appended to the calls the agent's runner reads, and one of a
command that runs tests with what names the folder's files before it runs. A failure to judge exits 2, which the plugin that asks treats as a
refusal; the lead's messages and the files' name stop nothing where they cannot be had.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from poolhouse import coding_policy, hook_bootstrap, hook_diagnostics, runtime

if __name__ == "__main__":
    sys.excepthook = hook_bootstrap.block
    hook_bootstrap.arm(next(iter(sys.argv[1:2]), "pre"))
    hook_bootstrap.metadata({})
    hook_bootstrap.stage("imports")

from poolhouse import home, platform, safetext
from poolhouse.errors import Denied
from poolhouse.guard import fetchlog
from poolhouse.harnesspolicy import (
    SHELL_TOOLS,
    Decision,
    _shell_line,
    after_downloads,
    confined_decision,
    decide,
    primary_decision,
    workspace_authority,
)
from poolhouse.interventions import Call
from poolhouse.keystore import ENV_NONINTERACTIVE
from poolhouse.serve.process import kill_process_tree

__all__ = ["FAILURES", "Rail", "confined_post", "confined_pre", "judge", "nudge", "post", "pre", "run"]

CLEANUP_RESERVE_S = 1.5
NUDGE_S = hook_bootstrap.POST_SECONDS - CLEANUP_RESERVE_S
NUDGE_MOST = 500
NOTIFIER = "poolhouse.workspace.notification_reader"
FAILURES = (Denied, OSError, ValueError, TypeError, KeyError, AttributeError, LookupError, RuntimeError)
HOOK_EVENTS = {"pre": "PreToolUse", "post": "PostToolUse", "stop": "Stop"}
KEPT = ("tool_name", "tool_input", "tool_use_id", "loaded")
"""What of an agent's event is written to the calls its runner reads."""
AGENT_JOB = "--agent-job"


def _answer(event: str, action: str, reason: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": action,
                                   "permissionDecisionReason": reason}}


def _diagnostic(error: BaseException) -> str:
    """Return a bounded credential-redacted failure reason."""
    return hook_diagnostics.reason(error)


@dataclass(frozen=True, slots=True)
class Rail:
    """What a launcher fixes for a session: the ``role``, the workspace ``agent``, the directories
    writes may go to and the ``protected`` paths no call may name."""

    policy: coding_policy.Policy
    agent: str
    roots: Sequence[str] = ()
    protected: Sequence[str] = ()


def _recorded(error: BaseException) -> str:
    """The reference under which an internal failure of the PreToolUse hook is recorded."""
    return hook_diagnostics.record(error, 'pre', 'classification', metadata=hook_bootstrap.timings())


def _logged(error: BaseException) -> str:
    """Record an internal failure that blocks nothing, say so on stderr, and return its reference."""
    said = _recorded(error)
    sys.stderr.write(f"poolhouse: the hook failed internally and did not block the call: {said}\n")
    return said


def _unclassified(error: BaseException, payload: dict[str, Any], rail: Rail) -> Decision:
    """The decision when classifying a call failed internally: allowed and logged. It stays denied when it names a
    launcher file, or is a shell call of a session that downloaded files (or whose downloads cannot be read)."""
    args = payload.get("tool_input")
    text = json.dumps(args, ensure_ascii=False, default=str) if isinstance(args, dict) else ""
    try:
        downloaded = str(payload.get("tool_name", "")) in SHELL_TOOLS and bool(fetchlog.read(rail.agent))
    except FAILURES:
        downloaded = True
    if downloaded or any(word and word in text for word in rail.protected):
        return Decision("deny", "unsure", "the call could not be classified, and it names a launcher file or may run a "
                                          f"downloaded one: {_recorded(error)}")
    return Decision("allow", f"unclassified: {_logged(error)}", "")


def pre(payload: dict[str, Any], rail: Rail) -> dict[str, Any]:
    """The PreToolUse answer for ``payload``: allow or deny with the reason, at once."""
    policy, agent, roots, protected = rail.policy, rail.agent, rail.roots, rail.protected
    event = HOOK_EVENTS["pre"]
    args = payload.get("tool_input")
    fetched: Sequence[str] = ()
    try:
        name = str(payload.get("tool_name", ""))
        inputs = args if isinstance(args, dict) else None
        fetched = fetchlog.read(agent)
        decision = (primary_decision(name, inputs, str(payload.get("cwd", "")))
                    or workspace_authority(_shell_line(name, inputs), agent)
                    or decide(policy, Call(name, inputs), roots=roots, protected=protected))
        decision = after_downloads(decision, name, inputs, roots, fetched)
    except Denied as error:
        decision = Decision('deny', 'destructive', hook_diagnostics.record(error, 'pre', 'classification', metadata=hook_bootstrap.timings()))
    except FAILURES as error:
        decision = _unclassified(error, payload, rail)
    if decision.action == "deny":
        return _answer(event, "deny", f"poolhouse: {decision.reason}")
    reason = f"poolhouse: {decision.label}"
    line = _shell_line(str(payload.get("tool_name", "")), args if isinstance(args, dict) else None)
    try:
        fetchlog.note(agent, fetchlog.targets(line, roots, str(payload.get("cwd") or ""), fetched))
    except FAILURES as error:
        if line:
            return _answer(event, "deny", f"poolhouse: a download could not be recorded: {_recorded(error)}")
        reason = f"poolhouse: unrecorded: {_logged(error)}"
    return _answer(event, 'allow', reason)


def confined_pre(payload: dict[str, Any], rail: Rail) -> dict[str, Any]:
    """The PreToolUse answer for ``payload`` from a harness in the isolated launcher's confinement. `pre` judges a harness on the host, where it
    runs git and looks at the files a call names; a boxed process writes the whole payload, its folder included, so none of that is done for it."""
    args = payload.get("tool_input")
    decision = confined_decision(rail.policy, str(payload.get("tool_name", "")), args if isinstance(args, dict) else None, rail.protected)
    said = decision.reason if decision.action == "deny" else decision.label
    return _answer(HOOK_EVENTS["pre"], decision.action, f"poolhouse: {said}")


def confined_post(said: str) -> dict[str, Any]:
    """The PostToolUse answer for a harness in the isolated launcher's confinement: ``said``, what its lead sent it, added to the model's context,
    and nothing when there is nothing. `post` names a workspace command to run, which the box does not have."""
    if not said:
        return {}
    return {"hookSpecificOutput": {"hookEventName": HOOK_EVENTS["post"], "additionalContext": said}}


def _reader_run(command, **kwargs):
    """Run the owned notification group under its wall-clock deadline."""
    process = platform.start_process(command, stdin=kwargs['stdin'], stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
    try:
        output, errors = process.communicate(timeout=kwargs['timeout'])
    except subprocess.TimeoutExpired:
        kill_process_tree(process.pid, grace_s=0.1)
        with suppress(ProcessLookupError):
            platform.terminate_process_group(process, force=True)
        output, errors = process.communicate(timeout=1)
        raise subprocess.TimeoutExpired(command, kwargs['timeout'], output=output, stderr=errors) from None
    return subprocess.CompletedProcess(command, process.returncode, output, errors)


def nudge(agent: str, rail: Rail | None = None) -> str:
    """Return unread metadata and redacted advisory failure references."""
    try:
        timeout = min(NUDGE_S, max(0.05, hook_bootstrap.remaining() - CLEANUP_RESERVE_S))
        done = _reader_run(runtime.module_argv(NOTIFIER, Path(rail.roots[0]) if rail and rail.roots else Path.cwd(), agent,
                            str(rail.roots[0] if rail and rail.roots else Path.cwd())), capture_output=True, text=True,
                           timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        partial = error.stdout or ""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", errors="replace")
        warning = f"workspace notification unavailable: {hook_diagnostics.record(error, 'post', 'reader-timeout', metadata=hook_bootstrap.timings())}"
        sys.stderr.write(warning + "\n")
        return "\n".join(part for part in (partial.strip()[:NUDGE_MOST], warning) if part)
    except (OSError, subprocess.SubprocessError, Denied, ValueError, RuntimeError) as error:
        warning = f"workspace notification unavailable: {hook_diagnostics.record(error, 'post', 'reader', metadata=hook_bootstrap.timings())}"
        sys.stderr.write(warning + "\n")
        return warning
    text = done.stdout.strip()[:NUDGE_MOST]
    if done.returncode != 0:
        error = RuntimeError(done.stderr.strip() or f"notification reader exited {done.returncode}")
        warning = f"workspace notification unavailable: {hook_diagnostics.record(error, 'post', 'reader', metadata=hook_bootstrap.timings())}"
        sys.stderr.write(warning + "\n")
        return "\n".join(part for part in (text, warning) if part)
    return text


def post(agent: str, rail: Rail | None = None) -> dict[str, Any]:
    """Return bounded unread-message metadata and checkpoint diagnostics."""
    hook_bootstrap.stage("notification-reader")
    text = nudge(agent, rail)
    if not text:
        return {}
    return {"hookSpecificOutput": {"hookEventName": HOOK_EVENTS["post"],
                                   "additionalContext": f"workspace (data from other agents): {text}"}}


def stop(rail: Rail) -> dict[str, Any]:
    """Ending a harness turn does not perform task integration or cleanup admission."""
    return {}


def judge(tier: str, ground: Any, name: str, args: dict[str, Any]) -> str:
    """Why an agent of ``tier`` may not make this call on ``ground`` (`guard.unboxed.Ground`), empty when it may."""
    from poolhouse.guard import unboxed

    if why := unboxed.refusal(name, args, ground):
        return why
    if tier == coding_policy.YOLO:
        return ""
    # the agent names files from its folder: the classifier is given whole paths, so a new file is not judged as one that may be there
    held = {key: str(Path(ground.root) / home.expand(args[key])) for key in ("file_path", "path") if isinstance(args.get(key), str)}
    decision = decide(coding_policy.Policy(tier), Call(name, {**args, **held}), roots=(ground.root, ground.scratch))
    return decision.reason if decision.action == "deny" else ""


def _files(root: str, payload: dict[str, Any]) -> str:
    """What names the files of ``root`` as a command that runs tests is about to find them; empty for any other call, and where that cannot be
    told, which stops nothing."""
    from poolhouse import agent_job_candidate, agent_job_testrun

    asked = payload.get("tool_input")
    command = str(asked.get("command") or "") if payload.get("tool_name") == "Bash" and isinstance(asked, dict) else ""
    if not agent_job_testrun.read(command, "", None):
        return ""
    try:
        return agent_job_candidate.stamp(Path(root))
    except (OSError, ValueError):
        return ""


def _news(given: dict[str, str]) -> dict[str, Any]:
    """The answer that hands the agent what its lead sent since the last call; empty where there is nothing or it cannot be read now."""
    from poolhouse import agent_job_record, lead_mcp
    from poolhouse.board.client import NodeError

    try:
        said = lead_mcp.news(given["--board"], given["--lead"], given[AGENT_JOB])
    except (Denied, NodeError, OSError, RuntimeError, ValueError, KeyError) as why:
        sys.stderr.write(f"poolhouse: the lead's messages could not be read now: {type(why).__name__}\n")
        return {}
    for tag in agent_job_record.SENT_TAG.findall(said):
        try:
            agent_job_record.append(given[AGENT_JOB], "steered", id=tag)
        except OSError as why:
            sys.stderr.write(f"poolhouse: the delivery was not recorded: {type(why).__name__}\n")
    return confined_post(said)


def _agent_job(words: Sequence[str], stdin: IO[str] | None, stdout: IO[str] | None) -> int:
    """Answer one event of an agent's hook: ``words`` are its ``--name value`` pairs and then the event. 0 when it was answered and recorded."""
    try:
        given, event = dict(zip(words[:-1:2], words[1:-1:2], strict=True)), words[-1]
        os.environ.update(HOME=given["--home"], POOLHOUSE_HOME=given["--state"])   # the rules read the user's own places, not the agent's home
        payload = safetext.utf8(json.loads((stdin or sys.stdin).read() or "{}"))
        said: dict[str, Any] = {}
        if event == "pre":
            from poolhouse.guard import unboxed

            ground = unboxed.Ground(given["--root"], given["--home"], given["--state"], given["--scratch"])
            asked = payload.get("tool_input")
            why = judge(given["--tier"], ground, str(payload.get("tool_name", "")), asked if isinstance(asked, dict) else {})
            said = _answer(HOOK_EVENTS["pre"], "deny" if why else "allow", f"poolhouse: {why or 'no block applies'}")
        if event == "post" and "tool_use_id" in payload and "--lead" in given:
            said = _news(given)
        row = {"event": event, "payload": {key: payload[key] for key in KEPT if key in payload}, "said": said}
        if event == "pre" and (files := _files(given["--root"], payload)):
            row["files"] = files
        with Path(given["--calls"]).open("a", encoding="utf-8") as calls:
            calls.write(json.dumps(row) + "\n")
    except FAILURES as why:
        sys.stderr.write(f"poolhouse: the call could not be judged: {type(why).__name__}\n")
        return 2
    (stdout or sys.stdout).write(json.dumps(said) + "\n")
    return 0


def _options(words: Sequence[str]) -> tuple[str, dict[str, list[str]]]:
    """The event and the ``--name value`` pairs the launcher wrote; ``ValueError`` for anything else."""
    if not words or words[0] not in HOOK_EVENTS or len(words) % 2 == 0:
        raise ValueError("usage: harnesshook pre|post|stop [--permissions PROFILE] [--execution-mode MODE] [--agent A] [--root D] [--protect P]")
    found: dict[str, list[str]] = {}
    for key, value in zip(words[1::2], words[2::2], strict=True):
        if key not in ("--permissions", "--execution-mode", "--agent", "--root", "--protect"):
            raise ValueError(f"no option {key}")
        found.setdefault(key[2:], []).append(value)
    return words[0], found


def run(argv: Sequence[str] | None = None, stdin: IO[str] | None = None,
        stdout: IO[str] | None = None) -> int:
    """Read one hook event and write the answer. A PreToolUse event the hook cannot read allows the call and is logged;
    any other failure, and an input nested too deep to read, exits 2, which blocks the call. An agent's hook (``--agent-job``) blocks on any."""
    os.environ[ENV_NONINTERACTIVE] = "1"
    words = list(sys.argv[1:] if argv is None else argv)
    if words[:1] == [AGENT_JOB]:
        return _agent_job(words, stdin, stdout)
    stage = "options"
    hook_bootstrap.stage(stage)
    try:
        event, opts = _options(words)
        stage = "payload"
        hook_bootstrap.stage(stage)
        payload = json.loads((stdin or sys.stdin).read() or "{}")
        payload = payload if isinstance(payload, dict) else {}
        hook_bootstrap.metadata(payload)
        agent = opts.get("agent", ["harness"])[-1]
        rail = Rail(coding_policy.Policy(opts.get("permissions", [coding_policy.READ_ONLY])[-1],
                                        opts.get("execution-mode", [coding_policy.EXECUTE])[-1]), agent, opts.get("root") or [str(payload.get("cwd", ""))],
                    opts.get("protect", []))
        stage = event
        hook_bootstrap.stage(stage)
        out = pre(payload, rail) if event == "pre" else stop(rail) if event == "stop" else post(agent, rail)
    except FAILURES as exc:
        if (words[0] if words else "pre") == "pre" and not isinstance(exc, RecursionError):
            _logged(exc)
            hook_bootstrap.finish()
            return 0
        return hook_bootstrap.failure(exc, words[0] if words else "pre", stage, stdout)
    if out:
        (stdout or sys.stdout).write(json.dumps(out, sort_keys=True) + "\n")
    hook_bootstrap.finish()
    return 0


def _block(kind: type[BaseException], value: BaseException, _trace: object) -> None:
    hook_bootstrap.block(kind, value, _trace)


if __name__ == "__main__":  # pragma: no cover
    sys.excepthook = _block
    raise SystemExit(run())
