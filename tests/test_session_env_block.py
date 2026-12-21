"""The session's shell environment file holds one block of the hooks' lines, however often the session starts, and a shell still names its caller once the interpreter that block recorded is gone."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_subagent_harness_identity import (  # noqa: F401  (fixtures)
    ASK,
    LEAD,
    ROOT,
    nobody,
    scene,
    who,
    wrapped,
)

pytest_plugins = ["node_kit"]


@pytest.fixture
def identity(scene, monkeypatch):  # noqa: F811
    monkeypatch.syspath_prepend(str(scene.hooks))
    import shell_identity

    return shell_identity


def loaders(path: Path) -> list[str]:
    return [line for line in path.read_text().splitlines() if "_poolhouse_caller=" in line]


def recorded_under(identity, python: Path, state: Path, monkeypatch) -> str:
    """The line a session start would write when the interpreter it runs under is ``python``."""
    with monkeypatch.context() as patch:
        patch.setattr(sys, "executable", str(python))
        return identity.loader(state)


def hold(scene, identity, python: Path, state: Path, monkeypatch) -> None:  # noqa: F811
    """Replace the session's line with the one written under ``python``, keeping the session's exports."""
    lines = scene.exports.read_text().splitlines()
    [old] = loaders(scene.exports)
    lines[lines.index(old)] = recorded_under(identity, python, state, monkeypatch)
    scene.exports.write_text("".join(f"{line}\n" for line in lines))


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
    fallback = scene.exports.with_name("sessionstart-hook-9999.sh")
    fallback.write_text(recorded_under(identity, tmp_path / "third-gone" / "python", state, monkeypatch) + "\n")
    fallback.chmod(0o600)

    scene.session_start("resume")

    held = scene.exports.read_text()
    assert len(loaders(scene.exports)) == 1 and "-gone" not in held, held
    assert held.count("export KEPT_FOR_ANOTHER_HOOK=1") == 1 and held.count("export POOLHOUSE_SESSION_ID=") == 1, held
    assert fallback.read_text() == ""
    assert not list(scene.exports.parent.glob("*.tmp")) and not list(scene.exports.parent.glob(".*.tmp"))


@pytest.mark.redteam
@pytest.mark.parametrize("shell", ["/bin/bash", *filter(None, [shutil.which("zsh")])], ids=os.path.basename)
def test_a_deleted_interpreter_still_names_the_session_and_never_gives_a_helper_its_name(scene, identity, tmp_path, monkeypatch, shell):  # noqa: F811
    hold(scene, identity, tmp_path / "pruned-runtime" / "bin" / "python", tmp_path / "hookstate", monkeypatch)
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
    monkeypatch.setattr(identity, "SYSTEM_PYTHON", str(tmp_path / "no-system-python"), raising=False)
    hold(scene, identity, tmp_path / "pruned-runtime" / "python", tmp_path / "hookstate", monkeypatch)
    scene.start("rev1")
    scene.allow("rev1", ASK)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))   # holds poolhouse-workspace and no python3
    done = scene.shell(ASK)
    assert done.returncode != 0 and scene.lead.name not in done.stdout, done.stdout
    assert "no Python here could name the caller of this shell" in done.stderr, done.stderr


@pytest.mark.redteam
def test_a_python_that_cannot_start_is_passed_over_and_one_that_ran_is_not_asked_again(scene, identity, tmp_path, monkeypatch):  # noqa: F811
    state = tmp_path / "hookstate"
    exports = scene.exports.read_text()
    hold(scene, identity, program(tmp_path / "broken-python", "exit 1"), state, monkeypatch)
    assert who(scene.lead_runs(ASK)) == scene.lead.name
    scene.exports.write_text(exports)
    half = "printf '%s' 'export POOLHOUSE_SUBAGENT=unidentified; unset CLAUDE_CODE_SESSION_ID; unset POOLHOUSE_WORKSPACE_AGENT'; exit 1"
    hold(scene, identity, program(tmp_path / "failing-python", half), state, monkeypatch)
    scene.allow(LEAD, ASK)
    done = scene.shell(ASK)
    assert done.returncode != 0 and scene.lead.name not in done.stdout, done.stdout


@pytest.mark.redteam
def test_records_that_cannot_be_opened_name_nobody_and_do_not_fail_the_program(scene, tmp_path):  # noqa: F811
    """A program that fails after it could have taken a record must not look like one that never ran, which the line asks another Python."""
    scene.start("rev1")
    scene.allow("rev1", ASK)
    [record] = (tmp_path / "hookstate" / "shell").glob("*/call-*.json")
    lock = record.parent / "lock"
    lock.unlink(missing_ok=True)
    lock.mkdir()
    done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/hooks/shell_identity.py"), str(tmp_path / "hookstate")],
                          input=wrapped("", ASK, tmp_path / "claude-0a1b-cwd"), cwd=scene.world.proj.root, text=True,
                          capture_output=True, timeout=90, check=False, env={**os.environ, "CLAUDE_CODE_SESSION_ID": "sess1"})
    assert done.returncode == 0 and "export POOLHOUSE_SUBAGENT=unidentified;" in done.stdout, (done.stdout, done.stderr)
