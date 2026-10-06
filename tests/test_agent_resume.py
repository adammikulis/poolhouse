"""Saved chat workers resume only under their own current identity."""

import argparse
import os
import subprocess
import sys
from dataclasses import asdict, replace

import pytest

from ml_stack import jobs, windows_private
from ml_stack.workspace import localagent, localcli, localresume, localstart, project, tokens
from ml_stack.workspace.identity import AGENT, Denied
from ml_stack.workspace.service import Workspace


@pytest.fixture
def saved(tmp_path, monkeypatch):
    ws = Workspace(tmp_path / "workspace")
    tokens.prepare(ws.base)
    token = ws.registry._add("setup", "saved-worker", AGENT, 0)
    tokens.store(ws.base, "saved-worker", token)
    root = tmp_path / "project"
    root.mkdir()
    rows = ws.registry._load()
    rows["saved-worker"]["project"] = project.describe(str(root))
    ws.registry._save(rows)
    worker = localagent.Agent("saved-worker", "saved-model", identity="saved-worker",
        model_name="saved-model", role="read-only", ctx=131072, effort="off", max_effort="low",
        project=str(root), orders_from=("codex",), max_output_tokens=4321,
        extra={"task_caps": {"rounds": 2, "calls": 3, "steps": 4, "seconds": 30}})
    localagent.save(ws, worker)
    monkeypatch.setattr(localresume.localmodel, "choose", lambda model, **kw:
        localresume.localmodel.Pick(ref=model, name=model))
    monkeypatch.setattr(localresume.localprofile, "admit", lambda *a: ("", ""))
    return ws, token, worker


def test_resume_stopped_legacy_worker_preserves_identity_and_settings(saved):
    ws, token, worker = saved
    before = ws.registry.path.read_bytes()
    children = []
    def spawn(module, argv, **kwargs):
        assert module == localstart.LOOP and argv == [worker.name]
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        children.append(child)
        return jobs.Detached(child.pid, kwargs["log"], (), "fixture-start")
    try:
        result = localresume.resume(ws, token, worker.name, spawn=spawn)
        assert result.pid == children[0].pid and not result.already
        resumed = asdict(localagent.load(ws, worker.name))
        original = asdict(worker)
        for key in ("pid", "process_started", "started", "log"):
            resumed.pop(key)
            original.pop(key)
        assert resumed == original
        assert ws.registry.path.read_bytes() == before
        assert tokens.load(ws.base, worker.identity) == token
        if os.name == "nt":
            assert windows_private.problem(ws.base / "local-agents") == ""
        again = localresume.resume(ws, token, worker.name, spawn=lambda *a, **k: pytest.fail("second process"))
        assert again.already and again.pid == result.pid
    finally:
        for child in children:
            child.terminate()
            child.wait(timeout=10)


@pytest.mark.parametrize("failure", ["foreign", "role", "revoked", "expired", "replay", "project", "coding", "unsafe"])
@pytest.mark.redteam
def test_resume_refuses_invalid_authority_before_process_changes(saved, failure, monkeypatch):
    ws, token, worker = saved
    rows = ws.registry._load()
    if failure == "foreign":
        token = ws.registry._add("setup", "foreign-worker", AGENT, 0)
        tokens.store(ws.base, "foreign-worker", token)
    elif failure == "role":
        rows[worker.identity]["role"] = "human"
        ws.registry._save(rows)
    elif failure == "revoked":
        rows[worker.identity]["revoked"] = True
        ws.registry._save(rows)
    elif failure == "expired":
        rows[worker.identity]["expires"] = 1
        ws.registry._save(rows)
    elif failure == "replay":
        token = f"{tokens.PREFIX}{worker.identity}.old-secret"
    elif failure == "project":
        rows[worker.identity]["project"] = {"key": "different", "name": "different"}
        ws.registry._save(rows)
    elif failure == "coding":
        localagent.save(ws, replace(worker, profile="coding", harness="pi"))
    else:
        original = tokens.problem
        monkeypatch.setattr(tokens, "problem", lambda path: "belongs to another user"
                            if path == ws.base else original(path))
    record = ws.base / "local-agents" / f"{worker.name}.json"
    before = record.read_bytes()
    monkeypatch.setattr(localagent, "folder", lambda *a: pytest.fail("mutation before authority proof"))
    with pytest.raises(Denied):
        localresume.resume(ws, token, worker.name, spawn=lambda *a, **k: pytest.fail("unauthorized process"))
    assert record.read_bytes() == before


@pytest.mark.redteam
@pytest.mark.parametrize("caps", [{"calls": 3, "typo_seconds": 1}, {"seconds": True},
                                  {"calls": -1}, {"seconds": float("nan")}, ["calls"]])
def test_malformed_saved_caps_refuse_before_permission_repair_or_spawn(saved, monkeypatch, caps):
    ws, token, worker = saved
    localagent.save(ws, replace(worker, extra={"task_caps": caps}))
    record = ws.base / "local-agents" / f"{worker.name}.json"
    before = record.read_bytes()
    monkeypatch.setattr(windows_private, "restrict", lambda *a: pytest.fail("repaired unsafe settings"))
    with pytest.raises(ValueError, match="saved task caps"):
        localresume.resume(ws, token, worker.name, spawn=lambda *a, **k: pytest.fail("unsafe process"))
    assert record.read_bytes() == before


def test_cli_resume_uses_current_saved_token_without_person_credentials(saved, monkeypatch):
    ws, token, worker = saved
    parser = argparse.ArgumentParser()
    for option in localcli.OPTIONS:
        option.add_to(parser)
    args = parser.parse_args(["resume", worker.name, "--no-wait"])
    args.agent = worker.identity
    read = tokens.read_file
    monkeypatch.setattr(tokens, "read_file", lambda path:
        pytest.fail("person credential") if path.name == tokens.OWNER_FILE else read(path))
    monkeypatch.setattr(localresume, "resume", lambda workspace, own, name:
        localstart.Started(name, 123, worker.model_name, worker.role) if workspace is ws and own == token
        else pytest.fail("wrong identity"))
    assert localcli.run(args, ws) == 0
    args.model = "override"
    with pytest.raises(ValueError, match="saved settings"):
        localcli.run(args, ws)
