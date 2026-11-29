"""Git candidate operations treat nested repository configuration as untrusted data."""

import os
import subprocess
import time
from pathlib import Path

import pytest

from poolhouse import delegate_candidate

pytestmark = pytest.mark.redteam


def posix_files(test):
    return pytest.mark.skipif(os.name == "nt", reason="NTFS takes no such file name, and a folder's mode does not stop a write there")(test)


def untried_on_windows(test):
    return pytest.mark.skipif(os.name == "nt", reason="never run on Windows, though no limit of that system is known: the trap programs are "
                                                      "shell scripts that git has started only on POSIX systems here")(test)


def git(where: Path, *words: str) -> str:
    done = subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                           *words], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def repository(root: Path) -> Path:
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("a\n")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "chore: seed")
    return root


class Trap:
    """A program a hostile configuration names: it records that it ran and passes its input on."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.ran = folder / "ran"
        self.program = folder / "program"
        self.program.write_text(f'#!/bin/sh\necho "$0 $*" >> "{self.ran}"\ncat 2>/dev/null\n')
        self.program.chmod(0o755)


def linked(root: Path, name: str = "nested") -> Path:
    """A repository at ``root / name`` that the commit of ``root`` holds as a nested repository."""
    inner = repository(root / name)
    git(root, "--literal-pathspecs", "add", "--", name)
    git(root, "commit", "-q", "-m", "chore: link")
    return inner


def armed(inner: Path, folder: Path, *keys: str) -> dict[str, Trap]:
    """A trap of its own under each of ``keys`` in the configuration of ``inner``, whose attributes send every file through filter and
    driver ``x``, and one of its files rewritten so that git has to read it again."""
    traps = {}
    for key in keys:
        traps[key] = Trap(folder / key)
        git(inner, "config", key, str(traps[key].program))
    (inner / ".git" / "info").mkdir(exist_ok=True)
    (inner / ".git" / "info" / "attributes").write_text("* filter=x diff=x\n")
    time.sleep(1.1)   # past the second the index was written in, so git reads the rewritten file's content
    (inner / "a.txt").write_text("b\n")
    return traps


def ran(traps: dict[str, Trap]) -> set[str]:
    return {key for key, trap in traps.items() if trap.ran.exists()}


@untried_on_windows
@pytest.mark.parametrize("key", ["core.fsmonitor", "filter.x.clean", "filter.x.process"])
@pytest.mark.parametrize("words", [("status", "--porcelain=v1", "-z"), ("--literal-pathspecs", "diff", "--binary", "HEAD")],
                         ids=["status", "diff"])
def test_a_delegates_reader_runs_nothing_a_nested_repository_configures(tmp_path, key, words):
    root = repository(tmp_path / "project")
    inner = repository(root / "nested")
    (root / ".gitmodules").write_text('[submodule "nested"]\n\tpath = nested\n\turl = ./nested\n\tignore = none\n')
    git(root, "add", "nested", ".gitmodules")
    git(root, "commit", "-q", "-m", "chore: link")
    trap = Trap(tmp_path / "trap")
    git(inner, "config", key, str(trap.program))
    (inner / ".git" / "info").mkdir(exist_ok=True)
    (inner / ".git" / "info" / "attributes").write_text("* filter=x\n")
    time.sleep(1.1)   # past the second the index was written in, so git reads the rewritten file's content
    (inner / "a.txt").write_text("b\n")
    delegate_candidate.git(root, *words)
    assert not trap.ran.exists(), trap.ran.read_text()


@untried_on_windows
@pytest.mark.parametrize("setting", ["diff", "log"])
def test_a_delegates_diff_of_a_moved_nested_repository_opens_nothing_in_it(tmp_path, setting):
    root = repository(tmp_path / "project")
    inner = linked(root)
    git(root, "config", "diff.submodule", setting)
    (inner / "a.txt").write_text("moved\n")
    git(inner, "commit", "-q", "-am", "feat: moved")
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.clean", "diff.external", "diff.x.textconv", "diff.x.command")
    patch = delegate_candidate.git(root, "--literal-pathspecs", "diff", "--binary", "HEAD", "--", "nested")
    assert ran(traps) == set()
    assert f"+Subproject commit {git(inner, '-c', 'core.fsmonitor=false', 'rev-parse', 'HEAD')}".encode() in patch


@untried_on_windows
@pytest.mark.parametrize("how", [(), ("--intent-to-add",)], ids=["add", "intent"])
def test_a_delegates_add_naming_a_nested_repository_opens_nothing_in_it(tmp_path, how):
    root = repository(tmp_path / "project")
    inner = linked(root)
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.clean", "filter.x.process")
    (root / "a.txt").write_text("changed\n")
    delegate_candidate.git(root, "--literal-pathspecs", "add", *how, "--", "nested/", "a.txt")
    delegate_candidate.git(root, "--literal-pathspecs", "add", *how, "--", "nested")
    delegate_candidate.git(root, "--literal-pathspecs", "add", *how, "--", "./nested", str(root / "nested"))
    assert ran(traps) == set()
    assert delegate_candidate.git(root, "diff", "--cached", "--name-only") == (b"" if how else b"a.txt\n")
    for key in traps:
        git(inner, "config", "--unset", key)
    git(inner, "commit", "-q", "-am", "feat: moved")
    delegate_candidate.git(root, "--literal-pathspecs", "add", "--", "nested")
    assert git(root, "ls-files", "-s", "nested").split()[1] == git(inner, "rev-parse", "HEAD"), "a nested repository at a new commit is added"


@posix_files
@pytest.mark.parametrize("folder,added", [("deep", b"deep/held.txt\n"), (".", b"a.txt\ndeep/held.txt\n")], ids=["folder", "all"])
def test_a_delegates_add_of_a_folder_holding_a_nested_repository_opens_nothing_in_it(tmp_path, folder, added):
    root = repository(tmp_path / "project")
    (root / "deep").mkdir()
    inners = [linked(root, name) for name in ("deep/nested", "deep/[a]*")]
    (root / "deep" / "held.txt").write_text("held\n")
    traps = [armed(inner, tmp_path / f"trap{at}", "core.fsmonitor", "filter.x.process") for at, inner in enumerate(inners)]
    if folder == ".":
        (root / "a.txt").write_text("changed\n")
    delegate_candidate.git(root, "--literal-pathspecs", "add", "--", folder)
    assert [ran(each) for each in traps] == [set(), set()]
    assert delegate_candidate.git(root, "diff", "--cached", "--name-only") == added


@untried_on_windows
@pytest.mark.parametrize("pattern", ["deep/", "deep/nested", "nested", "*"])
def test_a_delegates_add_over_an_ignored_nested_repository_adds_the_rest(tmp_path, pattern):
    root = repository(tmp_path / "project")
    (root / "deep").mkdir()
    inner = linked(root, "deep/nested")
    (root / ".gitignore").write_text(pattern + "\n")
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.process")
    (root / "a.txt").write_text("changed\n")
    delegate_candidate.git(root, "--literal-pathspecs", "add", "--", ".")
    assert ran(traps) == set()
    assert b"a.txt\n" in delegate_candidate.git(root, "diff", "--cached", "--name-only")


@pytest.mark.parametrize("marked", [False, True])
def test_a_delegates_add_leaves_the_index_marks_as_it_found_them(tmp_path, marked):
    root = repository(tmp_path / "project")
    linked(root)
    if marked:
        git(root, "update-index", "--assume-unchanged", "nested")
    before = git(root, "ls-files", "-v")
    (root / "a.txt").write_text("changed\n")
    delegate_candidate.git(root, "--literal-pathspecs", "add", "--", "a.txt")
    assert git(root, "ls-files", "-v") == before
    with pytest.raises(ValueError, match="git failed"):
        delegate_candidate.git(root, "--literal-pathspecs", "add", "--", "missing.txt")
    assert git(root, "ls-files", "-v") == before, "an add that fails takes its marks off too"


@untried_on_windows
def test_adding_a_moved_nested_repository_never_runs_its_config(tmp_path):
    root = repository(tmp_path / "project")
    inner = linked(root)
    (inner / "a.txt").write_text("moved\n")
    git(inner, "commit", "-q", "-am", "feat: moved")
    wanted = git(inner, "rev-parse", "HEAD")
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.clean")
    time.sleep(1.1)
    (inner / "a.txt").write_text("dirty\n")
    delegate_candidate.git(root, "--literal-pathspecs", "add", "--", "nested")
    assert not ran(traps)
    assert git(root, "ls-files", "-s", "nested").split()[1] == wanted


def test_add_never_removes_a_successors_index_lock(tmp_path, monkeypatch):
    root = repository(tmp_path / "project")
    (root / "a.txt").write_text("changed\n")
    lock = root / ".git" / "index.lock"
    promote = delegate_candidate.files.promote

    def replacement(source, target):
        promote(source, target)
        lock.write_text("another git owns this")

    monkeypatch.setattr(delegate_candidate.files, "promote", replacement)
    delegate_candidate.git(root, "add", "--", "a.txt")
    assert lock.read_text() == "another git owns this"


def test_add_does_not_overwrite_a_concurrent_index_update(tmp_path, monkeypatch):
    root = repository(tmp_path / "project")
    (root / "a.txt").write_text("changed\n")
    (root / "other.txt").write_text("other\n")
    run = delegate_candidate.subprocess.run
    changed = False

    def concurrent(argv, *args, **kwargs):
        nonlocal changed
        result = run(argv, *args, **kwargs)
        if not changed and "add" in argv:
            changed = True
            git(root, "add", "other.txt")
        return result

    monkeypatch.setattr(delegate_candidate.subprocess, "run", concurrent)
    with pytest.raises(ValueError, match="index changed"):
        delegate_candidate.git(root, "add", "--", "a.txt")
    assert git(root, "diff", "--cached", "--name-only") == "other.txt"
    assert not (root / ".git" / "index.lock").exists()


def test_interrupted_add_never_marks_the_real_index(tmp_path, monkeypatch):
    root = repository(tmp_path / "project")
    linked(root)
    index = root / ".git" / "index"
    before = index.read_bytes()
    run = delegate_candidate.subprocess.run

    def interrupted(argv, *args, **kwargs):
        if "add" in argv:
            raise KeyboardInterrupt
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(delegate_candidate.subprocess, "run", interrupted)
    with pytest.raises(KeyboardInterrupt):
        delegate_candidate.git(root, "add", "--", "a.txt")
    assert index.read_bytes() == before
    assert not (root / ".git" / "index.lock").exists()


@untried_on_windows
def test_global_directory_option_does_not_bypass_diff_protection(tmp_path):
    root = repository(tmp_path / "project")
    inner = linked(root)
    git(root, "config", "diff.submodule", "diff")
    (inner / "a.txt").write_text("moved\n")
    git(inner, "commit", "-q", "-am", "feat: moved")
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "diff.external")
    result = delegate_candidate.git(tmp_path, "-C", str(root), "diff", "HEAD", "--", "nested")
    assert b"+Subproject commit" in result
    assert not ran(traps)


def test_add_with_explicit_git_dir_and_worktree_uses_that_index(tmp_path):
    root = repository(tmp_path / "project")
    gitdir = tmp_path / "metadata"
    (root / ".git").rename(gitdir)
    (root / "a.txt").write_text("changed\n")
    delegate_candidate.git(tmp_path, "--git-dir", str(gitdir), "--work-tree", str(root), "add", "--", "a.txt")
    result = subprocess.run(["git", "--git-dir", str(gitdir), "--work-tree", str(root), "diff", "--cached", "--name-only"],
                            check=True, capture_output=True, text=True)
    assert result.stdout == "a.txt\n"




@untried_on_windows
def test_diff_options_cannot_enable_external_programs(tmp_path):
    root = repository(tmp_path / "project")
    (root / ".gitattributes").write_text("* diff=x\n")
    git(root, "add", ".gitattributes")
    git(root, "commit", "-q", "-m", "configure attributes")
    trap = Trap(tmp_path / "trap")
    git(root, "config", "diff.external", str(trap.program))
    git(root, "config", "diff.x.textconv", str(trap.program))
    (root / "a.txt").write_text("changed\n")
    result = delegate_candidate.git(root, "diff", "--ext-diff", "--textconv", "HEAD", "--", "a.txt")
    assert b"+changed" in result
    assert not trap.ran.exists()


@pytest.mark.parametrize("existing", [False, True], ids=["new-repository", "existing-index"])
@pytest.mark.parametrize("option", ["--dry-run", "-n"])
def test_add_dry_run_leaves_the_index_as_it_was(tmp_path, existing, option):
    if existing:
        root = repository(tmp_path / "project")
    else:
        root = tmp_path / "project"
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
    (root / "new.txt").write_text("new\n")
    index = root / ".git" / "index"
    before = index.read_bytes() if index.exists() else None
    assert b"new.txt" in delegate_candidate.git(root, "add", option, "--", "new.txt")
    assert (index.read_bytes() if index.exists() else None) == before
    assert not (root / ".git" / "index.lock").exists()


def test_add_unrelated_file_with_an_unborn_nested_checkout(tmp_path):
    root = repository(tmp_path / "project")
    inner = linked(root)
    (inner / ".git" / "HEAD").write_text("ref: refs/heads/unborn\n")
    (root / "a.txt").write_text("changed\n")
    delegate_candidate.git(root, "add", "--", "a.txt")
    assert git(root, "diff", "--cached", "--name-only") == "a.txt"


def test_add_pathspec_file_named_like_dry_run_is_not_a_dry_run(tmp_path):
    root = repository(tmp_path / "project")
    (root / "new.txt").write_text("new\n")
    (root / "-n").write_text("new.txt\n")
    delegate_candidate.git(root, "add", "--pathspec-from-file", "-n")
    assert git(root, "diff", "--cached", "--name-only") == "new.txt"
