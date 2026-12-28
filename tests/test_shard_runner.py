"""The environment received tests run in: Poolhouse's own, locked, and said to be missing before anything is sent."""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from poolhouse import node_supervise, provision
from poolhouse.fleet import shard_box, shard_run, shard_runner, shard_tree

ID = "0" * 32


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(shard_box, "_fence", lambda: None)
    monkeypatch.setattr(shard_box, "needs_fence", lambda: False)


def shard(tmp_path, timeout_s=60):
    source = tmp_path / "tree"
    source.mkdir()
    (source / "test_one.py").write_text("def test_one():\n    pass\n")
    subprocess.run(["git", "init", "-q"], cwd=source, check=True)
    tree, digest = shard_tree.pack(source)
    folder = tmp_path / "job"
    folder.mkdir()
    return {"id": ID, "tree_sha256": digest, "tier": "all", "files": [], "timeout_s": timeout_s}, tree, folder


def command(tree, tier, files, junit):
    return [sys.executable, "-c", "import os; print('member test ran', os.environ.get('PYTHONPATH', ''))"]


def installing(monkeypatch, script: str):
    """Stand a script in for the install's process (plumbing: it installs nothing); the run itself is left as it is."""
    real = shard_run.execute

    def execute(argv, tree, env, log, limit):
        if argv[-1] == shard_runner.COMMAND:
            argv = [sys.executable, "-c", script]
        return real(argv, tree, env, log, limit)

    monkeypatch.setattr(shard_run, "execute", execute)


def test_the_locked_runner_is_the_runner_and_not_the_test_extra():
    names = {one.name for one in shard_runner.releases()}
    assert {"pytest", "pytest-xdist", "pytest-timeout"} <= names
    assert not names & {"torch", "playwright", "huggingface-hub"}


def test_a_missing_runner_is_installed_before_the_test_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(shard_runner, "ready", lambda: False)
    installing(monkeypatch, "print('installing')")
    result = shard_run.run_shard(*shard(tmp_path), command=command)
    assert result["exit"] == 0 and "member test ran" in result["output_tail"], result


def test_a_runner_that_cannot_be_installed_fails_with_the_reason_and_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(shard_runner, "ready", lambda: False)
    installing(monkeypatch, "print('the test runner could not be installed: no index'); raise SystemExit(70)")
    result = shard_run.run_shard(*shard(tmp_path), command=command)
    assert result["exit"] == 70 and "no index" in result["output_tail"]
    assert "member test ran" not in result["output_tail"]


def test_cancel_and_the_time_limit_end_the_install(tmp_path, monkeypatch):
    monkeypatch.setattr(shard_runner, "ready", lambda: False)
    installing(monkeypatch, "import time; time.sleep(60)")
    cancel = threading.Event()
    threading.Timer(1.0, cancel.set).start()
    result = shard_run.run_shard(*shard(tmp_path), command=command, cancel=cancel)
    assert result["exit"] == 130 and "member test ran" not in result["output_tail"], result


def test_tests_run_on_poolhouses_environment_and_never_a_checkouts(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    (checkout / ".venv" / "Scripts").mkdir(parents=True)
    (checkout / ".venv" / "bin").mkdir()
    monkeypatch.setattr(node_supervise.runtime_store, "read_state", lambda: {"checkout": str(checkout)})
    assert node_supervise.shard_places()[1] == sys.executable
    argv = shard_run.shard_command(tmp_path, "all", [], tmp_path / "j.xml")
    assert Path(argv[0]) == shard_runner.interpreter()
    assert shard_runner.folder().is_relative_to(tmp_path / "state")


def test_the_package_folder_is_the_one_an_installed_copy_runs_from(tmp_path, monkeypatch):
    source = Path(node_supervise.shard_places()[3])
    assert (source / "poolhouse" / "fleet" / "shard_exec.py").is_file() and source == shard_runner.PACKAGES
    monkeypatch.setattr(shard_runner, "ready", lambda: True)
    result = shard_run.run_shard(*shard(tmp_path), command=command)
    assert str(shard_runner.PACKAGES) in result["output_tail"], "a tree without the package still finds the runner's command"


def test_a_device_says_why_it_cannot_install_the_runner(monkeypatch):
    monkeypatch.setattr(provision, "download_refusal", lambda: "")
    assert shard_runner.refusal() == ""
    monkeypatch.setattr(provision, "download_refusal", lambda: "downloads are LAN only")
    assert "LAN only" in shard_runner.refusal()
    monkeypatch.setattr(shard_runner, "ready", lambda: True)
    assert shard_runner.refusal() == ""


def test_a_mac_that_cannot_fence_says_so(monkeypatch):
    monkeypatch.setattr(shard_box, "needs_fence", lambda: True)
    monkeypatch.setattr(shard_box, "boxes", lambda: False)
    assert "fence" in shard_runner.refusal()
