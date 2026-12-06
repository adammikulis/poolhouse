"""The pre-commit hook that keeps graphs, datasets and weights out of this public repository."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HOOK = REPO / "scripts" / "hooks" / "no-data-files"


def run(where: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(HOOK), *args], cwd=where, capture_output=True, text=True)


@pytest.fixture
def staging(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    def stage(name: str, content: bytes) -> subprocess.CompletedProcess:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(content)
        subprocess.run(["git", "-C", str(tmp_path), "add", name], check=True)
        return run(tmp_path)
    return stage


@pytest.mark.parametrize("name", ["g.lbug", "g.lbug.wal", "k.kgx", "m.gguf", "m.safetensors",
                                  "t.parquet", "notes.jsonl", "chat.db"])
def test_a_data_or_weight_file_is_refused(staging, name):
    done = staging(name, b"x")
    assert done.returncode == 1
    assert name in done.stderr


def test_anything_under_a_data_directory_is_refused(staging):
    assert staging("data/people.json", b"{}").returncode == 1
    assert staging("examples/graphs/g.json", b"{}").returncode == 1


def test_a_file_over_the_size_limit_is_refused(staging):
    assert staging("docs/big.png", b"0" * ((1 << 20) + 1)).returncode == 1


def test_code_and_package_resources_pass(staging):
    assert staging("src/poolhouse/tool.py", b"x = 1\n").returncode == 0
    assert staging("src/poolhouse/data/fit.json", b"{}").returncode == 0


def test_a_name_ending_in_a_carriage_return_is_not_measured_as_the_file_without_it(tmp_path):
    def git(*args: str, content: bytes | None = None) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(["git", "-C", str(tmp_path), *who, *args], input=content, capture_output=True, check=True).stdout.decode().strip()

    git("init", "-q")
    base = git("commit-tree", git("write-tree"), "-m", "base")
    for name, content in (("docs/big.png", b"0"), ("docs/big.png\r", b"0" * ((1 << 20) + 1))):
        git("update-index", "--add", "--cacheinfo", f"100644,{git('hash-object', '-w', '--stdin', content=content)},{name}")
    tip = git("commit-tree", git("write-tree"), "-p", base, "-m", "tip")
    done = run(tmp_path, "--range", base, tip)
    assert done.returncode == 1 and "over the" in done.stderr, done.stderr


def test_the_sizes_of_many_files_are_asked_of_one_git_process(staging, tmp_path):
    for name in ("a.py", "b.py", "c.py"):
        staging(name, b"x = 1\n")
    trace = tmp_path / "trace.txt"
    done = subprocess.run([sys.executable, str(HOOK), "--tracked"], cwd=tmp_path, env={**os.environ, "GIT_TRACE": str(trace)},
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert sum("built-in: git cat-file" in line for line in trace.read_text().splitlines()) == 1


@pytest.mark.gate
def test_the_tracked_tree_passes():
    done = run(REPO, "--tracked")
    assert done.returncode == 0, done.stderr


def test_pre_commit_runs_it():
    assert '"$here/no-data-files"' in (REPO / "scripts" / "hooks" / "pre-commit").read_text()
    assert os.access(HOOK, os.X_OK)
