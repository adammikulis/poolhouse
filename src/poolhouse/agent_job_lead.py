"""Who leads an agent once its lead has ended: the next main session of the board that looks for what waits for it, whatever its model or
harness. It takes over every run of the board whose lead the node has retired and that still runs or holds work no one has graded: the run's record
names it, the run gets a session under it (`agent_job_record.LED`, which `lead_bridge.Bridge` follows) and it is told in one line. Until then the
run leads itself (`lead_bridge.ON_YOUR_OWN`).
"""

from __future__ import annotations

from dataclasses import replace

from poolhouse import agent_job_record, files
from poolhouse.board.session import Native, Session

__all__ = ["take_over"]


def _waits(name: str) -> bool:
    """Whether run ``name`` still needs a lead: it runs, or it ended with committed work that no one has graded."""
    if agent_job_record.state_of(name)[0] in agent_job_record.LIVE:
        return True
    tree = agent_job_record.held(name, "result.json").get("tree")
    return bool(isinstance(tree, dict) and tree.get("commit")) and not any(each.get("kind") == "grade" for each in agent_job_record.graded(name)["grades"])


def take_over(session: Session) -> list[str]:
    """Make ``session`` the lead of each waiting run of its board whose lead has ended; the names taken. A subagent, the person's session and a job
    runner's session take none."""
    found = [rec for name in agent_job_record.names() if (rec := agent_job_record.load(name)) and rec.board == session.board and rec.lead != session.name and _waits(name)]
    if not found:
        return []
    agents = session.agents(True)
    if not any(a.name == session.name and not (a.parent or a.retired or a.person or a.harness == agent_job_record.SPECS_HARNESS) for a in agents):
        return []
    gone = {a.name for a in agents if a.retired}
    taken = []
    for each in found:
        with agent_job_record.owner_lock(each.name):   # two sessions that look at once: the second reads the first's name
            rec = agent_job_record.load(each.name)
            if rec is None or rec.lead not in gone:
                continue
            identity = agent_job_record.execution_identity(rec.name, {"model": rec.model, "native": rec.native})
            native = Native(identity["model"], identity["harness"] or "unknown", f"{rec.name}/led-by/{session.name}", inherit_model=False)
            made = session.register(native)
            files.write_json(agent_job_record.folder(rec.name) / agent_job_record.LED, {"lead": session.name, "session": made.name})
            agent_job_record.save(replace(rec, lead=session.name, native=[native.model, native.harness, native.id], inherit_model=False))
        asked = [str(e.get("text", "")) for e in agent_job_record.every(rec.name) if e.get("kind") == "unanswered"]
        state = agent_job_record.state_of(rec.name)[0]
        open_said = f"; {len(asked)} open question(s), the last: {' '.join(asked[-1].split())[:200]}" if asked else ""
        child = Session(session.client, session.board, made.token, made.name)
        child.post(session.name, "status", f"you lead agent {rec.name} now ({state}), since {rec.lead} ended{open_said}; "
                   f"see poolhouse job status {rec.name}", subject="agent handed over")
        agent_job_record.append(rec.name, "lead", lead=session.name)
        taken.append(rec.name)
    return taken
