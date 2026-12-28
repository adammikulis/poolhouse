"""The process behind one agent: the model's sessions on the lead's task (the work and its self-check) and the two tools that reach the lead.

``python -m poolhouse.agent_job_run NAME`` is what `poolhouse job start` detaches. It hands the task to `poolhouse.agent_job_passes` (OpenCode on
the folder itself), writes the result, keeps what an agent with a branch of its own changed on it (`agent_job_tree`) and tells the lead on the
board. While it runs it keeps the run's record (`agent_job_recorder`) and tells the lead what goes wrong (`agent_job_notices`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import shutil
import signal
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from poolhouse import (
    agent_job_grade,
    agent_job_notices,
    agent_job_passes,
    agent_job_queue,
    agent_job_record,
    agent_job_recorder,
    agent_job_refusals,
    agent_job_tree,
    harness,
    lead_bridge,
    node_health,
    safetext,
)
from poolhouse.board import credentials
from poolhouse.board.client import Client, NodeError
from poolhouse.board.session import Native, Session
from poolhouse.errors import Denied
from poolhouse.log import say
from poolhouse.workspace import limits, nudge_fence
from poolhouse.workspace.harness_session import HarnessSession

__all__ = ["run"]

def converse(rec: agent_job_record.AgentJob, bridge: lead_bridge.Bridge, mine: HarnessSession) -> harness.Answer:
    """The task on the model, in the tier the lead asked for (`agent_job_passes`)."""
    return agent_job_passes.converse(rec, bridge, mine, say)


def ended(answer: harness.Answer) -> str:
    """The state a run that gave ``answer`` ended in: `rejected` when its self-check did not accept the work. Else a run that edits is `done` only
    when no write of it was refused: `unapplied` when no writing call went through and one was refused, `partial` when some changes were made and
    others were not."""
    if answer.is_error:
        return "failed"
    if answer.review is not None and not answer.review.accepted:
        return "rejected"
    if answer.refused_writes:
        return "partial" if answer.wrote else "unapplied"
    return "done"


def changes(state: str, refused: Sequence[agent_job_refusals.Refused] = (), review: Any = None) -> str:
    """What became of a run's changes, in this process's words, from the writes it was refused and what its self-check came to; empty when there is
    nothing to say."""
    writes = agent_job_refusals.said(refused)
    if state == "rejected":
        return "; ".join(each for each in (review.said(), review.where or "the work is not accepted", writes) if each)
    head = {"unapplied": "nothing was changed in the folder", "partial": "not every change was made in the folder"}.get(state, "")
    return "; ".join(each for each in (head, writes) if each) if writes else ""


def _outcome(answer: harness.Answer | None, why: str, began: float) -> dict[str, Any]:
    spent = answer.spent if answer else harness.Usage()
    found = {"refused_writes": [dataclasses.asdict(each) for each in (answer.refused_writes if answer else ())],
             "review": dataclasses.asdict(answer.review) if answer and answer.review else None}
    return {**found, "text": answer.text if answer else "", "error": why, "turns": spent.turns, "input_tokens": spent.input_tokens,
            "output_tokens": spent.output_tokens, "cache_read_tokens": spent.cache_read_tokens,
            "cache_creation_tokens": spent.cache_creation_tokens, "model_seconds": spent.seconds,
            "seconds": round(time.time() - began, 2), "subtype": spent.subtype,
            "reasoning_tokens": spent.reasoning_tokens, "failed_tool_calls": spent.failed_tool_calls}


def _tell(bridge: lead_bridge.Bridge, state: str, row: dict[str, Any], kind: str = "status") -> None:
    """The lead's notice that the agent ended: the start of the result, and the command that prints all of it. A job's work is a `handoff`, a
    kind the lead's hooks put in front of it at once."""
    said = str(row["text"] or row["error"])
    short = said if len(said) <= nudge_fence.MESSAGE_CHARS // 2 else said[: nudge_fence.MESSAGE_CHARS // 2] + "..."
    review = row.get("review") or {}
    still = "".join(f"open finding: {each['what'][:100]}\n" for each in ([] if review.get("accepted") else review.get("findings", []))[:3])
    of = f" of {review['allowed']}" if review.get("allowed") else ""
    checked = f"self-check accepted in round {review['rounds']}{of}" if review.get("accepted") else still.strip()
    parts = [str(row["error"] if row["text"] else ""), str(row["detail"]), checked, short]   # why and what was not applied first: a cut never drops them
    body = "\n".join(each for each in parts if each)
    waiting = " (review waiting)" if state in ("done", "partial") and (row.get("tree") or {}).get("commit") else ""
    try:
        bridge.post(kind, f"{state}: {body}\nall of it: poolhouse job result {bridge.name}", subject=f"agent {state}{waiting}")
    except ValueError as why:
        say(f"the lead was not told: {why}")


