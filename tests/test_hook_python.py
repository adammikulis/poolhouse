"""A hook runs under a Python that has the package's dependencies, or says in one line what it lacks and ends without blocking.

The harness starts a hook through its shebang, so the interpreter is whatever `python3` its PATH finds. On a PC that is a freshly
installed Python with none of the dependencies, and every hook that speaks to the board ended in `ModuleNotFoundError`: no subagent
was registered and no milestone reached the lead. `scripts/hooks/hook_python.py` runs the hook again under the interpreter of the
installed runtime. A Python without the dependencies is made here by hiding `cryptography` from one process; the installed runtime is
a real virtual environment laid out as one, whose `poolhouse.runtime.available()` names its own interpreter.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tomllib
import venv
from pathlib import Path

import pytest

from poolhouse import runtime

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "scripts" / "hooks"
SESSION = "hook-python-session"
WITHOUT = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); sys.modules['cryptography'] = None; "
           "script = sys.argv[2]; sys.argv = sys.argv[2:]; runpy.run_path(script, run_name='__main__')")
"""A Python that lacks `cryptography`: the name is made unimportable in this process, then the hook runs as a script."""
HOOKS_THAT_NEED_THE_BOARD = {
    "claude-session-start": {"hook_event_name": "SessionStart", "session_id": SESSION, "source": "startup", "cwd": "."},
    "claude-subagent-start": {"hook_event_name": "SubagentStart", "session_id": SESSION, "agent_id": "a1b2c3", "cwd": "."},
    "claude-session-end": {"hook_event_name": "SessionEnd", "session_id": SESSION, "reason": "other", "cwd": "."},
    "claude-lead-attention": {"hook_event_name": "UserPromptSubmit", "session_id": SESSION, "cwd": "."},
}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """An empty state root and hook state, with nothing the environment could name to find a runtime elsewhere."""
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(tmp_path / "hookstate"))
    for name in ("CLAUDE_ENV_FILE", "CLAUDE_CONFIG_DIR", "POOLHOUSE_GUARD", "PYTHONPATH", "VIRTUAL_ENV"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def installed_runtime(home: Path) -> Path:
    """A virtual environment placed where the installed runtime of this interpreter is selected, that has this test's dependencies
    and a `poolhouse.runtime` whose `available()` answers with its own interpreter, which is all the launcher asks of it."""
    prefix = home / "runtimes" / runtime.identity() / ("a" * 40) / ("b" * 32)
    venv.create(prefix, with_pip=False)
    python = prefix / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = Path(subprocess.run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True,
                               capture_output=True, check=True).stdout.strip())
    (site / "poolhouse").mkdir(parents=True)
    (site / "poolhouse" / "__init__.py").write_text("")
    (site / "poolhouse" / "runtime.py").write_text(
        "import sys\n\n\nclass Chosen:\n    python = sys.executable\n\n\ndef available():\n    return Chosen\n")
    (site / "dependencies.pth").write_text("".join(f"{path}\n" for path in sys.path if path.endswith("site-packages")))
    (home / "runtimes" / runtime.identity() / "selected.json").write_text(json.dumps({
        "format": 1, "version": "0.0.0", "commit": "a" * 40, "identity": runtime.identity(), "prefix": str(prefix)}))
    return python


def without_cryptography(script: Path, event: dict, *, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", WITHOUT, str(HOOKS), str(script)], input=json.dumps(event), text=True,
                          capture_output=True, timeout=120, check=False, cwd=cwd)


def test_the_launcher_names_only_dependencies_the_package_has():
    spec = importlib.util.spec_from_file_location("tested_hook_python", HOOKS / "hook_python.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    declared = {line.split(">")[0].split(";")[0].strip().lower() for line in
                tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]}
    assert set(launcher.REQUIRED.values()) <= declared


def test_the_launcher_loads_none_of_the_package():
    code = (f"import sys; sys.path.insert(0, {str(HOOKS)!r}); import hook_python; "
            "print(sorted(m for m in sys.modules if m == 'poolhouse' or m.startswith('poolhouse.')))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


def test_a_python_that_has_the_dependencies_runs_the_hook_itself(machine, tmp_path):
    probe = tmp_path / "probe-hook"
    probe.write_text(f"import sys\nsys.path.insert(0, {str(HOOKS)!r})\nimport hook_python\nhook_python.ensure('Probe')\n"
                     "print('ran in', sys.prefix)\n")
    done = subprocess.run([sys.executable, str(probe)], text=True, capture_output=True, timeout=60, check=False, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"ran in {sys.prefix}"


def test_a_python_without_the_dependencies_runs_the_hook_again_under_the_installed_runtime(machine, tmp_path):
    python = installed_runtime(tmp_path / "home")
    probe = tmp_path / "probe-hook"
    probe.write_text(f"import sys\nsys.path.insert(0, {str(HOOKS)!r})\nimport hook_python\n"
                     f"hook_python.REQUIRED = {{}} if sys.prefix == {str(python.parent.parent)!r} else {{'absent_dependency': 'x'}}\n"
                     "hook_python.ensure('Probe')\nprint('ran in', sys.prefix, 'told', sys.stdin.read(), sys.argv[1:])\n")
    done = subprocess.run([sys.executable, str(probe), "--check"], input="the event", text=True, capture_output=True,
                          timeout=120, check=False, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"ran in {python.parent.parent} told the event ['--check']"


def test_the_status_of_the_hook_under_the_runtime_is_the_status_of_the_hook(machine, tmp_path):
    python = installed_runtime(tmp_path / "home")
    probe = tmp_path / "probe-hook"
    probe.write_text(f"import sys\nsys.path.insert(0, {str(HOOKS)!r})\nimport hook_python\n"
                     f"hook_python.REQUIRED = {{}} if sys.prefix == {str(python.parent.parent)!r} else {{'absent_dependency': 'x'}}\n"
                     "hook_python.ensure('Probe')\nsys.exit(7)\n")
    done = subprocess.run([sys.executable, str(probe)], text=True, capture_output=True, timeout=120, check=False, cwd=tmp_path)
    assert done.returncode == 7, done.stderr


def test_a_hook_that_speaks_to_the_board_does_not_crash_without_the_dependencies(machine, tmp_path):
    installed_runtime(tmp_path / "home")
    done = without_cryptography(HOOKS / "claude-subagent-start", HOOKS_THAT_NEED_THE_BOARD["claude-subagent-start"], cwd=tmp_path)
    assert "Traceback" not in done.stderr and "ModuleNotFoundError" not in done.stderr, done.stderr
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("name", sorted(HOOKS_THAT_NEED_THE_BOARD))
def test_with_no_installed_runtime_a_hook_says_in_one_line_what_is_missing_and_does_not_block(machine, tmp_path, name):
    done = without_cryptography(HOOKS / name, HOOKS_THAT_NEED_THE_BOARD[name], cwd=tmp_path)
    assert done.returncode == 0 and not done.stdout, done.stderr
    lines = done.stderr.strip().splitlines()
    assert len(lines) == 1, done.stderr
    assert "cryptography" in lines[0] and "no installed Poolhouse runtime" in lines[0] and "poolhouse runtime ensure" in lines[0]


def test_what_a_hook_could_not_do_is_recorded_for_the_agent_to_be_told(machine, tmp_path):
    without_cryptography(HOOKS / "claude-subagent-start", HOOKS_THAT_NEED_THE_BOARD["claude-subagent-start"], cwd=tmp_path)
    spooled = [line for spool in (tmp_path / "hookstate").rglob("spool.jsonl") for line in spool.read_text().splitlines()]
    assert spooled and "claude-subagent-start" in spooled[0] and "cryptography" in spooled[0]


def test_a_session_start_still_gives_every_shell_its_identity_line_without_a_runtime(machine, tmp_path, monkeypatch):
    configuration = tmp_path / "claude"
    folder = configuration / "session-env" / SESSION
    folder.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(configuration))
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(folder / "sessionstart-hook-0.sh"))
    done = without_cryptography(HOOKS / "claude-session-start", HOOKS_THAT_NEED_THE_BOARD["claude-session-start"], cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert "shell_identity" in (folder / "sessionstart-hook-0.sh").read_text()


def test_every_claude_hook_that_loads_the_package_picks_an_interpreter_that_has_it():
    hooks = Path(__file__).resolve().parents[1] / "scripts" / "hooks"
    loads = re.compile(r"^(?:from poolhouse|import (?:tree_events|tree_watch|workspace_hook)$)", re.MULTILINE)
    lacking = [each.name for each in hooks.glob("claude-*")
               if loads.search(text := each.read_text(encoding="utf-8")) and "hook_python." not in text]
    assert lacking == []
