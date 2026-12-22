"""The session's shell environment file holds one block of the hooks' lines, however often the session starts, and a shell still names its caller once the interpreter that block recorded is gone."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_subagent_harness_identity import (  # noqa: F401  (fixtures)
    ASK,
    nobody,
    scene,
    who,
)

from tests.kit.subagent_scene import LEAD, ROOT, wrapped

pytest_plugins = ["node_kit"]


@pytest.fixture
def identity(scene, monkeypatch):  # noqa: F811
    monkeypatch.syspath_prepend(str(scene.hooks))
    import shell_identity

    return shell_identity


def loaders(path: Path) -> list[str]:
    return [line for line in path.read_text().splitlines() if "_poolhouse_caller=" in line]


def recorded_under(identity, python: Path, state: Path, monkeypatch, base: Path | None = None) -> str:
    """The line a session start would write when the interpreter it runs under is ``python``, whose base is ``base`` when given."""
    with monkeypatch.context() as patch:
        patch.setattr(sys, "executable", str(python))
        if base:
            patch.setattr(sys, "_base_executable", str(base))
        return identity.loader(state)


def hold(scene, identity, python: Path, monkeypatch, base: Path | None = None) -> None:  # noqa: F811
    """Replace the session's line with the one written under ``python``, keeping the session's exports."""
    lines = scene.exports.read_text().splitlines()
    [old] = loaders(scene.exports)
    lines[lines.index(old)] = recorded_under(identity, python, scene.tmp / "hookstate", monkeypatch, base)
    scene.exports.write_text("".join(f"{line}\n" for line in lines))


def no_fallback(identity, tmp_path: Path, monkeypatch) -> Path:
    """An interpreter path that does not exist, for the recorded one, its base and the system's at once."""
    gone = tmp_path / "pruned-runtime" / "python"
    monkeypatch.setattr(identity, "SYSTEM_PYTHON", str(gone), raising=False)
    return gone


def program(path: Path, body: str) -> Path:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o700)
    return path


def test_two_session_starts_leave_one_block(scene):  # noqa: F811
    scene.session_start("resume")
    scene.session_start("compact")
    held = scene.exports.read_text()
    assert len(loaders(scene.exports)) == 1, held
    for name in ("POOLHOUSE_SESSION_ID", "POOLHOUSE_SESSION_HARNESS", "POOLHOUSE_WORKSPACE_AGENT"):
        assert held.count(f"export {name}=") == 1, held


def test_a_session_start_replaces_a_stacked_file_and_keeps_other_lines(scene, identity, tmp_path, monkeypatch):  # noqa: F811
    state = tmp_path / "hookstate"
    exports = [line for line in scene.exports.read_text().splitlines() if "_poolhouse_caller=" not in line]
    stacked = ["export KEPT_FOR_ANOTHER_HOOK=1"]
    for gone in ("first-gone", "second-gone"):
        stacked += [recorded_under(identity, tmp_path / gone / "python", state, monkeypatch), *exports]
    scene.exports.write_text("".join(f"{line}\n" for line in stacked))
    others = [scene.exports.with_name(f"sessionstart-hook-{number}.sh") for number in (1, 9999)]
    for other in others:
        other.write_text(recorded_under(identity, tmp_path / "third-gone" / "python", state, monkeypatch) + "\n")
        other.chmod(0o600)
    foreign = scene.exports.with_name("sessionstart-hook-2.sh")
    foreign.write_text("export ANOTHER_HOOKS_OWN=1\n")
    foreign.chmod(0o600)

    scene.session_start("resume")

    held = scene.exports.read_text()
    assert len(loaders(scene.exports)) == 1 and "-gone" not in held, held
    assert held.count("export KEPT_FOR_ANOTHER_HOOK=1") == 1 and held.count("export POOLHOUSE_SESSION_ID=") == 1, held
    for other in others:
        assert len(loaders(other)) == 1 and "-gone" not in other.read_text(), other.read_text()
    assert foreign.read_text() == "export ANOTHER_HOOKS_OWN=1\n"
    assert not list(scene.exports.parent.glob("*.tmp")) and not list(scene.exports.parent.glob(".*.tmp"))


@pytest.mark.redteam
@pytest.mark.parametrize("shell", ["/bin/bash", *filter(None, [shutil.which("zsh")])], ids=os.path.basename)
def test_a_deleted_interpreter_still_names_the_session_and_never_gives_a_helper_its_name(scene, identity, tmp_path, monkeypatch, shell):  # noqa: F811
    hold(scene, identity, tmp_path / "pruned-runtime" / "bin" / "python", monkeypatch)
    scene.allow(LEAD, ASK)
    assert who(scene.shell(ASK, program=shell)) == scene.lead.name
    scene.start("rev1")
    child = scene.name("rev1")
    scene.allow("rev1", ASK)
    assert who(scene.shell(ASK, program=shell)) == child != scene.lead.name
    scene.allow("rev1", ASK)
    nobody(scene.shell(f"true; {ASK}", program=shell), scene.lead.name, "no record of its caller")