def _end(*_ignored: object) -> None:
    signal.signal(signal.SIGTERM, lambda *_: None)   # asked again while it settles, it finishes: only the group's kill cuts it short
    lead_bridge.STOPPED.set()
    raise SystemExit(143)


def run(name: str) -> int:
    """Run agent ``name`` to its end; the exit status is 0 when it ended `done` (`ended`), 2 for a name with no record and 1 otherwise."""
    rec = agent_job_record.load(name)
    if rec is None:
        say(f"no agent {name}")
        return 2
    signal.signal(signal.SIGTERM, _end)
    node = Client(node_health.default_state())
    lead = Session(node, rec.board, credentials.load(node.state, rec.board, rec.lead), rec.lead)
    mine = HarnessSession(name, board=rec.board, minted=True, base=limits.root(), parent=lead, state=node.state,
                          native=Native(*rec.native, inherit_model=rec.inherit_model))
    bridge = lead_bridge.Bridge(mine.session(), rec.lead, name, lambda state, detail="": agent_job_record.set_phase(name, state, detail))
    began, answer, why, state = time.time(), None, "", "failed"
    record = agent_job_recorder.of(name)
    record.add("run", lead=rec.lead, model=Path(rec.model).name, tier=agent_job_passes.tier(rec), edit=rec.edit, task=rec.task)
    teller = agent_job_notices.Teller(name, lambda about, text: bridge.post("status", text, subject=f"agent notice: {about}"))
    teller.start()
    try:
        agent_job_grade.started(rec)
        with agent_job_queue.turn(rec.model, name, rec.started,   # held through the work, its self-check and its fixes
                                 lambda at: agent_job_record.set_phase(name, "queued", f"position {at} in the queue for the model's slot")):
            answer = converse(rec, bridge, mine)
        state, why = ended(answer), answer.why
    except (KeyboardInterrupt, SystemExit) as stop:
        state, why, answer = "stopped", agent_job_record.stop_why(name), getattr(stop, "answer", None)
    except (Denied, NodeError, OSError, RuntimeError, ValueError, ImportError, LookupError, TypeError, AttributeError, AssertionError,
            ArithmeticError) as error:   # a fault of the runner's own ends the run `failed` and its branch is still settled below: no crash loses work
        why = f"{type(error).__name__}: {error}"
        say(why)
    finally:
        teller.close()
    detail = changes(state, answer.refused_writes if answer else (), answer.review if answer else None)
    row = safetext.utf8({**_outcome(answer, why, began), "detail": detail})   # the model's text reaches the board
    row["phases"] = agent_job_record.graded(name)["run"].get("phases", [])
    row["tool_calls"] = sum(each.get("tool_calls") or 0 for each in row["phases"]) if row["phases"] else None
    if rec.branch:   # whatever it ended in, what it changed is committed to its branch before the worktree goes
        state, said, row["tree"] = agent_job_tree.settled(rec, state)
        row["detail"] = "; ".join(each for each in (said, row["detail"]) if each)
    agent_job_record.save_result(name, row)
    agent_job_grade.ended(name, state, row)
    agent_job_record.end(name, state, why or row["detail"])
    record.add("end", state=state, seconds=row["seconds"], turns=row["turns"],
               detail="\n".join(each for each in (why, row["detail"]) if each))
    say(f"{state}: {row['turns']} turn(s), {row['seconds']}s")
    _tell(bridge, state, row, "handoff" if rec.spec else "status")
    with contextlib.suppress(Denied):   # a run whose lead has ended was retired with it
        mine.revoke()
    if rec.workdir != rec.source and not rec.edit:   # the empty scratch folder of one that only read and had no project
        shutil.rmtree(rec.workdir, ignore_errors=True)
    return 0 if state == "done" else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run(*sys.argv[1:]))
