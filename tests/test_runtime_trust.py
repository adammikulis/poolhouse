"""Which commits a runtime deploy accepts, the audit it leaves and the environment it ignores, against real git repositories and child processes."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from node_kit import WorkspaceNode, read_terminal

from poolhouse import (
    keystore,
    node_binary as node_binary_module,
    node_supervise,
    runtime,
    runtime_deploy,
    runtime_git,
    runtime_source,
    runtime_store,
    runtime_trust,
)
from poolhouse.activity import writer
from poolhouse.activity.schema import Entry
from poolhouse.board import client, place
from tests.kit.git_helpers import git

pytest_plugins = ["node_kit"]

pty = importlib.import_module("pty") if sys.platform != "win32" else None
ROOT = Path(__file__).resolve().parent
SRC = str(ROOT.parent / "src")
GIT_IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}


def commit(repo, name, text="x"):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", name, identity=GIT_IDENTITY)
    git(repo, "commit", "-q", "-m", f"chore: {name}", identity=GIT_IDENTITY)
    return git(repo, "rev-parse", "HEAD", identity=GIT_IDENTITY, output=True)


class World:
    def __init__(self, tmp_path: Path, monkeypatch, node) -> None:
        self.tmp = tmp_path
        self.node, self.started, self._lead = node, False, None
        self._monkeypatch = monkeypatch
        self.home = node.state.parent
        self.user = self.home.parent
        self.keyring = tmp_path / "keyring.json"
        for name in ("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE", "POOLHOUSE_WORKSPACE_AGENT", "POOLHOUSE_BOARD"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("POOLHOUSE_HOME", str(self.home))
        monkeypatch.setenv("POOLHOUSE_TEST_KEYRING", str(self.keyring))
        monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "onboard_support.FileKeyring")
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "dev")
        commit(self.repo, "src/poolhouse/__init__.py", "")
        self.base = commit(self.repo, "packaging/runtime-floor", "2\n")
        self.tip = commit(self.repo, "later.txt")
        git(self.repo, "checkout", "-q", "-b", "evil", self.base)
        self.evil = commit(self.repo, "packaging/runtime-floor", "99\n")
        git(self.repo, "checkout", "-q", "dev")
        git(self.repo, "update-ref", "refs/remotes/origin/dev", self.tip)
        runtime_deploy.prepare_root()
        runtime_store.write_state({"checkout": str(self.repo)})

    @property
    def lead(self):
        if not self.started:
            self._monkeypatch.setenv("PYTHONPATH", os.pathsep.join([SRC, str(ROOT)]))
            self.node.start()
            self.started = True
            self.node.board = place.resolve(self.node.client, self.repo)
            self._monkeypatch.setenv("POOLHOUSE_BOARD", self.node.board)
            self._lead = self.node.member("runtime-owner")
        return self._lead

    def env(self, **extra) -> dict:
        env = {key: value for key, value in os.environ.items()
               if key not in ("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE", "PYTEST_CURRENT_TEST", "POOLHOUSE_AUTHORITY_FLOOR")}
        return {**env, "PYTHONPATH": os.pathsep.join([SRC, str(ROOT)]), "POOLHOUSE_HOME": str(self.home), "HOME": str(self.user),
                "PYTHON_KEYRING_BACKEND": "onboard_support.FileKeyring",
                "POOLHOUSE_TEST_KEYRING": str(self.keyring), "PIP_NO_INDEX": "1", **extra}

    def cli(self, *argv: str, agent: bool = True, **extra) -> subprocess.CompletedProcess:
        marked = ({"CLAUDECODE": "1", **({"POOLHOUSE_WORKSPACE_AGENT": self.lead.name}
                                       if argv[0] != "status" else {})} if agent else {})
        env = self.env(**{**marked, **extra})
        return subprocess.run([sys.executable, "-m", "poolhouse.runtime_cli", *argv], capture_output=True,
                              text=True, timeout=120, env=env, stdin=subprocess.DEVNULL)

    def audited(self) -> list[Entry]:
        with writer._LOCK:
            writer._LOGS.clear()
        return [e for e in writer.log().entries() if isinstance(e, Entry) and e.kind == "runtime.deploy"]


@pytest.fixture
def world(tmp_path, monkeypatch, node_binary):
    import keyring
    from onboard_support import FileKeyring
    with tempfile.TemporaryDirectory(prefix="u", dir="/tmp" if os.name == "posix" else None) as user:
        state = Path(user).resolve() / ".poolhouse" / "node"
        state.parent.mkdir(mode=0o700)
        state.mkdir(mode=0o700)
        node_supervise.point(state, node_binary, node_binary_module.sha256(node_binary))
        made = World(tmp_path, monkeypatch, WorkspaceNode(state, client.Client(state), node_binary))
        before = keyring.get_keyring()
        keyring.set_keyring(FileKeyring())
        try:
            keystore.default().provision()
            yield made
        finally:
            if made.started:
                made.node.stop()
            keyring.set_keyring(before)


def test_an_agent_cannot_deploy_a_commit_that_is_not_on_the_development_branch(world):
    done = world.cli("ensure", "--ref", world.evil)
    assert done.returncode == 1 and "not on the development branch" in done.stderr
    assert not (runtime.directory() / world.evil).exists() and not (runtime.directory() / "selected.json").exists()


def test_a_refused_deploy_leaves_an_audit_record(world):
    world.cli("ensure", "--ref", world.evil, "--agent", world.lead.name)
    [entry] = world.audited()
    assert (entry.subject, entry.outcome, entry.meta["command"]) == (world.evil[:12] if False else world.evil, "refused", "ensure")
    assert entry.meta["agent"] == world.lead.name and entry.meta["person"] is False and entry.meta["caller"] == "agent"
    assert "development branch" in entry.meta["detail"] and entry.actor == f"agent:{world.lead.name}"


def test_an_agent_child_never_makes_the_master_key_for_its_audit(world):
    world.keyring.unlink()
    done = world.cli("ensure", "--ref", world.evil, "--agent", world.lead.name)
    assert done.returncode == 1 and "not on the development branch" in done.stderr
    assert not world.keyring.exists(), "an agent-marked process made the encryption key itself"


def test_a_commit_before_the_tip_is_admitted_and_one_beside_it_is_not(world):
    runtime_deploy.admit(world.repo, world.tip)
    runtime_deploy.admit(world.repo, world.base)
    with pytest.raises(runtime_deploy.DeployError, match="development branch"):
        runtime_deploy.admit(world.repo, world.evil)
    runtime_deploy.admit(world.repo, world.evil, allow_unmerged=True)  # a process no agent started, with no terminal: nothing is asked


def test_the_floor_comes_from_the_development_tip_never_from_the_deployed_commit(world):
    assert runtime_trust.floor(world.repo) == 2
    done = world.cli("status", "--json")
    assert done.returncode == 0 and json.loads(done.stdout)["floor"] == 2


def test_a_worktree_is_only_a_source_of_objects(world):
    other = world.tmp / "worktree"
    git(world.repo, "worktree", "add", "-q", "-b", "side", str(other), world.base, identity=GIT_IDENTITY)
    assert runtime_git.main_worktree(other) == world.repo.resolve()
    done = world.cli("status", "--json", "--checkout", str(other))
    record = json.loads(done.stdout)
    assert done.returncode == 0 and record["wanted"] == world.tip and record["floor"] == 2


def test_an_agent_cannot_name_another_repository(world):
    clone = world.tmp / "clone"
    subprocess.run(["git", "clone", "-q", str(world.repo), str(clone)], check=True, capture_output=True)
    done = world.cli("ensure", "--checkout", str(clone))
    assert done.returncode == 1 and "recorded repository" in done.stderr
    assert not (runtime.directory() / world.tip).exists()


def test_the_first_repository_named_on_a_machine_with_none_is_the_source_for_any_process(world, monkeypatch):
    (runtime.directory() / runtime_store.STATE).unlink()
    assert runtime_trust.primary_for(world.repo) == world.repo.resolve()
    monkeypatch.setenv("CLAUDECODE", "1")
    assert runtime_trust.primary_for(world.repo) == world.repo.resolve(), "a marked process records it too: nothing here waits for a delegation"


def test_a_helper_agent_naming_the_first_repository_is_stopped_by_admission_alone(world):
    (runtime.directory() / runtime_store.STATE).unlink()
    done = world.cli("ensure", "--checkout", str(world.repo), "--ref", world.evil, POOLHOUSE_WORKSPACE_AGENT="lead/helper")
    assert done.returncode == 1 and "not on the development branch" in done.stderr
    assert "helper" not in done.stderr and not (runtime.directory() / world.evil).exists()


def test_a_helper_agent_cannot_record_the_first_repository(world):
    helper = world.node.member("runtime-helper", parent=world.lead)
    (runtime.directory() / runtime_store.STATE).unlink()
    done = world.cli("ensure", "--checkout", str(world.repo), POOLHOUSE_WORKSPACE_AGENT=helper.name)
    assert done.returncode != 0 and "starts no runtime deploy" in done.stderr, done.stderr
    assert not runtime_store.read_state().get("checkout") and not (runtime.directory() / world.tip).exists(), "no repository was recorded and nothing was built"


def test_no_process_an_agent_started_moves_a_recorded_repository(world, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    clone = world.tmp / "clone"
    subprocess.run(["git", "clone", "-q", str(world.repo), str(clone)], check=True, capture_output=True)
    with pytest.raises(runtime_deploy.DeployError, match="recorded repository"):
        runtime_trust.primary_for(clone)


@pytest.mark.parametrize(("env", "who"), [({"CLAUDECODE": "1"}, "agent"), ({"POOLHOUSE_AGENT": "1"}, "agent"),
                                          ({"POOLHOUSE_NONINTERACTIVE": "1"}, "unattended"), ({}, "unattended")])
def test_the_caller_is_told_from_the_markers_and_the_terminal(world, monkeypatch, env, who):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert runtime_trust.caller() == who


def test_background_ensure_of_the_tip_needs_no_agent_identity(world):
    runtime_deploy.prepare_root()
    lock = runtime.directory() / "deploy.lock"
    from poolhouse.lock import only_one
    with only_one(lock, note="busy"):
        done = world.cli("ensure", "--background", agent=False)
    assert done.returncode == 0 and "already running" in done.stdout
    assert [e.outcome for e in world.audited()] == ["building"]


def test_unmerged_deploys_are_refused_to_an_agent_even_at_a_terminal(world):
    master, slave = pty.openpty()
    child = subprocess.Popen([sys.executable, "-m", "poolhouse.runtime_cli", "ensure", "--ref", world.evil, "--allow-unmerged"],
                             env=world.env(CLAUDECODE="1", POOLHOUSE_WORKSPACE_AGENT=world.lead.name), stdin=slave, stdout=slave, stderr=slave, close_fds=True)
    os.close(slave)
    assert child.wait(timeout=60) != 0
    os.close(master)
    assert not (runtime.directory() / world.evil).exists()


def test_an_agent_started_process_ignores_the_variables_that_move_the_state_root(world):
    other = world.tmp / "elsewhere"
    done = world.cli("status", "--json", POOLHOUSE_HOME=str(other))
    assert done.returncode == 0 and "ignoring POOLHOUSE_HOME" in done.stderr
    assert not other.exists() and json.loads(done.stdout)["wanted"] == world.tip


def test_a_person_process_keeps_the_variables(world):
    other = world.tmp / "elsewhere"
    done = world.cli("status", "--json", agent=False, POOLHOUSE_HOME=str(other))
    assert "ignoring" not in done.stderr
    assert done.returncode == 1 and "no source checkout recorded" in done.stderr


def test_a_process_no_agent_started_deploys_an_unmerged_commit_and_is_asked_nothing(world):
    master, slave = pty.openpty()
    child = subprocess.Popen([sys.executable, "-m", "poolhouse.runtime_cli", "ensure", "--ref", world.evil, "--allow-unmerged",
                              "--timeout", "30"], env=world.env(), stdin=slave, stdout=slave, stderr=slave, close_fds=True)
    heard = read_terminal(master, child, 120)
    os.close(slave)
    os.close(master)
    assert world.evil[:7].encode() in heard, heard
    assert b"type " not in heard and b"not on the development branch" not in heard
    [entry] = world.audited()
    assert entry.subject == world.evil and entry.outcome != "refused" and entry.meta["person"] is True and entry.meta["caller"] == "person"


def test_a_checkout_path_with_shell_punctuation_reaches_git_as_one_argument(world):
    hostile = world.tmp / "w; touch pwn; $(touch pwn) `touch pwn`"
    git(world.repo, "worktree", "add", "-q", "-b", "odd", str(hostile), world.base, identity=GIT_IDENTITY)
    for argv in (("status", "--json"), ("ensure", "--ref", world.evil)):
        done = world.cli(*argv, "--checkout", str(hostile))
        assert "pwn" not in done.stdout.replace(str(hostile), "")
    assert not list(world.tmp.rglob("pwn")) and not (hostile / "pwn").exists()


@pytest.mark.parametrize("ref", ["--output=pwn", "-h", "dev; touch pwn", "$(touch pwn)", "`touch pwn`", "dev\ntouch pwn"])
def test_a_ref_that_is_an_option_or_a_command_names_no_commit(world, ref):
    done = world.cli("ensure", f"--ref={ref}")
    assert done.returncode == 1 and not list(world.tmp.rglob("pwn"))
    assert not (runtime.directory() / "selected.json").exists()


def test_a_forged_state_root_naming_a_hostile_clone_is_ignored_by_an_agent(world):
    clone = world.tmp / "clone"
    subprocess.run(["git", "clone", "-q", str(world.repo), str(clone)], check=True, capture_output=True)
    forged = world.tmp / "forged" / "runtimes"
    forged.mkdir(parents=True)
    (world.tmp / "forged").joinpath("marker").write_text("x")
    done = world.cli("ensure", "--checkout", str(clone), POOLHOUSE_HOME=str(world.tmp / "forged"))
    assert done.returncode == 1 and "ignoring POOLHOUSE_HOME" in done.stderr and "recorded repository" in done.stderr
    assert sorted(p.name for p in (world.tmp / "forged").iterdir()) == ["marker", "runtimes"]


def test_inherited_git_context_cannot_select_an_integration_commit(world, monkeypatch):
    integration = world.tmp / "integration"
    git(world.repo, "worktree", "add", "--detach", str(integration), world.evil, identity=GIT_IDENTITY)
    gitdir = integration.joinpath(".git").read_text().strip().split(": ", 1)[1]
    monkeypatch.setenv("GIT_DIR", gitdir)
    monkeypatch.setenv("GIT_WORK_TREE", str(integration))
    monkeypatch.setenv("GIT_INDEX_FILE", str(integration / "foreign-index"))
    assert runtime_trust.tip(world.repo) == world.tip
    assert runtime_deploy.resolve_commit(world.repo) == world.tip
    assert runtime_trust.floor(world.repo) == 2


def test_normal_source_must_be_published_on_origin(world):
    unpublished = commit(world.repo, "unpublished.txt")
    with pytest.raises(runtime_deploy.DeployError, match="published at origin"):
        runtime_deploy.admit(world.repo, unpublished)
    git(world.repo, "update-ref", "-d", "refs/remotes/origin/dev", identity=GIT_IDENTITY)
    with pytest.raises(runtime_deploy.DeployError):
        runtime_deploy.admit(world.repo, world.base)


def test_integration_checkout_cannot_supply_runtime_admission(world):
    integration = world.tmp / "integration"
    git(world.repo, "worktree", "add", "--detach", str(integration), world.tip, identity=GIT_IDENTITY)
    with pytest.raises(runtime_deploy.DeployError, match="primary source checkout"):
        runtime_deploy.admit(integration, world.tip)


def test_unmerged_boolean_never_bypasses_agent_review(world, monkeypatch):
    monkeypatch.setattr(runtime_source.caller, "marked", lambda: True)
    with pytest.raises(runtime_deploy.DeployError, match="exact reviewed runtime approval"):
        runtime_deploy.admit(world.repo, world.evil, allow_unmerged=True)
    monkeypatch.setattr(runtime_source.caller, "marked", lambda: False)
    runtime_deploy.admit(world.repo, world.evil, allow_unmerged=True)


@pytest.mark.parametrize("branch", ["main", "master", "promote/snapshot"])
def test_protected_or_integration_primary_branch_cannot_be_a_runtime_source(world, branch):
    git(world.repo, "checkout", "-q", "-b", branch, identity=GIT_IDENTITY)
    git(world.repo, "update-ref", f"refs/remotes/origin/{branch}", world.tip, identity=GIT_IDENTITY)
    with pytest.raises(runtime_deploy.DeployError, match="development branch"):
        runtime_deploy.admit(world.repo, world.tip)
