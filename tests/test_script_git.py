"""The local git of the scripts and hooks is the one runner's (`poolhouse.runtime_git`): none runs a program named ``git`` from the
current directory, and none starts the file-system monitor a repository's configuration names."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
def load(name: str):
    """The script at ``scripts/<name>`` as a module, its own folder on the path as it is when it runs."""
    where = SCRIPTS / name
    module_name = "_script_" + where.stem.replace("-", "_")
    loader = importlib.machinery.SourceFileLoader(module_name, str(where))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(module_name, loader))
    sys.path.insert(0, str(where.parent))
    try:
        sys.modules[module_name] = module
        loader.exec_module(module)
    finally:
        sys.path.remove(str(where.parent))
    return module


def _made(where: Path, *words: str) -> None:
    subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *words],
                   capture_output=True, check=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _made(root, "init", "-q", "-b", "dev")
    (root / "notes.txt").write_text("one\n")
    _made(root, "add", "notes.txt")
    _made(root, "commit", "-qm", "first")
    return root


def program(path: Path, marker: Path) -> Path:
    """A shell script that leaves ``marker`` behind. git runs it as a monitor on every platform; Windows starts no script as ``git``."""
    path.write_text(f"#!/bin/sh\n: > '{marker.as_posix()}'\n", newline="\n")
    path.chmod(0o755)
    return path


def _hook(name: str, attribute: str, *words: str):
    def call(repo: Path, monkeypatch) -> None:
        module = load(name)
        if hasattr(module, "ROOT"):
            monkeypatch.setattr(module, "ROOT", repo)
        if hasattr(module, "CHECKOUT"):
            monkeypatch.setattr(module, "CHECKOUT", repo)
        getattr(module, attribute)(*words)

    return call


CALLS = {
    "budgets": _hook("hooks/budgets", "_git", "rev-parse", "HEAD"),
    "budgets-only-fall": _hook("hooks/budgets-only-fall", "_git", "rev-parse", "HEAD"),
    "no-data-files": _hook("hooks/no-data-files", "_git", "rev-parse", "HEAD"),
    "author-trailer": _hook("hooks/author-trailer", "git", "rev-parse", "HEAD"),
    "merge_history": _hook("hooks/merge_history.py", "output", "rev-parse", "HEAD"),
    "github-protection": _hook("github-protection", "git_out", "rev-parse", "HEAD"),
    "review-backlog": lambda repo, monkeypatch: load("review-backlog").git(repo, "rev-parse", "HEAD"),
    "install-hooks": lambda repo, monkeypatch: load("install-hooks.py")._git(repo, "rev-parse", "HEAD"),
    "sealed_git.git": lambda repo, monkeypatch: load("sealed_git.py").git(repo, "rev-parse", "HEAD"),
}


@pytest.mark.redteam
@pytest.mark.parametrize("name", sorted(CALLS))
def test_a_program_named_git_in_the_current_directory_is_never_run(name, repo, tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    program(repo / "git", marker)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PATH", "." + os.pathsep + os.environ["PATH"])
    CALLS[name](repo, monkeypatch)
    assert not marker.exists()


@pytest.mark.redteam
@pytest.mark.parametrize("name", ["sealed_git.git", "primary_sync"])
def test_the_file_system_monitor_a_repository_names_is_not_started(name, repo, tmp_path):
    marker = tmp_path / "monitored"
    _made(repo, "config", "core.fsmonitor", program(tmp_path / "monitor", marker).as_posix())
    if name == "primary_sync":
        load("primary_sync.py").in_the_way(repo, "dev")
    else:
        load("sealed_git.py").git(repo, "status", "--porcelain")
    assert not marker.exists()