@pytest.mark.redteam
def test_with_no_python_left_a_helper_is_refused_and_the_shell_says_why(scene, identity, tmp_path, monkeypatch):  # noqa: F811
    gone = no_fallback(identity, tmp_path, monkeypatch)
    hold(scene, identity, gone, monkeypatch, base=gone)
    scene.start("rev1")
    scene.allow("rev1", ASK)
    done = scene.shell(ASK)
    assert done.returncode != 0 and scene.lead.name not in done.stdout, done.stdout
    assert "no Python here could name the caller of this shell" in done.stderr, done.stderr


@pytest.mark.redteam
def test_a_python_that_cannot_start_is_passed_over_and_one_that_ran_is_not_asked_again(scene, identity, tmp_path, monkeypatch):  # noqa: F811
    exports = scene.exports.read_text()
    hold(scene, identity, program(tmp_path / "broken-python", "exit 1"), monkeypatch)
    assert who(scene.lead_runs(ASK)) == scene.lead.name
    scene.exports.write_text(exports)
    half = "printf '%s' 'export POOLHOUSE_SUBAGENT=unidentified; unset CLAUDE_CODE_SESSION_ID; unset POOLHOUSE_WORKSPACE_AGENT'; exit 1"
    hold(scene, identity, program(tmp_path / "failing-python", half), monkeypatch)
    scene.allow(LEAD, ASK)
    done = scene.shell(ASK)
    assert done.returncode != 0 and scene.lead.name not in done.stdout, done.stdout


@pytest.mark.redteam
@pytest.mark.parametrize("shell", ["/bin/bash", *filter(None, [shutil.which("zsh")])], ids=os.path.basename)
def test_a_python_killed_after_it_took_the_record_leaves_a_helper_nobody(scene, tmp_path, identity, monkeypatch, shell):  # noqa: F811
    """What it had printed is lost with it, so another Python finds no record and would answer for the session itself."""
    killer = tmp_path / "killer.py"
    killer.write_text("import importlib.util, os, signal, sys\n"
                      "spec = importlib.util.spec_from_file_location('killed', sys.argv[1])\n"
                      "held = importlib.util.module_from_spec(spec)\n"
                      "spec.loader.exec_module(held)\n"
                      "drop = held.calls.drop\n"
                      "held.calls.drop = lambda path: (drop(path), os.kill(os.getpid(), signal.SIGKILL))\n"
                      "held.main([sys.argv[2]])\n")
    killed = program(tmp_path / "killed-python", f'exec {shlex.quote(sys.executable)} -I {shlex.quote(str(killer))} "$2" "$3"')
    hold(scene, identity, killed, monkeypatch)
    scene.start("rev1")
    scene.allow("rev1", ASK)
    done = scene.shell(ASK, program=shell)
    assert done.returncode != 0 and scene.lead.name not in done.stdout, (done.stdout, done.stderr)


@pytest.mark.redteam
def test_a_python_that_succeeds_without_a_word_is_passed_over(scene, identity, tmp_path, monkeypatch):  # noqa: F811
    hold(scene, identity, program(tmp_path / "silent-python", "exit 0"), monkeypatch)
    scene.start("rev1")
    assert who(scene.run("rev1", ASK)) == scene.name("rev1")


@pytest.mark.redteam
@pytest.mark.parametrize("shell", ["/bin/bash", *filter(None, [shutil.which("zsh")])], ids=os.path.basename)
@pytest.mark.parametrize("entry", [".", "", "{tree}"], ids=["dot", "empty", "worktree"])
def test_no_python_on_the_path_of_a_shell_is_ever_run(scene, identity, monkeypatch, entry, shell):  # noqa: F811
    """A repository may hold a `python3` of its own, and whoever writes a folder of PATH chooses what it prints into the shell."""
    tmp_path = scene.tmp
    gone = no_fallback(identity, tmp_path, monkeypatch)
    hold(scene, identity, gone, monkeypatch, base=gone)
    tree, ran = scene.world.proj.root, tmp_path / "planted-ran"
    program(tree / "python3", f": > {shlex.quote(str(ran))}; exit 0")
    scene.start("rev1")
    scene.allow("rev1", ASK)
    monkeypatch.setenv("PATH", os.pathsep.join([entry.format(tree=tree), str(tmp_path / "bin"), "/usr/bin", "/bin"]))
    done = scene.shell(ASK, program=shell)
    assert not ran.exists(), "the repository's python3 ran"
    assert done.returncode != 0 and scene.lead.name not in done.stdout, (done.stdout, done.stderr)


@pytest.mark.redteam
def test_a_program_that_fails_has_already_said_that_it_ran(scene, tmp_path):  # noqa: F811
    """The line asks another Python only after a silent failure, so the program speaks before it can take a record."""
    scene.start("rev1")
    scene.allow("rev1", ASK)
    [record] = (tmp_path / "hookstate" / "shell").glob("*/call-*.json")
    lock = record.parent / "lock"
    lock.unlink(missing_ok=True)
    lock.mkdir()
    done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/hooks/shell_identity.py"), str(tmp_path / "hookstate")],
                          input=wrapped("", ASK, tmp_path / "claude-0a1b-cwd"), cwd=scene.world.proj.root, text=True,
                          capture_output=True, timeout=90, check=False, env={**os.environ, "CLAUDE_CODE_SESSION_ID": "sess1"})
    assert done.returncode != 0 and done.stdout == ":; ", (done.stdout, done.stderr)
