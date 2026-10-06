"""Authenticated self-resume of saved local chat workers."""

import os
import time
from dataclasses import replace

from ml_stack import jobs, roles, windows_private
from ml_stack.serve.process import started_at
from ml_stack.workspace import (
    localagent,
    localeffort,
    localloop,
    localmodel,
    localprofile,
    localstart,
    project,
    tokens,
)
from ml_stack.workspace.chain import held
from ml_stack.workspace.identity import AGENT, Denied


def _settings(folder, record, *, repair=False):
    for path in (folder, record):
        if os.name == "nt":
            try:
                windows_private.validate(path)
                if repair and tokens.problem(path):
                    windows_private.restrict(path)
            except ValueError as error:
                raise Denied(f"self-resume storage {path.name}: {error}") from error
            if not repair and path.exists():
                continue
        why = tokens.problem(path)
        if why and not (path == record and why.startswith("mode ")):
            raise Denied(f"self-resume requires private owned storage {path.name}: {why}")


def _owned(ws, token, name):
    actor = ws.auth(token)
    if actor.role != AGENT:
        raise Denied("self-resume requires the worker's own agent identity")
    folder = ws.base / "local-agents"
    record = folder / f"{name}.json"
    for path in (ws.base, ws.registry.path, tokens.directory(ws.base)):
        why = tokens.problem(path)
        if why:
            raise Denied(f"self-resume requires private owned storage {path.name}: {why}")
    if tokens.load(ws.base, actor.id) != token:
        raise Denied("self-resume requires the current saved worker credential")
    _settings(folder, record)
    worker = localagent.load(ws, name)
    if worker is None or actor.id != (worker.identity or worker.name):
        raise Denied("self-resume requires the saved worker's own identity")
    if (not worker.project or ws.registry.info(actor.parent or actor.id).get("project") != project.describe(worker.project)):
        raise Denied("self-resume requires the worker's registered project")
    if worker.profile != "chat" or worker.harness != "ml-stack-agent":
        raise Denied("self-resume requires a saved local chat worker; coding needs its authorized task")
    roles.get(worker.role)
    localeffort.valid(worker.effort, allow_auto=True)
    localeffort.valid(worker.max_effort)
    if worker.effort != localeffort.AUTO and localeffort.clamp(worker.effort, worker.max_effort) != worker.effort:
        raise Denied("saved worker effort exceeds its execution limit")
    localloop.caps_of(worker)
    if set(worker.extra.get("task_caps", {})) - set(localloop.Caps.__dataclass_fields__):
        raise ValueError("saved task caps contain unknown limit names")
    localstart._output_tokens(worker.max_output_tokens)
    if type(worker.ctx) is not int or localprofile.parse_ctx(str(worker.ctx)) != worker.ctx:
        raise Denied("saved worker context is invalid")
    _settings(folder, record, repair=True)
    return actor, worker


def resume(ws, token, name, *, spawn=None):
    """Resume the authenticated worker with its saved identity and settings."""
    name = localagent.check_name(name)
    _owned(ws, token, name)
    lock = ws.base / "local-agents" / "start.lock"
    paths = (lock, ws.registry.path.with_name("agents.lock"), lock.parent / f"{name}.log",
             lock.parent / f"{name}.stop", lock.parent / "jobs")
    for path in paths:
        why = tokens.problem(path)
        if why not in {"", "missing"} and not (path not in paths[:2] and why.startswith("mode ")):
            raise Denied(f"self-resume runtime storage is unsafe: {why}")
    with held(lock):
        actor, worker = _owned(ws, token, name)
        if localagent.alive(worker):
            return localstart.Started(name, worker.pid, worker.model_name, worker.role, already=True)
        chosen = localmodel.choose(worker.model, selection=localmodel.Selection(context=worker.ctx))
        if not chosen.ok:
            raise localstart.Unavailable(chosen.problem, chosen.hint)
        problem, hint = localprofile.admit(chosen.ref or chosen.name, worker.ctx)
        if problem:
            raise localstart.Unavailable(problem, hint)
        with held(ws.registry.path.with_name("agents.lock")):
            actor, worker = _owned(ws, token, name)
            localagent.stop_file(ws, name).unlink(missing_ok=True)
            job = (spawn or jobs.detach)(localstart.LOOP, [name], log=localagent.log_file(ws, name),
                                        kind=name, home=ws.base / "local-agents" / "jobs")
            localagent.save(ws, replace(worker, pid=job.pid, started=time.time(),
                                       process_started=started_at(job.pid) or 0.0, log=str(job.log)))
        ws.audit("local-agent.resume", actor.id, agent=name)
        return localstart.Started(name, job.pid, worker.model_name, worker.role)
